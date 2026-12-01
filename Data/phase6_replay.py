"""Authenticated replay and separately enabled synthetic review routes."""

from io import BytesIO

from flask import abort, jsonify, request, send_file, session, url_for

from phase6_ingest import Conflict, EvaluationStore
from phase6_review import CAUSES, JUDGMENTS, HumanReviewStore, event_context, existing_reviews, frame_payload


def register_replay(app, evaluation_root, *, test_reviews=False):
    store = EvaluationStore(evaluation_root)
    reviews = HumanReviewStore(evaluation_root) if test_reviews else existing_reviews(store.root)
    prefix = "/api/evaluation/<run>/<attempt>/<digest>"

    def lookup(run, attempt, digest):
        try:
            return store.read(run, attempt, digest)
        except Conflict:
            return None
        except (ValueError, OSError):
            abort(404)

    def stale():
        return jsonify(error="Evaluation manifest changed. Reload the attempt."), 409

    @app.get(prefix)
    def evaluation_attempt(run, attempt, digest):
        bundle = lookup(run, attempt, digest)
        if bundle is None:
            return stale()
        result = bundle.summary()
        if bundle.evidence:
            result["media"].update({name: url_for("evaluation_evidence", run=run, attempt=attempt, digest=digest, name=name)
                                    for name in ("fixture.mp4", "video_timeline.json", "automatic_diagnosis.json")})
        poses = [{"world_frame": row["world_frame"], "xy": row["ego_pose"]["actor_origin_xyz_m"][:2]}
                 for row in bundle.records["observations"] if row.get("ego_pose")]
        controls = [{"world_frame": row["world_frame"], "time_us": row["applied_simulation_time_us"],
                     **{key: row["applied"].get(key) for key in ("steer", "throttle", "brake")}}
                    for row in bundle.records["controls"] if row["record_kind"] == "applied"]
        return jsonify(**result, model_id=bundle.manifest.get("model_id"),
                       evaluation_set_id=bundle.manifest.get("evaluation_set_id"),
                       ego_trajectory=poses, applied_control_series=controls,
                       coordinate_frames=bundle.manifest["coordinate_frames"],
                       timeline=[{key: row[key] for key in (
                           "world_frame", "simulation_time_us", "route_time_us", "observation_state",
                       )} for row in bundle.records["observations"]],
                       official_events=bundle.records["official_events"], exposures=bundle.records["exposures"])

    @app.get(prefix + "/frames/<int:world_frame>")
    def evaluation_frame(run, attempt, digest, world_frame):
        bundle = lookup(run, attempt, digest)
        if bundle is None:
            return stale()
        frame = frame_payload(bundle, world_frame)
        if frame is None:
            abort(404)
        return jsonify(frame)

    @app.get(prefix + "/evidence/<name>")
    def evaluation_evidence(run, attempt, digest, name):
        bundle = lookup(run, attempt, digest)
        if bundle is None:
            return stale()
        types = {"fixture.mp4": "video/mp4", "video_timeline.json": "application/json",
                 "automatic_diagnosis.json": "application/json"}
        if name not in types or bundle.evidence is None:
            abort(404)
        return send_file(BytesIO(bundle.payloads[name]), mimetype=types[name], conditional=True,
                         etag=bundle.manifest["files"][name]["sha256"])

    @app.route(prefix + "/review", methods=["GET", "POST"] if test_reviews else ["GET"])
    def evaluation_review(run, attempt, digest):
        bundle = lookup(run, attempt, digest)
        if bundle is None:
            return stale()
        body = request.get_json() if request.method == "POST" else {}
        if not isinstance(body, dict):
            abort(400)
        event_id = body.get("event_id") if request.method == "POST" else request.args.get("event_id")
        if not isinstance(event_id, str):
            abort(404)
        context = event_context(bundle, event_id)
        if context is None:
            abort(404)
        can_write = test_reviews and bundle.evidence is not None
        if request.method == "POST":
            if not can_write:
                abort(403)
            try:
                return jsonify(reviews.append(bundle, context, body, session["username"])), 201
            except Conflict as error:
                return jsonify(error=str(error)), 409
        history = reviews.read(bundle, event_id) if reviews is not None else []
        return jsonify(**context, write_enabled=can_write, judgments=JUDGMENTS, causes=CAUSES,
                       review_state="REVIEWED" if history else "UNREVIEWED", history=history)

    return store
