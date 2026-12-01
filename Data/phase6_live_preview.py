"""Authenticated Pilot evidence and separately enabled Native diagnosis review."""

from hashlib import sha256
from io import BytesIO
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from flask import abort, jsonify, request, send_file, session, url_for

from phase6_ingest import Conflict, digest_text, identifier, require, row_id
from phase6_live import FILES, verified_artifact
from phase6_live_records import rows


def register_live_preview(app, store, *, native_infra=False, native_capture=False, infra_store=None, diagnosis_reviews=None):
    prefix = "/api/pilot/<run>/<attempt>/<digest>"

    def public_report(receipt):
        return {key: value for key, value in receipt.items() if key not in {"file_identity", "index_identity"}}

    infra = store if native_infra else infra_store
    if infra is not None:
        @app.get("/api/pilot/batches/<batch>")
        def pilot_batch(batch):
            try:
                report = infra.batch(batch)
            except (OSError, KeyError, ValueError):
                abort(404)
            report["attempts"] = [dict(public_report(item), url=url_for(
                "pilot_attempt", run=item["evaluation_run_id"], attempt=item["attempt_id"], digest=item["manifest_sha256"],
            )) for item in report["attempts"]]
            return jsonify(report)

    def lookup(run, attempt, digest):
        for candidate in (store, infra_store):
            if candidate is None:
                continue
            try:
                return candidate.read(run, attempt, digest)
            except FileNotFoundError:
                continue
            except Conflict:
                abort(409)
            except (OSError, KeyError, ValueError):
                abort(404)
        abort(404)

    def available(folder, receipt, name):
        try:
            return verified_artifact(folder, receipt, name)
        except (OSError, KeyError, ValueError):
            abort(409)

    @app.get(prefix)
    def pilot_attempt(run, attempt, digest):
        intake, receipt, _ = lookup(run, attempt, digest)
        report = public_report(receipt)
        if diagnosis_reviews is not None:
            report["diagnosis_review_scope"] = diagnosis_reviews.ledger.scope
        files = intake.files

        def artifact_urls(items):
            return {name: {**item, "url": url_for("pilot_artifact", run=run, attempt=attempt, digest=digest, name=name)}
                    for name, item in items}

        if native_capture and "index_identity" in receipt:
            from phase6_capture_index import page_size

            offset, limit = page_args()
            page_size(offset, limit)
            report.update(artifact_count=len(files), artifact_offset=offset, artifact_limit=limit,
                          core_artifacts=artifact_urls((name, item) for name, item in files.items()
                                                       if name in {"manifest.json", "run.json", "attempt.json", "outcome.json",
                                                                   "official/checkpoint_endpoint.json"}))
            files = dict(sorted(files.items())[offset:offset + limit])
        return jsonify(**report, artifacts=artifact_urls(files.items()))

    @app.get(prefix + "/artifacts/<path:name>")
    def pilot_artifact(run, attempt, digest, name):
        intake, receipt, folder = lookup(run, attempt, digest)
        if name not in intake.files:
            abort(404)
        role = intake.files[name]["role"]
        mimetype = ("application/zip" if role == "six_camera_event_pack" else "video/mp4" if name.endswith(".mp4") else "video/x-matroska" if name.endswith(".mkv")
                    else "image/jpeg" if name.endswith((".jpg", ".frame")) else
                    "application/x-ndjson" if name.endswith(".jsonl") else "application/json")
        return send_file(available(folder, receipt, name), mimetype=mimetype, conditional=True,
                         etag=intake.files[name]["sha256"])

    if native_capture or native_infra:
        @app.get(prefix + "/series")
        def pilot_series(run, attempt, digest):
            from phase6_timeseries import empty_series

            seal, receipt, folder = lookup(run, attempt, digest)

            def optional_int(name, default=None):
                value = request.args.get(name)
                if value is None:
                    return default
                if not value.isascii() or not value.isdecimal() or len(value) > 19:
                    abort(400)
                return int(value)

            start = optional_int("start_frame")
            end = optional_int("end_frame")
            offset = optional_int("offset", 0)
            limit = optional_int("limit", 100)
            event = request.args.get("event_id")
            if "index_identity" not in receipt:
                if event is not None:
                    abort(404)
                data = empty_series(start, end, offset, limit, "infrastructure_error")
            else:
                try:
                    data = store.series(seal, folder, receipt, start, end, offset, limit, event)
                except OverflowError:
                    abort(413)
                except OSError:
                    abort(409)
                if data is None:
                    abort(404)
            return jsonify(manifest_sha256=digest, **seal.scope, **data)

    @app.get(prefix + "/frames/<int:world_frame>")
    def pilot_frame(run, attempt, digest, world_frame):
        intake, receipt, folder = lookup(run, attempt, digest)

        if native_capture:
            planning = request.args.getlist("planning")
            if planning:
                require(planning == ["1"] and set(request.args) == {"planning"}, "invalid planning replay selector")
                replay = planning_projection(intake, receipt, folder, world_frame, future=False)
                return jsonify(manifest_sha256=digest, source_kind=intake.meta["source_kind"], **intake.scope, **replay)
            replay = capture_query(folder, receipt, "frame", world_frame)
            return jsonify(manifest_sha256=digest, source_kind=intake.meta["source_kind"], **replay)

        def stream(role):
            name = FILES[role]
            return rows(available(folder, receipt, name), intake.scope) if name in intake.files else iter(())

        observation = next((row for row in stream("observations") if row["world_frame"] == world_frame), None)
        if observation is None:
            abort(404)
        controls = []
        for row in stream("controls"):
            if row["world_frame"] == world_frame:
                if len(controls) >= 256:
                    abort(413)
                controls.append(row)
        used = {row.get("prediction_id") for row in controls if row["record_kind"] == "applied"}
        selected, applied = [], []
        for row in stream("predictions"):
            if row["world_frame"] == world_frame:
                if len(selected) >= 256:
                    abort(413)
                selected.append(row)
            if row["prediction_id"] in used:
                applied.append(row)
        return jsonify(intake_sha256=digest, source_kind=intake.meta["source_kind"], observation=observation,
                       controls=controls, predictions=selected, applied_prediction_references=applied)


    if native_capture:
        def page_args():
            try:
                offset, limit = request.args.get("offset", "0"), request.args.get("limit", "50")
                if not offset.isascii() or not offset.isdecimal() or not limit.isascii() or not limit.isdecimal():
                    abort(400)
                return int(offset), int(limit)
            except ValueError:
                abort(400)

        @app.get(prefix + "/planning")
        def pilot_planning(run, attempt, digest):
            from phase6_planning import planning_context

            require(not request.args, "invalid planning context selector")
            seal, receipt, folder = lookup(run, attempt, digest)
            return jsonify(planning_context(seal, receipt, folder))

        @app.get(prefix + "/frames/<int:world_frame>/retrospective-ego")
        def pilot_retrospective_ego(run, attempt, digest, world_frame):
            require(not request.args, "invalid retrospective selector")
            seal, receipt, folder = lookup(run, attempt, digest)
            return jsonify(manifest_sha256=digest, **seal.scope,
                           **planning_projection(seal, receipt, folder, world_frame, future=True))

        def planning_projection(seal, receipt, folder, world_frame, *, future):
            from phase6_capture_index import readable_index
            from phase6_planning import planning_frame, retrospective_ego

            if "index_identity" not in receipt:
                abort(404)
            require(world_frame <= 2**63 - 1, "invalid planning frame")
            try:
                with readable_index(store.index(folder, receipt)) as db:
                    result = (retrospective_ego if future else planning_frame)(seal, db, world_frame)
            except OverflowError:
                abort(413)
            except (OSError, ValueError):
                abort(409)
            if result is None:
                abort(404)
            return result

        @app.get("/api/pilot/native-captures")
        def native_capture_list():
            report = store.listing(*page_args())
            report["attempts"] = [dict(public_report(row), url=url_for(
                "pilot_attempt", run=row["evaluation_run_id"], attempt=row["attempt_id"], digest=row["manifest_sha256"],
            )) for row in report["attempts"]]
            return jsonify(report)

        @app.get(prefix + "/events")
        def capture_events(run, attempt, digest):
            _, receipt, folder = lookup(run, attempt, digest)
            event_id = request.args.get("event")
            if event_id is None:
                result = capture_query(folder, receipt, "events", *page_args())
            else:
                item = capture_query(folder, receipt, "event", row_id(event_id))
                result = {"events": [item], "total": 1, "offset": 0, "limit": 1}
            if "video_tiers" in receipt:
                for event in result["events"]:
                    event["camera_clips_url"] = url_for("capture_camera_clips", run=run, attempt=attempt, digest=digest,
                                                        event=event["event_id"])
            return jsonify(result)

        def diagnosis_scope(run, attempt, digest, *, exact=False):
            from phase6_native_diagnostics import read_diagnostic

            seal, receipt, folder = lookup(run, attempt, digest)
            require(set(request.args) <= {"event", "sha"} and all(len(request.args.getlist(key)) == 1 for key in request.args),
                    "invalid diagnosis selector")
            event = row_id(request.args.get("event"))
            if not capture_query(folder, receipt, "event_exists", event):
                abort(404)
            expected = request.args.get("sha")
            if exact or expected is not None:
                digest_text(expected)
            try:
                result = read_diagnostic(store, seal, folder, receipt)
            except (OSError, ValueError, KeyError, TypeError):
                abort(409)
            if result is not None and result.document.get("source_kind") != seal.meta["source_kind"]:
                abort(409)
            if result is None or result.document["event_id"] != event:
                if exact or expected is not None:
                    abort(404)
                return seal, receipt, folder, event, None
            if expected is not None and expected != result.sha:
                abort(409)
            return seal, receipt, folder, event, result

        @app.get(prefix + "/diagnosis")
        def pilot_diagnosis(run, attempt, digest):
            seal, _, _, event, result = diagnosis_scope(run, attempt, digest)
            scope = {"manifest_sha256": digest, "event_id": event, **seal.scope}
            if result is None:
                return jsonify(**scope, state="unavailable", reason="verified_diagnostic_not_available")
            args = {"run": run, "attempt": attempt, "digest": digest, "event": event, "sha": result.sha}
            anchors = {world: {**clock, "url": url_for("pilot_diagnosis_frame", world_frame=world, **args)}
                       for world, clock in result.anchors.items()}
            sources = {"diagnosis": url_for("pilot_diagnosis_source", part="diagnosis", **args)}
            if result.case_raw is not None:
                sources["case"] = url_for("pilot_diagnosis_source", part="case", **args)
            review_url = url_for("pilot_diagnosis_review", **args) if diagnosis_reviews is not None and result.case_name is None else None
            return jsonify(**scope, state="available", case_name=result.case_name, producer_commit=result.rule_source_commit,
                           review_url=review_url,
                           diagnosis_sha256=result.sha, document=result.document, anchors=anchors, sources=sources)

        @app.route(prefix + "/diagnosis/review", methods=("GET", "POST"))
        def pilot_diagnosis_review(run, attempt, digest):
            from phase6_native_review import CAUSES, JUDGMENTS, require_completion_match, review_context, review_history

            if diagnosis_reviews is None:
                abort(403 if request.method == "POST" else 404)
            writing = request.method == "POST"
            try:
                with diagnosis_reviews.review_basis(run, attempt, digest, write=writing) as basis:
                    body = request.get_json() if writing else None
                    if writing:
                        require_completion_match(body, basis)
                    seal, receipt, folder, _, diagnostic = diagnosis_scope(run, attempt, digest, exact=True)
                    if diagnostic.case_name is not None or diagnostic.document["source_kind"] != "carla_evaluation":
                        abort(404)
                    context = review_context(store, seal, receipt, folder, diagnostic)
                    if basis is not None:
                        context["independent_completion"] = basis
                    ledger = diagnosis_reviews.ledger
                    if writing:
                        entry, created = ledger.append(context, body, session["username"])
                        return jsonify(entry=entry), 201 if created else 200
                    evidence = list(context.pop("evidence_frames").values())
                    history = review_history(ledger.read(context), basis)
                    return jsonify(**context, evidence_frames=evidence, write_enabled=True,
                                   judgments=JUDGMENTS, causes=CAUSES, history=history, record_scope=ledger.scope)
            except Conflict as error:
                return jsonify(error=str(error)), 409

        @app.get(prefix + "/diagnosis/frames/<int:world_frame>")
        def pilot_diagnosis_frame(run, attempt, digest, world_frame):
            seal, _, _, event, result = diagnosis_scope(run, attempt, digest, exact=True)
            if world_frame not in result.anchors:
                abort(404)
            return jsonify(**seal.scope, manifest_sha256=digest, event_id=event, diagnosis_sha256=result.sha,
                           **result.anchors[world_frame],
                           frame_url=url_for("pilot_frame", run=run, attempt=attempt, digest=digest, world_frame=world_frame))

        @app.get(prefix + "/diagnosis/source/<part>")
        def pilot_diagnosis_source(run, attempt, digest, part):
            if part not in ("diagnosis", "case"):
                abort(404)
            _, _, _, _, result = diagnosis_scope(run, attempt, digest, exact=True)
            if part == "case" and result.case_raw is None:
                abort(404)
            raw, source_sha = ((result.raw, result.sha) if part == "diagnosis"
                               else (result.case_raw, result.document["case_sha256"]))
            return send_file(BytesIO(raw), mimetype="application/json", conditional=True, etag=source_sha)

        @app.get(prefix + "/comparison")
        def pilot_comparison(run, attempt, digest):
            from phase6_native_infra import stored_ids
            from phase6_replay_comparison import compare_reference

            primary = lookup(run, attempt, digest)
            subject = {"manifest_sha256": digest, **primary[0].scope}
            args = request.args
            keys = ("reference_run", "reference_attempt", "reference_sha")
            require(all(len(args.getlist(key)) == 1 for key in args), "invalid comparison selector")
            if any(key in args for key in keys):
                require(set(args) == set(keys), "comparison requires an exact selected Attempt and seal")
                selected = lookup(identifier(args[keys[0]]), identifier(args[keys[1]]), digest_text(args[keys[2]]))
                seal = selected[0]
                state, reason, evidence = compare_reference(store, primary, selected)
                ref = {"manifest_sha256": seal.digest, "source_kind": seal.meta["source_kind"], **seal.scope}
                if evidence:
                    scope = {"run": seal.scope["evaluation_run_id"], "attempt": seal.scope["attempt_id"], "digest": seal.digest}
                    evidence.update(timeline_url=url_for("capture_timeline", video=evidence["video_id"], **scope),
                                    original_url=url_for("pilot_artifact", name=evidence["artifact"], **scope),
                                    manifest_url=url_for("pilot_artifact", name="manifest.json", **scope),
                                    outcome_url=url_for("pilot_artifact", name="outcome.json", **scope),
                                    attempt_url=url_for("pilot_attempt", **scope))
                return jsonify(primary=subject, reference=ref, state=state, reason=reason, evidence=evidence)
            require(set(args) <= {"offset", "limit"}, "invalid comparison list selector")
            from phase6_capture_index import page_size

            offset, limit = page_args()
            page_size(offset, limit)
            candidates, total = [], 0
            if "index_identity" in primary[1]:
                for other_run, other_attempt in stored_ids(store.root / "sealed"):
                    if (other_run, other_attempt) == (run, attempt):
                        continue
                    total += 1
                    if not offset < total <= offset + limit:
                        continue
                    selected = store.read(other_run, other_attempt)
                    seal, receipt, _ = selected
                    state, reason, _ = compare_reference(store, primary, selected)
                    candidates.append({"manifest_sha256": seal.digest, "source_kind": seal.meta["source_kind"], **seal.scope,
                                       "state": state, "reason": reason, "model": receipt["model"].get("name")})
            return jsonify(primary=subject, candidates=candidates, total=total, offset=offset, limit=limit)

        @app.get(prefix + "/videos")
        def capture_videos(run, attempt, digest):
            from phase6_capture_browser import playback

            seal, receipt, folder = lookup(run, attempt, digest)
            result = capture_query(folder, receipt, "videos", *page_args())
            for media in result["videos"]:
                media["url"] = url_for("pilot_artifact", run=run, attempt=attempt, digest=digest, name=media["artifact"])
                media["timeline_url"] = url_for("capture_timeline", run=run, attempt=attempt, digest=digest, video=media["video_id"])
                try:
                    _, derivative = playback(store, seal, receipt, media["video_id"], media["artifact"])
                except FileNotFoundError:
                    continue
                media["browser_derivative"] = derivative
                media["browser_url"] = url_for("capture_browser_video", run=run, attempt=attempt, digest=digest, video=media["video_id"])
            return jsonify(result)

        @app.get(prefix + "/browser-videos/<video>")
        def capture_browser_video(run, attempt, digest, video):
            from phase6_capture_browser import playback

            seal, receipt, folder = lookup(run, attempt, digest)
            media = capture_query(folder, receipt, "timeline", video, 0, 1)
            try:
                path, details = playback(store, seal, receipt, video, media["artifact"])
            except FileNotFoundError:
                abort(404)
            except (OSError, KeyError, ValueError):
                abort(409)
            return send_file(path, mimetype="video/mp4", conditional=True, etag=details["sha256"])

        @app.get(prefix + "/timeline/<video>")
        @app.get(prefix + "/timeline/<video>/<int:pts>")
        def capture_timeline(run, attempt, digest, video, pts=None):
            _, receipt, folder = lookup(run, attempt, digest)
            result = capture_query(folder, receipt, "timeline", video, *page_args(), pts)
            frames = [result["frame"]] if pts is not None else result["frames"]
            if request.args.get("compact") == "1":
                for frame in frames:
                    capture = frame.get("capture", {})
                    frame["capture"] = {key: capture[key] for key in
                                        ("observation_id", "missing_tiles", "synthetic_frame", "repeated_frame") if key in capture}
                result.pop("metadata", None)
            for frame in frames:
                frame["frame_url"] = url_for("pilot_frame", run=run, attempt=attempt, digest=digest, world_frame=frame["world_frame"])
            return jsonify(result)

        @app.get(prefix + "/camera-clips")
        def capture_camera_clips(run, attempt, digest):
            from phase6_capture_index import CALIBRATION, page_size

            seal, receipt, folder = lookup(run, attempt, digest)
            offset, limit = page_args()
            page_size(offset, limit)
            event = request.args.get("event")
            if event is not None and len(event) > 256:
                abort(400)
            if "video_tiers" not in receipt:
                return jsonify(camera_clips=[], total=0, offset=offset, limit=limit, calibration=None)
            result = capture_query(folder, receipt, "camera_clips", offset, limit, event)
            result["calibration"] = ({**seal.files[CALIBRATION], "url": url_for(
                "pilot_artifact", run=run, attempt=attempt, digest=digest, name=CALIBRATION,
            )} if CALIBRATION in seal.files else None)
            for clip in result["camera_clips"]:
                for pack in clip["packs"]:
                    pack["url"] = url_for("capture_camera_pack", run=run, attempt=attempt, digest=digest,
                                          clip=clip["clip_id"], world_frame=pack["world_frame"])
            return jsonify(result)

        def pack_source(run, attempt, digest, clip, world_frame):
            from phase6_capture_index import TIERS

            seal, receipt, folder = lookup(run, attempt, digest)
            if "video_tiers" not in receipt or len(clip) != 64 or world_frame > 2**63 - 1:
                abort(404)
            pack = capture_query(folder, receipt, "camera_pack", clip, world_frame)
            name = TIERS + "camera-packs/" + pack["path"]
            facts = seal.files.get(name)
            if (not facts or facts["role"] != "six_camera_event_pack"
                    or any(pack.get(key) != facts[key] for key in ("sha256", "bytes"))):
                abort(409)
            return pack, name, available(folder, receipt, name)

        @app.get(prefix + "/camera-clips/<clip>/<int:world_frame>")
        def capture_camera_pack(run, attempt, digest, clip, world_frame):
            pack, name, _ = pack_source(run, attempt, digest, clip, world_frame)
            pack["archive_url"] = url_for("pilot_artifact", run=run, attempt=attempt, digest=digest, name=name)
            pack["frame_url"] = url_for("pilot_frame", run=run, attempt=attempt, digest=digest, world_frame=world_frame)
            for camera, evidence in pack["capture"]["cameras"].items():
                if evidence.get("detail"):
                    evidence["image_url"] = url_for("capture_camera_image", run=run, attempt=attempt, digest=digest,
                                                    clip=clip, world_frame=world_frame, camera=camera)
            return jsonify(pack)

        @app.get(prefix + "/camera-clips/<clip>/<int:world_frame>/<camera>.jpg")
        def capture_camera_image(run, attempt, digest, clip, world_frame, camera):
            pack, _, path = pack_source(run, attempt, digest, clip, world_frame)
            details = pack["capture"]["cameras"].get(camera, {}).get("detail")
            if not details or details.get("path") != camera + ".jpg":
                abort(404)
            try:
                with ZipFile(path) as archive:
                    info = archive.getinfo(details["path"])
                    if info.compress_type != ZIP_STORED or not 0 < info.file_size == details["bytes"] <= 160 * 1024:
                        abort(409)
                    image = archive.read(info)
            except (OSError, KeyError, BadZipFile):
                abort(409)
            if sha256(image).hexdigest() != details["sha256"]:
                abort(409)
            return send_file(BytesIO(image), mimetype="image/jpeg", conditional=True, etag=details["sha256"])

        def capture_query(folder, receipt, kind, *args):
            if "index_identity" not in receipt:
                abort(404)
            if kind == "frame" and args[0] > 2**63 - 1:
                abort(400)
            try:
                result = store.query(folder, receipt, kind, *args)
            except OverflowError:
                abort(413)
            except OSError:
                abort(409)
            if result is None:
                abort(404)
            return result
