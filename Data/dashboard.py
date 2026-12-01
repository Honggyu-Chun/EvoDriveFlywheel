"""Serve review tools on the training server's loopback interface."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from io import BytesIO
import hmac
import json
import os
from pathlib import Path
from threading import Lock

from flask import Flask, abort, jsonify, request, send_file
import numpy as np
from PIL import Image

from integrity import CAMERAS, IMAGE_TYPES, read_arrow
from quality import atomic_json, check
from raw import MANIFEST, confined, read_json, sha256
from samples import ExactDataset, ExactScenes, PERTURBATED, config_for, loader_for
from store import Repository, VERSION


ROOT = Path(__file__).resolve().parents[1]


def png(array):
    image = Image.fromarray(array)
    stream = BytesIO()
    image.save(stream, "PNG")
    stream.seek(0)
    return stream


def create_app(root, reviewer, token, purpose="research"):
    app = Flask(__name__, static_folder="web", static_url_path="/assets")
    app.config["MAX_CONTENT_LENGTH"] = 1 << 20
    repo = Repository(root)
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="quality")
    jobs = {}
    jobs_lock = Lock()

    @app.before_request
    def authenticate():
        if request.path.startswith("/api/") and not hmac.compare_digest(
            request.headers.get("Authorization", "").encode(),
            f"Bearer {token}".encode(),
        ):
            abort(401)

    @app.after_request
    def secure(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; style-src 'self'; script-src 'self'; frame-ancestors 'none'"
        )
        return response

    @app.errorhandler(ValueError)
    @app.errorhandler(KeyError)
    @app.errorhandler(FileNotFoundError)
    def client_error(error):
        return jsonify(
            error=str(error)
            if isinstance(error, ValueError)
            else "Requested record or source is unavailable"
        ), 400

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/collections")
    def collections():
        summaries = []
        with repo.session() as db:
            revision = repo.revision(db)
            for collection in repo.reports():
                report, _ = repo.evaluate(db, collection, purpose)
                summary = {
                    key: report[key]
                    for key in (
                        "collection_id",
                        "episode_id",
                        "spec",
                        "source_bytes",
                        "counts",
                        "episode_status",
                        "episode_checks",
                    )
                }
                summary["anchors"] = len({row["anchor_us"] for row in report["scenes"]})
                summary["eligible"] = sum(row["eligible"] for row in report["scenes"])
                summaries.append(summary)
        return jsonify(revision=revision, collections=summaries, purpose=purpose)

    @app.get("/api/collection/<collection>")
    def collection_detail(collection):
        with repo.session() as db:
            report, _ = repo.evaluate(db, collection, purpose)
            audit = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM audit WHERE collection = ? AND purpose = ? ORDER BY revision DESC",
                    (collection, purpose),
                )
            ]
        return jsonify(report=report, audit=audit)

    @app.post("/api/collection/<collection>/review")
    def review(collection):
        body = request.get_json()
        return jsonify(
            revision=repo.edit(
                collection,
                body["revision"],
                reviewer,
                kind=body["kind"],
                target=body["target"],
                action=body["action"],
                reason=body.get("reason", ""),
                payload=body.get("payload"),
                purpose=purpose,
            )
        )

    @app.post("/api/collection/<collection>/restore")
    def restore_review(collection):
        body = request.get_json()
        return jsonify(
            revision=repo.restore(
                collection, body["revision"], body["audit_revision"], reviewer, purpose
            )
        )

    @app.post("/api/collection/<collection>/validate")
    def revalidate(collection):
        repo.report(collection)
        with jobs_lock:
            existing = jobs.get(collection)
            if existing is None or existing.done():

                def execute():
                    report = check(repo.root / "raw" / collection)
                    atomic_json(
                        repo.root / "quality_reports" / f"{collection}.json", report
                    )
                    return report["episode_status"]

                jobs[collection] = worker.submit(execute)
        return jsonify(status="RUNNING"), 202

    @app.get("/api/collection/<collection>/validate")
    def validation_progress(collection):
        future = jobs.get(collection)
        if future is None:
            return jsonify(status="IDLE")
        if not future.done():
            return jsonify(status="RUNNING")
        if (error := future.exception()) is not None:
            return jsonify(status="FAILED", error=str(error))
        return jsonify(status="FINISHED", result=future.result())

    def get_scene(collection, anchor, view):
        report, _ = repo.report(collection)
        for row in report["scenes"]:
            if row["anchor_us"] == anchor and row["view"] == view:
                raw = repo.root / "raw" / collection
                return row, raw, read_json(raw / MANIFEST)
        abort(404)

    @lru_cache(maxsize=24)
    def camera_bytes(path, anchor):
        table = read_arrow(path)
        name = path.stem
        indices = np.flatnonzero(table[f"{name}.timestamp_us"].to_numpy() == anchor)
        if len(indices) != 1:
            abort(404)
        return table[f"{name}.data"][int(indices[0])].as_py()

    @app.get("/api/scene/<collection>/<int:anchor>/<view>/image/<kind>/<camera>")
    def image(collection, anchor, view, kind, camera):
        if kind not in IMAGE_TYPES or camera not in CAMERAS:
            abort(404)
        _, raw, manifest = get_scene(collection, anchor, view)
        log = Path(manifest["normal_log"])
        if view == PERTURBATED:
            log = Path("logs/perturbated_view").joinpath(*log.parts[2:])
        file = (raw / log / f"{kind}.{camera}.arrow").resolve(strict=True)
        file.relative_to(raw)
        return send_file(
            BytesIO(camera_bytes(file, anchor)),
            mimetype="image/jpeg" if kind == "camera" else "image/png",
        )

    @lru_cache(maxsize=4)
    def get_loader(raw, log, view, training):
        manifest = read_json(raw / MANIFEST)
        cfg = config_for(raw)
        return cfg, loader_for(
            raw, manifest, cfg, training=training, perturbated=view == PERTURBATED
        )

    def get_sample(collection, anchor, view):
        row, raw, manifest = get_scene(collection, anchor, view)
        cfg, loader = get_loader(
            raw, manifest["normal_log"], view, row["status"] == "PASS"
        )
        for index, (log, timestamp) in enumerate(loader.scenes.anchor_keys()):
            if timestamp == anchor:
                return row, cfg, loader, index
        abort(404)

    @app.get("/api/scene/<collection>/<int:anchor>/<view>")
    def scene_detail(collection, anchor, view):
        row, cfg, loader, index = get_sample(collection, anchor, view)
        scene = loader.read(index, view == PERTURBATED)
        raw_scene = loader.scenes[index]
        gt = (
            raw_scene.get_box_detections_se3_at_iteration(0)
            if hasattr(raw_scene, "get_box_detections_se3_at_iteration")
            else scene.box_detections
        )
        meta = scene.driving_meta
        pose = np.asarray(meta["localized_ego_state_se3"])

        def local(points):
            coords = np.asarray(points)[:150, :2]
            xy = (coords - pose[:2, 3]) @ pose[:2, :2]
            xy[:, 1] *= -1  # ISO 8855 left to CARLA right.
            return xy.tolist()

        sample = None
        if row["status"] == "PASS":
            sample = ExactDataset(cfg, ExactScenes([(row["id"], loader, index, view)]))[
                0
            ]
        native = {
            "object_boxes": [
                {
                    "track": box.attributes.track_token,
                    "class": box.attributes.label.name,
                    "corners_ego_xy_m": local(box.bounding_box_se2.corners_array),
                }
                for box in gt
            ]
            if gt is not None
            else [],
            "traffic_lights": [
                {"lane": light.lane_id, "status": light.status.name}
                for light in scene.traffic_lights
            ]
            if scene.traffic_lights is not None
            else [],
        }
        return jsonify(
            scene_id=row["id"],
            anchor_us=anchor,
            view=view,
            navigation=[
                item.tolist()
                for item in (
                    scene.previous_target_point,
                    scene.target_point,
                    scene.next_target_point,
                )
            ],
            expert_original=local(meta.get("route_original", meta["route"])),
            expert_modified=local(meta["route"]),
            spatial_route=sample.route.tolist() if sample is not None else None,
            temporal_waypoints=sample.future_waypoints.tolist()
            if sample is not None
            else None,
            native=native,
        )

    @app.get("/api/scene/<collection>/<int:anchor>/<view>/labels/<kind>")
    def labels(collection, anchor, view, kind):
        row, cfg, loader, index = get_sample(collection, anchor, view)
        if row["status"] != "PASS" or kind not in (
            "stitch",
            "bev",
            "semantic",
            "depth",
        ):
            abort(404)
        sample = ExactDataset(cfg, ExactScenes([(row["id"], loader, index, view)]))[0]
        if kind == "stitch":
            array = sample.rgb.transpose(1, 2, 0)
        elif kind == "depth":
            array = sample.depth
        else:
            values = sample.bev_semantic if kind == "bev" else sample.semantic
            palette = np.array(
                [
                    [0, 0, 0],
                    [86, 121, 162],
                    [71, 181, 167],
                    [229, 191, 99],
                    [190, 96, 127],
                    [162, 119, 221],
                    [225, 231, 248],
                    [94, 106, 136],
                ],
                dtype=np.uint8,
            )
            array = palette[values % len(palette)]
            if kind == "bev":
                array = array.copy()
                for x, y in np.argwhere(sample.center_net_heatmap.max(0) > 0.85):
                    array[4 * x : 4 * x + 4, 4 * y : 4 * y + 4] = [255, 89, 103]
        return send_file(png(array), mimetype="image/png")

    @app.get("/api/versions")
    def versions():
        with repo.session() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM publications ORDER BY purpose, version DESC"
                )
            ]
        current = confined(repo.root, "current.json")
        return jsonify(
            versions=rows, current=read_json(current) if current.exists() else None
        )

    def published_version(purpose, version):
        if purpose not in ("research", "verification") or not VERSION.fullmatch(
            version
        ):
            abort(404)
        folder = "datasets" if purpose == "research" else "verification"
        path = confined(repo.root, folder, version, "manifest.json")
        with repo.session() as db:
            binding = db.execute(
                "SELECT sha256 FROM publications WHERE purpose=? AND version=?",
                (purpose, version),
            ).fetchone()
        if binding is None or binding["sha256"] != sha256(path):
            abort(404)
        return path.parent, read_json(path)

    @app.get("/api/version/<purpose>/<version>")
    def version_detail(purpose, version):
        _, manifest = published_version(purpose, version)
        return jsonify(manifest)

    @app.get("/api/version/<purpose>/<version>/scenes")
    def version_scenes(purpose, version):
        folder, manifest = published_version(purpose, version)
        scenes = {}
        for split in ("train", "validation"):
            file = f"{split}_scenes.jsonl"
            path = confined(folder, file)
            if sha256(path) != manifest["lists"][file]["sha256"]:
                abort(409)
            with path.open(encoding="utf-8") as stream:
                scenes[split] = [json.loads(line) for line in stream]
        return jsonify(scenes)

    @app.post("/api/versions")
    def publish():
        body = request.get_json()
        return jsonify(
            repo.publish(
                body["splits"],
                body["revision"],
                reviewer,
                body["reason"],
                purpose,
                optional_ids=body.get("scenes"),
            )
        )

    @app.post("/api/versions/preview")
    def preview_version():
        body = request.get_json()
        with repo.session() as db:
            repo.assert_revision(db, body["revision"])
            _, included, excluded = repo.selection(
                db, body["splits"], purpose, body.get("scenes")
            )
        return jsonify(included=included, excluded=excluded)

    @app.post("/api/versions/current")
    def current_version():
        if purpose != "research":
            abort(403)
        body = request.get_json()
        repo.set_current(body["version"], body["sha256"])
        return jsonify(current=body["version"])

    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--purpose", choices=("research", "verification"), default="research"
    )
    args = parser.parse_args()
    root = args.root.resolve()
    root.relative_to(ROOT)
    token_file = args.token_file.resolve(strict=True)
    token_file.relative_to(root)
    token = token_file.read_text(encoding="utf-8").strip()
    if token_file.stat().st_mode & 0o077 or len(token) < 24:
        raise ValueError("Token file must be owner-only and contain a private token")
    os.environ.setdefault("MPLBACKEND", "Agg")
    app = create_app(root, args.reviewer, token, args.purpose)
    app.run(
        host="127.0.0.1", port=args.port, threaded=True, debug=False, use_reloader=False
    )


if __name__ == "__main__":
    main()
