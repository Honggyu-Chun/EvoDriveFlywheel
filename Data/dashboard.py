"""Serve review tools on the training server's loopback interface."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from io import BytesIO
import hmac
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, request, send_file, session
from lead.api.py123d_log_api import se3_matrix_to_localized_pose
from lead.log_reader.carla_decoding import carla_ego_pose
from lead.log_reader.view_geometry import to_view_frame_points
import numpy as np
from PIL import Image
from py123d.api.map.arrow.arrow_map_api import get_lru_cached_map_api
from py123d.datatypes.map_objects.map_layer_types import MapLayer
from py123d.geometry import Point2D
from werkzeug.security import check_password_hash

from auth import load_credentials
from integrity import ANCHOR_US, CAMERAS, IMAGE_TYPES, read_arrow
from quality import atomic_json, check
from raw import MANIFEST, confined, read_json, sha256
from samples import (
    ExactDataset,
    ExactScenes,
    PERTURBATED,
    check_view,
    config_for,
    loader_for,
)
from store import Repository, VERSION, selection_digest


ROOT = Path(__file__).resolve().parents[1]


def png(array):
    image = Image.fromarray(array)
    stream = BytesIO()
    image.save(stream, "PNG")
    stream.seek(0)
    return stream


def has_labels(row):
    return any(
        rule["rule_id"] == "training.sample" and rule["status"] == "PASS"
        for rule in row["checks"]
    )


def approval_candidate(report, row):
    return report["episode_status"] in ("PASS", "REVIEW") and row["status"] in (
        "PASS",
        "REVIEW",
    )


def scene_identity(report, row):
    return {
        "collection_id": report["collection_id"],
        "episode_id": report["episode_id"],
        "log": row["log"],
        "anchor_us": row["anchor_us"],
        "view": row["view"],
        "scene_id": row["id"],
    }


def create_app(root, reviewer, credentials, purpose="research"):
    app = Flask(__name__, static_folder="web", static_url_path="/assets")
    app.config.update(
        MAX_CONTENT_LENGTH=1 << 20,
        SECRET_KEY=credentials["secret_key"],
        SESSION_COOKIE_NAME="__Host-evo-review",
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=12 * 60 * 60,
    )
    repo = Repository(root)
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="quality")
    jobs = {}
    jobs_lock = Lock()
    login_lock = Lock()
    failures = deque()

    @app.before_request
    def authenticate():
        if not request.path.startswith("/api/"):
            return
        if request.method == "POST":
            origin = urlsplit(request.headers.get("Origin", ""))
            if not request.is_json:
                abort(415)
            if origin.geturl() and (
                origin.scheme not in ("http", "https") or origin.netloc != request.host
            ):
                abort(403)
        if (
            request.endpoint != "login"
            and session.get("username") != credentials["username"]
        ):
            return jsonify(error="Sign in to continue."), 401

    @app.post("/api/login")
    def login():
        body = request.get_json()
        username = body.get("username") if isinstance(body, dict) else None
        password = body.get("password") if isinstance(body, dict) else None
        if (
            not isinstance(username, str)
            or not isinstance(password, str)
            or len(password) > 256
            or len(username) > 128
        ):
            return jsonify(error="Enter your username and password."), 400
        with login_lock:
            now = monotonic()
            while failures and now - failures[0] >= 30:
                failures.popleft()
            if len(failures) >= 5:
                return jsonify(error="Too many attempts. Try again in 30 seconds."), 429
            user_matches = hmac.compare_digest(
                username.encode(), credentials["username"].encode()
            )
            password_matches = check_password_hash(
                credentials["password_hash"], password
            )
            if not (user_matches and password_matches):
                failures.append(now)
                return jsonify(error="Username or password is incorrect."), 401
            failures.clear()
        session.clear()
        session["username"] = credentials["username"]
        session.permanent = True
        return jsonify(ok=True)

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)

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
                summary["views"] = len(report["scenes"])
                summary["valid_labels"] = sum(
                    has_labels(row) for row in report["scenes"]
                )
                summary["candidates"] = sum(
                    approval_candidate(report, row) for row in report["scenes"]
                )
                summary["eligible"] = sum(row["eligible"] for row in report["scenes"])
                summaries.append(summary)
        return jsonify(revision=revision, collections=summaries, purpose=purpose)

    @app.get("/api/collection/<collection>")
    def collection_detail(collection):
        with repo.session() as db:
            revision = repo.revision(db)
            report, quality_hash = repo.evaluate(db, collection, purpose)
            audit = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM audit WHERE collection = ? AND purpose = ? ORDER BY revision DESC",
                    (collection, purpose),
                )
            ]
        return jsonify(
            report=report, audit=audit, revision=revision, quality_hash=quality_hash
        )

    @app.get("/api/distribution")
    def distribution_data():
        rows = []
        with repo.session() as db:
            revision = repo.revision(db)
            for collection in repo.reports():
                report, _ = repo.evaluate(db, collection, purpose)
                events = report.get("behavior_events", [])
                observed = next(
                    (
                        rule["observed"]
                        for rule in report["episode_checks"]
                        if rule["rule_id"] == "scenario.observed"
                    ),
                    {},
                )
                starts = {
                    event["name"]: event["time_us"]
                    for event in observed.get("events", [])
                    if event["state"] == "TRIGGERED"
                }
                windows = [
                    (starts[event["name"]], event["time_us"])
                    for event in observed.get("events", [])
                    if event["state"] == "RESOLVED" and event["name"] in starts
                ]
                for row in report["scenes"]:
                    tax = row["taxonomy"]
                    physical = dict(tax.get("physical", {}))
                    if physical.get("accel_mps2") is not None:
                        physical.setdefault(
                            "decel_mps2", max(0.0, -physical["accel_mps2"])
                        )
                    surrounding = tax.get("surrounding", {})
                    physical.setdefault(
                        "heading_change_deg",
                        surrounding.get("evidence", {}).get("heading_degrees_carla"),
                    )
                    for start, end in windows:
                        if start <= row["anchor_us"] <= end:
                            physical["resolution_s"] = (end - start) / 1_000_000
                            break
                    rows.append(
                        {
                            **{
                                key: row[key]
                                for key in (
                                    "id",
                                    "log",
                                    "anchor_us",
                                    "view",
                                    "status",
                                    "eligible",
                                    "exclusion",
                                    "reviewed_tags",
                                )
                            },
                            "collection_id": collection,
                            "episode_id": report["episode_id"],
                            "town": report["spec"]["town"],
                            "taxonomy": {
                                "scenario_family": tax.get("scenario_family"),
                                "surrounding": {
                                    key: surrounding.get(key)
                                    for key in ("lateral", "longitudinal")
                                },
                                "future": {
                                    "trajectory_forward_right_m": tax.get(
                                        "future", {}
                                    ).get("trajectory_forward_right_m", [])[::4]
                                },
                                "interaction": tax.get("interaction", []),
                                "environment": tax.get("environment", {}),
                                "physical": physical,
                            },
                            "scenario": report["spec"]["route_path"].split("/")[-2],
                            "camera_hz": report["spec"]
                            .get("sensors", {})
                            .get("camera_hz", 1_000_000 / ANCHOR_US),
                            "manual_exclusion": row.get("manual_exclusion", False),
                            "candidate": approval_candidate(report, row),
                            "labels_available": has_labels(row),
                            "events": [
                                event
                                for event in events
                                if event["start_us"]
                                <= row["anchor_us"]
                                <= event["end_us"]
                            ],
                        }
                    )
        return jsonify(scenes=rows, revision=revision)

    @app.post("/api/collection/<collection>/review")
    def review(collection):
        body = request.get_json()
        if not isinstance(body.get("quality_hash"), str):
            raise ValueError("Quality report changed. Refresh and retry.")
        if body["kind"] in ("scene", "tags", "anchor", "interval") and not isinstance(
            body.get("scene"), dict
        ):
            raise ValueError("A selected scene is required for view editing")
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
                expected_quality=body["quality_hash"],
                selected_scene=body.get("scene"),
            )
        )

    @app.post("/api/collection/<collection>/restore")
    def restore_review(collection):
        body = request.get_json()
        if not isinstance(body.get("quality_hash"), str):
            raise ValueError("Quality report changed. Refresh and retry.")
        return jsonify(
            revision=repo.restore(
                collection,
                body["revision"],
                body["audit_revision"],
                reviewer,
                purpose,
                expected_quality=body["quality_hash"],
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

    @lru_cache(maxsize=12)
    def cached_report(collection, identity):
        report, digest = repo.report(collection)
        return (
            report,
            digest,
            {(row["anchor_us"], row["view"]): row for row in report["scenes"]},
        )

    def read_report(collection):
        path = repo.report_path(collection)
        metadata = path.stat()
        return cached_report(
            collection, (metadata.st_ino, metadata.st_mtime_ns, metadata.st_size)
        )

    def get_scene(collection, anchor, view):
        report, digest, rows = read_report(collection)
        row = rows.get((anchor, view))
        if row is None:
            abort(404)
        raw = confined(repo.root, "raw", collection)
        return report, digest, row, raw, read_json(confined(raw, MANIFEST))

    @lru_cache(maxsize=12)
    def events_for(raw):
        with confined(raw, "events.jsonl").open(encoding="utf-8") as stream:
            return {
                tick["expert_step"] * 50_000: tick
                for row in stream
                if (tick := json.loads(row))["event"] == "tick"
            }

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
        _, _, row, raw, manifest = get_scene(collection, anchor, view)
        log = Path(manifest["normal_log"])
        if view == PERTURBATED:
            log = Path("logs/perturbated_view").joinpath(*log.parts[2:])
        file = confined(raw, *log.parts, f"{kind}.{camera}.arrow")
        response = send_file(
            BytesIO(camera_bytes(file, anchor)),
            mimetype="image/jpeg" if kind == "camera" else "image/png",
        )
        response.headers["X-Evo-Scene-ID"] = row["id"]
        return response

    @lru_cache(maxsize=4)
    def get_loader(raw, log, view, training):
        manifest = read_json(raw / MANIFEST)
        cfg = config_for(raw)
        return cfg, loader_for(
            raw, manifest, cfg, training=training, perturbated=view == PERTURBATED
        )

    def get_sample(collection, anchor, view):
        report, digest, row, raw, manifest = get_scene(collection, anchor, view)
        cfg, loader = get_loader(raw, manifest["normal_log"], view, has_labels(row))
        for index, (log, timestamp) in enumerate(loader.scenes.anchor_keys()):
            if timestamp == anchor and log == row["log"]:
                check_view(loader, index, view, (log, timestamp))
                return report, digest, row, raw, cfg, loader, index
        abort(404)

    @lru_cache(maxsize=8)
    def model_sample(cfg, loader, index, identifier, view):
        return ExactDataset(cfg, ExactScenes([(identifier, loader, index, view)]))[0]

    @app.get("/api/scene/<collection>/<int:anchor>/<view>")
    def scene_detail(collection, anchor, view):
        report, digest, row, raw, cfg, loader, index = get_sample(
            collection, anchor, view
        )
        scene = loader.read(index, view == PERTURBATED)
        raw_scene = loader.scenes[index]
        gt = (
            raw_scene.get_box_detections_se3_at_iteration(0)
            if hasattr(raw_scene, "get_box_detections_se3_at_iteration")
            else scene.box_detections
        )
        meta = scene.driving_meta
        localized_position, yaw = se3_matrix_to_localized_pose(
            meta["localized_ego_state_se3"]
        )
        center, _ = carla_ego_pose(scene.ego_state)
        transform = np.array([[np.cos(yaw), -np.sin(yaw)], [np.sin(yaw), np.cos(yaw)]])
        rig = scene.rig_perturbation

        def local(points, *, iso=False):
            coords = np.asarray(points)[:150, :2].copy()
            if iso:
                coords[:, 1] *= -1
            return ((coords - center) @ transform).tolist()

        def common(points):
            if rig is None:
                return np.asarray(points)
            return to_view_frame_points(
                np.asarray(points), 0.0, -rig.yaw_rotation_deg
            ) + [0, rig.lateral_translation_m]

        sample = (
            model_sample(cfg, loader, index, row["id"], view)
            if has_labels(row)
            else None
        )
        ticks = events_for(raw)
        future = [
            ticks[time]["ego"]["position"][:2]
            for time in range(anchor, anchor + 2_000_001, 50_000)
            if time in ticks
        ]
        shift = (localized_position - center) @ transform
        native = {
            "object_boxes": [
                {
                    "track": box.attributes.track_token,
                    "class": box.attributes.label.name,
                    "corners_ego_xy_m": local(
                        box.bounding_box_se2.corners_array, iso=True
                    ),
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
            **scene_identity(report, row),
            quality_hash=digest,
            labels_available=sample is not None,
            navigation=[
                point.tolist()
                for point in common(
                    [
                        scene.previous_target_point,
                        scene.target_point,
                        scene.next_target_point,
                    ]
                )
                + shift
            ],
            expert_original=local(meta.get("route_original", meta["route"])),
            expert_modified=local(meta["route"]),
            ego_future=local(future) if future else [],
            desired_speed_mps=meta.get("target_speed"),
            brake=bool(meta["brake"]) if "brake" in meta else None,
            spatial_route=common(sample.route).tolist() if sample is not None else None,
            temporal_waypoints=common(sample.future_waypoints).tolist()
            if sample is not None
            else None,
            native=native,
        )

    @app.get("/api/scene/<collection>/<int:anchor>/<view>/labels/<kind>")
    def labels(collection, anchor, view, kind):
        _, _, row, _, cfg, loader, index = get_sample(collection, anchor, view)
        if not has_labels(row) or kind not in (
            "stitch",
            "bev",
            "semantic",
            "depth",
        ):
            abort(404)
        sample = model_sample(cfg, loader, index, row["id"], view)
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
        response = send_file(png(array), mimetype="image/png")
        response.headers["X-Evo-Scene-ID"] = row["id"]
        return response

    @app.get("/api/collection/<collection>/map")
    def collection_map(collection):
        with repo.session() as db:
            report, _ = repo.evaluate(db, collection, purpose)
        raw = confined(repo.root, "raw", collection)
        manifest = read_json(confined(raw, MANIFEST))
        map_api = get_lru_cached_map_api(confined(raw, *Path(manifest["map"]).parts))
        ticks = events_for(raw)
        track = [tick["ego"]["position"][:2] for tick in ticks.values()]
        centers = track[:: max(1, len(track) // 16)]
        features = {}
        for x, y in centers:
            for layer, objects in map_api.get_map_objects_in_radius(
                Point2D(x=x, y=-y),
                35.0,
                [MapLayer.LANE, MapLayer.INTERSECTION],
            ).items():
                for item in objects:
                    features[layer, item.object_id] = item

        def carla(coordinates):
            return [[float(point[0]), float(-point[1])] for point in coordinates]

        lanes = []
        for (layer, _), item in features.items():
            if layer == MapLayer.LANE:
                lines = [
                    (item.centerline.linestring.coords, "#bbd1d4"),
                    (item.left_boundary_2d.array, "#9db2bc"),
                    (item.right_boundary_2d.array, "#9db2bc"),
                ]
                lanes.extend(
                    {"points": carla(line), "color": color} for line, color in lines
                )
            else:
                lanes.append(
                    {
                        "points": carla(item.shapely_polygon.exterior.coords),
                        "color": "#b8a8c4",
                    }
                )
        markers = []
        colors = {
            "TRIGGERED": "#a35a00",
            "INTERACTION_OBSERVED": "#6d3b9f",
            "RESOLVED": "#1e63b7",
        }
        for rule in report["episode_checks"]:
            for item in (
                (
                    rule["observed"].get("intervals", [])
                    + rule["observed"].get("events", [])
                )
                if isinstance(rule["observed"], dict)
                else []
            ):
                tick = ticks.get(item.get("time_us"))
                if tick is not None and (
                    item.get("state") in colors or "metric" in item
                ):
                    markers.append(
                        {
                            "point": tick["ego"]["position"][:2],
                            "color": colors.get(item.get("state"), "#a23e50"),
                            "time_us": item["time_us"],
                            "status": item.get("state"),
                            "metric": item.get("metric"),
                            "actor_ids": item.get(
                                "actor_ids",
                                [item["actor_id"]]
                                if item.get("actor_id") is not None
                                else [],
                            ),
                        }
                    )
        for row in report["scenes"]:
            if row.get("eligible") or row.get("manual_exclusion"):
                if row["anchor_us"] in ticks:
                    markers.append(
                        {
                            "point": ticks[row["anchor_us"]]["ego"]["position"][:2],
                            "color": "#07806a" if row["eligible"] else "#647586",
                            "time_us": row["anchor_us"],
                            "view": row["view"],
                            "status": "approve" if row["eligible"] else "exclude",
                        }
                    )
        return jsonify(
            town=report["spec"]["town"], lanes=lanes, track=track, markers=markers
        )

    @app.get("/api/versions")
    def versions():
        return jsonify(repo.publication_health())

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
        if not isinstance(body.get("selection_sha256"), str):
            raise ValueError("Preview selection is required before publication.")
        return jsonify(
            repo.publish(
                body["splits"],
                body["revision"],
                reviewer,
                body["reason"],
                purpose,
                optional_ids=body.get("scenes"),
                expected_selection=body["selection_sha256"],
            )
        )

    @app.post("/api/versions/preview")
    def preview_version():
        body = request.get_json()
        with repo.session() as db:
            repo.assert_revision(db, body["revision"])
            sources, included, excluded = repo.selection(
                db, body["splits"], purpose, body.get("scenes")
            )
        return jsonify(
            included=included,
            excluded=excluded,
            selection_sha256=selection_digest(sources, included, excluded),
        )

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
    parser.add_argument("--credentials", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--purpose", choices=("research", "verification"), default="research"
    )
    args = parser.parse_args()
    root = args.root.resolve()
    root.relative_to(ROOT)
    credentials_file = args.credentials.resolve(strict=True)
    credentials_file.relative_to(root)
    os.environ.setdefault("MPLBACKEND", "Agg")
    app = create_app(
        root, args.reviewer, load_credentials(credentials_file), args.purpose
    )
    app.run(
        host="127.0.0.1", port=args.port, threaded=True, debug=False, use_reloader=False
    )


if __name__ == "__main__":
    main()
