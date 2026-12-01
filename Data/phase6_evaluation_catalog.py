"""Authenticated entry points into configured Phase 6 verification stores."""

from flask import abort, jsonify, request, url_for

from phase6_capture_index import bounded, page_size
from phase6_evaluation_overview import Batch, collect, plan_variants
from phase6_ingest import Conflict, digest_text, identifier, require, row_id
from phase6_live import TEST
from phase6_review import existing_reviews
from phase6_failure_queue import FILTERS, UNKNOWN, iter_queue, native_rows, queue_page, synthetic_rows
from phase6_native_infra import stored_ids


def page_args():
    values = []
    for key, default in (("offset", 0), ("limit", 50)):
        raw = request.args.get(key, str(default))
        require(raw.isascii() and raw.isdecimal() and len(raw) <= 10, "invalid evaluation catalog page")
        values.append(int(raw))
    page_size(*values)
    return values


def response(body):
    try:
        return jsonify(bounded(body))
    except OverflowError:
        abort(413)


def register_evaluation_catalog(app, synthetic, capture, infra):
    from phase6_native_capture import DEV10_STORE

    statistics_available = capture is not None and capture.root == DEV10_STORE

    @app.get("/evaluation-review")
    def evaluation_page():
        return app.send_static_file("evaluation-review.html")

    @app.get("/api/evaluation-catalog")
    def evaluation_catalog():
        offset, limit = page_args()
        filter_kind = request.args.get("source")
        require(filter_kind in (None, "verification"), "invalid evaluation catalog source")
        attempts, total = [], 0
        stores = (("native", capture), ("native", infra), ("synthetic", synthetic))
        if filter_kind == "verification":
            stores = (("native", capture if capture is not None and capture.kind == TEST else None), ("synthetic", synthetic))
        for kind, store in stores:
            if store is None:
                continue
            for run, attempt in stored_ids(store.root / "sealed"):
                total += 1
                if not offset < total <= offset + limit:
                    continue
                item = store.read(run, attempt)
                summary = item.summary() if kind == "synthetic" else item[1]
                attempts.append({
                    "route_id": summary["route_id"], "source_kind": summary["source_kind"],
                    "execution_state": summary.get("execution_state"), "capture_state": summary.get("capture_state"),
                    "url": url_for("evaluation_page", source=kind, run=run, attempt=attempt, sha=summary["manifest_sha256"]),
                })
        return response({"attempts": attempts, "total": total, "offset": offset, "limit": limit})

    @app.get("/api/evaluation-catalog/overview")
    def evaluation_overview():
        offset, limit = page_args()
        groups, conflicts = collect(capture, infra)
        variants = plan_variants(groups)
        keys = sorted(groups, key=lambda key: (groups[key][0].run.get("started_at") or "", key), reverse=True)
        batches = []
        for key in keys[offset:offset + limit]:
            batch, digest = key
            summary = Batch(groups[key], conflicts).summary(variants[batch])
            row = {**summary, "routes_url": url_for("evaluation_overview_routes", batch=batch, digest=digest)}
            if statistics_available:
                row["statistics_url"] = url_for("evaluation_page", view="statistics")
            batches.append(row)
        return response({"batches": batches, "total": len(keys), "offset": offset, "limit": limit})

    if statistics_available:
        @app.get("/api/evaluation-statistics")
        def evaluation_statistics():
            from phase6_actual_statistics import report

            require(not request.args, "통계 보고서는 고정된 최초 Dev10 배치에 한정됩니다.")
            return response(report(capture))

    @app.get("/api/evaluation-catalog/overview/<batch>/<digest>")
    def evaluation_overview_routes(batch, digest):
        offset, limit = page_args()
        key = identifier(batch), digest_text(digest)
        groups, conflicts = collect(capture, infra, batch=batch)
        if key not in groups:
            abort(404)

        def detail_url(item):
            run, attempt = item.identity
            return url_for("evaluation_page", source="native", run=run, attempt=attempt, sha=item.seal.digest)

        page = Batch(groups[key], conflicts).entries_page(offset, limit, detail_url)
        return response({"evaluation_batch_id": batch, "plan_sha256": digest, **page})

    def replay_args(item):
        return {"source": "synthetic" if item["source_kind"] == "synthetic_producer_fixture" else "native",
                "run": item["evaluation_run_id"], "attempt": item["attempt_id"], "sha": item["manifest_sha256"],
                "event": item["event_id"], "group": item["group"], "actor": item["actor_id"] if item["actor_id"] is not None else UNKNOWN,
                "part": item["part"], "frame": item["anchor"]["world_frame"] if item["anchor"] else None}

    @app.get("/api/failure-queue")
    def failure_queue():
        offset, limit = page_args()
        filters = {}
        for key in request.args:
            if key in ("offset", "limit"):
                continue
            value = request.args.get(key, "")
            require(key in FILTERS and len(value) <= 256 and value and len(request.args.getlist(key)) == 1,
                    "invalid failure queue filter")
            filters[key] = value
        page = queue_page(iter_queue(capture, synthetic), filters, offset, limit)
        for item in page["groups"]:
            item["replay_url"] = url_for("evaluation_page", **replay_args(item)) if item["event_id"] is not None else None
            if "route_timeout" in item:
                item["official_checkpoint_url"] = url_for(
                    "pilot_artifact", run=item["evaluation_run_id"], attempt=item["attempt_id"],
                    digest=item["manifest_sha256"], name="official/checkpoint_endpoint.json",
                )
        infrastructure = infra.batch(infra.batch_id)["infrastructure_errors"] if infra is not None else 0
        return response({**page, "infrastructure_attempts": infrastructure})

    @app.get("/api/failure-queue/attempt")
    def failure_queue_attempt():
        offset, limit = page_args()
        args = request.args
        require(set(args) <= {"run", "attempt", "sha", "offset", "limit"}
                and all(len(args.getlist(key)) == 1 for key in args), "invalid event navigation scope")
        if capture is None:
            abort(404)
        run, attempt, digest = identifier(args.get("run")), identifier(args.get("attempt")), digest_text(args.get("sha"))
        try:
            groups = list(native_rows(capture, run, attempt, digest, include_route_results=False))
        except Conflict:
            abort(409)
        except (OSError, KeyError, ValueError):
            abort(404)

        def chronology(row):
            instant = row["occurred"] or row["start"] or row["first_seen"] or row["event_anchor"]
            return (instant is None, instant["simulation_time_us"] if instant else 0, row["event_id"], row["group"],
                    row["actor_id"] if row["actor_id"] is not None else -1, row["part"] or 0)

        groups.sort(key=chronology)
        entries = []
        for item in groups[offset:offset + limit]:
            fields = ("event_id", "group", "actor_id", "part", "failure_type", "occurred", "first_seen",
                      "start", "end", "event_anchor", "evidence")
            entries.append({**{field: item[field] for field in fields},
                            **({"route_timeout": item["route_timeout"]} if "route_timeout" in item else {}),
                            "verify_url": url_for("failure_queue_replay", **replay_args(item))})
        return response({"evaluation_run_id": run, "attempt_id": attempt, "manifest_sha256": digest,
                         "groups": entries, "total": len(groups), "offset": offset, "limit": limit})

    @app.get("/api/failure-queue/replay")
    def failure_queue_replay():
        args = request.args
        require(all(key in ("source", "run", "attempt", "sha", "event", "group", "actor", "part", "frame")
                    and len(args.getlist(key)) == 1 for key in args), "invalid queue replay scope")
        source = args.get("source")
        require(source in ("native", "synthetic"), "invalid queue replay source")
        store, reader = (capture, native_rows) if source == "native" else (synthetic, synthetic_rows)
        if store is None:
            abort(404)
        scope = (identifier(args.get("run")), identifier(args.get("attempt")), digest_text(args.get("sha")), row_id(args.get("event")))
        options = {"reviews": existing_reviews(store.root)} if source == "synthetic" else {}
        try:
            groups = list(reader(store, *scope, **options))
        except Conflict:
            abort(409)
        except (OSError, KeyError, ValueError):
            abort(404)
        for item in groups:
            expected = replay_args(item)
            if not all(args.get(key) == (None if value is None else str(value)) for key, value in expected.items()):
                continue
            return jsonify(event_id=item["event_id"], anchor=item["anchor"], manifest_sha256=item["manifest_sha256"],
                           group=item["group"], actor_id=item["actor_id"], part=item["part"], failure_type=item["failure_type"],
                           event_anchor=item.get("event_anchor", item["anchor"]), scoped_series=len(groups) == 1)
        abort(404)
