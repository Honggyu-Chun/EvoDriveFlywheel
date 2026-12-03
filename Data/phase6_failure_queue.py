"""Project existing, sealed evaluation evidence into a read-only Failure Queue."""

from collections import Counter, defaultdict
import math

from phase6_capture_index import indexed_signals, read_frame, readable_index
from phase6_evaluation_overview import OFFICIAL, score, sealed_json
from phase6_ingest import integer, json_object, require
from phase6_live import CARLA, verified_artifact
from phase6_native_diagnostics import read_diagnostic
from phase6_native_infra import stored_ids
from phase6_review import event_context, existing_reviews, frame_payload
from phase6_route_timeout import EVENT_ID as TIMEOUT_ID, EVENT_TYPE as TIMEOUT_TYPE, MESSAGE as TIMEOUT_MESSAGE
from phase6_route_timeout import checkpoint_record, observed_node, timeout_row
from phase6_timeseries import OFFICIAL_FAILURES, sample_for
from phase6_trigger_lifecycle import INCONSISTENT, SIGNALS, invalid_risk_lifecycles
from phase6_sim_export_check import STREAM_PATHS, rows

UNKNOWN = "unconfirmed"
SYNTHETIC = "synthetic_producer_fixture"
FILTERS = (
    "source_kind", "run", "model", "route", "town", "scenario", "official_failure", "diagnostic_warning", "failure_type",
    "candidate_cause", "severity", "evidence_status", "review_status",
)
CLOCKS = ("world_frame", "simulation_time_us", "route_time_us")
EXPOSURES = "phase6/exposures.jsonl"
OFFICIAL_EVENTS = STREAM_PATHS["official_events"]
MAX_OFFICIAL_EVENT_ROWS = 256
IMPORTANT = {"ego_snapshot_speed", "actual_controller_target_speed", "applied_brake", "related_actor_snapshot_speed",
             "related_actor_snapshot_distance"}
INFRACTIONS = {
    "COLLISION_STATIC": "collisions_layout", "COLLISION_VEHICLE": "collisions_vehicle",
    "COLLISION_PEDESTRIAN": "collisions_pedestrian", "TRAFFIC_LIGHT_INFRACTION": "red_light",
    "STOP_INFRACTION": "stop_infraction", "OUTSIDE_ROUTE_LANES_INFRACTION": "outside_route_lanes",
    "SCENARIO_TIMEOUT": "scenario_timeouts", "YIELD_TO_EMERGENCY_VEHICLE": "yield_emergency_vehicle_infractions",
    "ROUTE_DEVIATION": "route_dev", "VEHICLE_BLOCKED": "vehicle_blocked", "ROUTE_TIMEOUT": "route_timeout",
}


def clock(row, prefix=""):
    values = {key: row.get(prefix + key) for key in CLOCKS}
    return values if all(integer(value) for value in values.values()) else None


def actor(row):
    value = row.get("actor_id")
    return value if integer(value) else None


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def official_signal_matches(official, signal):
    if official is None or signal.get("level") != "A":
        return False
    source = signal.get("source") or {}
    key = source.get("original_event_key")
    if not key or key != official.get("original_event_key"):
        return False
    if actor(official) is not None:
        return actor(official) == actor(signal)
    # A single official Event can own a clip even when the evaluator omitted
    # the Actor. Require the original evaluator identity and occurrence clock.
    return (official.get("actor_id", False) is None and signal.get("actor_id", False) is None
            and level_a_origin_matches(official, signal))


def level_a_origin_matches(official, signal):
    source = signal.get("source") or {}
    occurrence = clock(official, "occurred_")
    return (source.get("original_event_key") == official["original_event_key"]
            and source.get("kind") == "bench2drive_traffic_event"
            and signal.get("event_id") == official.get("event_id")
            and signal.get("event_type") == official.get("event_type")
            and source.get("criterion") == official.get("criterion")
            and source.get("native_event_id") == official.get("native_event_id")
            and source.get("message") == event_message(official)
            and occurrence is not None and clock(source, "occurred_") == occurrence)


def event_message(event):
    return (event.get("payload") or {}).get("message")


def unique_journal_event(official, journal):
    identity = ("original_event_key", "native_event_id", "event_type", "criterion", "actor_id", "criterion_subject_id")
    found = False
    for row in journal:
        if row["event_id"] == official["event_id"]:
            if (any(row.get(key) != official.get(key) for key in identity)
                    or event_message(row) != event_message(official)
                    or clock(row, "occurred_") != clock(official, "occurred_")
                    or clock(row, "first_seen_") != clock(official, "first_seen_")
                    or row["revision"] > official["revision"]):
                return False
            found |= row == official
        elif (row["original_event_key"] == official["original_event_key"]
              or (official.get("native_event_id") is not None and row.get("native_event_id") == official["native_event_id"]
                  and row["criterion"] == official["criterion"])
              or (row["event_type"] == official["event_type"] and event_message(row) == event_message(official))):
            return False
    return found


def partial_official_event(seal, receipt, folder, run, outcome, official, warnings):
    """Corroborate one registered native event while the whole telemetry audit is unavailable."""
    files, scope = seal.meta["files"], seal.scope
    telemetry = seal.meta["telemetry"]
    audit = telemetry.get("official_event_audit") or {}
    label = INFRACTIONS.get(official.get("event_type"))
    if (receipt["source_kind"] != CARLA or receipt.get("evaluation_cohort") != "dev10_first_capture"
            or receipt["statistics"].get("official_route_result_eligible") is not True
            or telemetry.get("state") != "partial" or audit.get("state") != "unavailable"
            or audit.get("reason") != "official_record_or_telemetry_incomplete"
            or telemetry.get("streams", {}).get("official_events") != "present"
            or seal.meta["official"].get("state") != "present" or not {OFFICIAL, OFFICIAL_EVENTS, SIGNALS} <= files.keys()
            or not label or len(warnings) != 1):
        return False

    message = event_message(official)
    record = outcome.get("official_record") or {}
    messages = record.get("infractions", {}).get(label)
    key = official.get("original_event_key")
    signal = warnings[0][1]
    source = signal.get("source") or {}
    first_seen = clock(official, "first_seen_")
    if (not isinstance(message, str) or not message or not isinstance(messages, list)
            or not all(isinstance(value, str) for value in messages) or messages.count(message) != 1
            or not key or official.get("event_id") != f"off:{key}" or not official.get("criterion")
            or any(official.get(field) != value for field, value in scope.items())
            or "actor_id" not in official or official["actor_id"] != actor(official)
            or "actor_id" not in signal or signal["actor_id"] != actor(signal) or actor(signal) != actor(official)
            or signal.get("level") != "A" or signal.get("phase") != "detected"
            or not level_a_origin_matches(official, signal) or first_seen is None or clock(source) != first_seen
            or signal.get("route_time_us") != first_seen["route_time_us"]):
        return False
    values = (official["payload"].get("values") or {})
    other_actor = (values.get("other_actor") or {}).get("actor_id")
    if any(value is not None and (not integer(value) or value != actor(official))
           for value in (values.get("actor_id"), other_actor)):
        return False

    attempt = sealed_json(seal, receipt, folder, "attempt.json")
    artifact = outcome.get("official_artifact") or {}
    if (run.get("run_id") != scope["evaluation_batch_id"] or run.get("data_role") != "evaluation_only"
            or scope["route_id"] not in run.get("route_ids", [])
            or attempt.get("run_id") != scope["evaluation_batch_id"] or attempt.get("route") != scope["route_id"]
            or any(attempt.get(field) != scope[field] for field in ("evaluation_batch_id", "evaluation_run_id", "attempt_id"))
            or outcome.get("state") not in {"completed", "driving_failed"} or outcome["state"] != receipt["execution_state"]
            or record.get("route_id") != f"RouteScenario_{scope['route_id']}_rep0"
            or any(files[OFFICIAL][field] != artifact.get(field) for field in ("bytes", "sha256"))):
        return False
    checkpoint = sealed_json(seal, receipt, folder, OFFICIAL)
    result = checkpoint.get("_checkpoint") or {}
    if (checkpoint.get("eligible") is not True or checkpoint.get("entry_status") != "Finished"
            or result.get("progress") != [1, 1] or result.get("records") != [record]
            or not unique_journal_event(official, rows(verified_artifact(folder, receipt, OFFICIAL_EVENTS)))):
        return False
    # The replay index and the sealed signal journal must name the same single Level A detection.
    level_a = (row for row in rows(verified_artifact(folder, receipt, SIGNALS)) if row.get("level") == "A"
               and (row.get("event_id") == official["event_id"]
                    or (row.get("source") or {}).get("original_event_key") == key))
    return next(level_a, None) == signal and next(level_a, None) is None


def warning_groups(event_id, official, signals):
    """Use the producer event lifecycle and Actor. Bind Level A only by exact original-event key."""
    warning_only, attached = defaultdict(list), []
    for source_row, signal in signals:
        require(signal.get("event_id") == event_id, "warning identity disagrees with the sealed event index")
        if official_signal_matches(official, signal):
            attached.append((source_row, signal))
        else:
            actor_id = actor(signal)
            lifecycle_bound = signal.get("level") == "B" and actor_id is not None
            warning_only[actor_id, None if lifecycle_bound else source_row].append((source_row, signal))
    if official is not None:
        yield "official", actor(official), None, official, attached
    for (actor_id, part), entries in warning_only.items():
        yield "warning", actor_id, part, None, entries


def warning_links(event_id, signals):
    return [{
        "event_id": event_id, "warning_id": signal.get("warning_id"),
        "source_file": "phase6-evidence/signals.jsonl", "journal_index_row": row_number,
        "level": signal.get("level"), "phase": signal.get("phase"), "actor_id": actor(signal),
        "original_event_key": (signal.get("source") or {}).get("original_event_key"),
        "native_event_id": (signal.get("source") or {}).get("native_event_id"),
        "clock": clock(signal.get("source") or {}),
        "reason": (signal.get("source") or {}).get("missing_reason") or signal.get("reason"),
    } for row_number, signal in signals]


def warning_metrics(signals):
    values = []
    for _, signal in signals:
        source = signal.get("source") or {}
        if signal.get("level") != "B" or source.get("applicable") is not True:
            continue
        for name, value, unit in (("ttc", signal.get("ttc_s"), "s"), ("clearance", source.get("gap_m"), "m"),
                                  ("closing_speed", source.get("closing_mps"), "m/s")):
            if numeric(value):
                values.append({"name": name, "value": value, "unit": unit, "clock": clock(source), "phase": signal.get("phase")})
    return values


def phase_clock(signals, phase):
    return next((value for _, row in signals if row.get("phase") == phase
                 and (value := clock(row.get("source") or {})) is not None
                 and row.get("route_time_us") == value["route_time_us"]), None)


def review_status(reviews, bundle, event_id):
    if reviews is None:
        return {"status": UNKNOWN, "reason": "review_store_unavailable", "revision": None}
    history = reviews.read(bundle, event_id)
    if not history:
        return {"status": "unreviewed", "reason": None, "revision": None}
    latest = history[-1]
    return {"status": "reviewed", "reason": None, "revision": latest["review_revision"], "judgment": latest["judgment"]}


def metadata(scope, digest, source, model, town, scenario, official, outcome):
    return {**scope, "manifest_sha256": digest, "source_kind": source, "model": model, "town": town, "scenario": scenario,
            "official_result": official, "execution_state": outcome}


def summary(meta, event_id, group, actor_id, part, official, warnings, *,
            diagnostic=None, legacy=None, evidence, review, anchor, measurements=()):
    occur = clock(official or {}, "occurred_")
    observed = clock(official or {}, "first_seen_")
    begin, end = (phase_clock(warnings, phase) for phase in ("candidate", "ended"))
    diagnostics = diagnostic.document["diagnostics"] if diagnostic else []
    legacy = legacy or {}
    old = legacy.get("automatic_diagnosis") or {}
    candidates = diagnostic.document["root_cause_candidates"] if diagnostic else old.get("candidate_causes", [])
    metrics = warning_metrics(warnings)
    for rule in diagnostics:
        for item in rule["observed_metrics"]:
            if item["quantity"] in IMPORTANT and numeric(item["value"]):
                sample = {"name": item["quantity"], "value": item["value"], "unit": item["unit"],
                          "clock": next((time for source in item["sources"] if (time := clock(source))), None)}
                if sample not in metrics:
                    metrics.append(sample)
    for key, value in (old.get("observed_metrics") or {}).items():
        if numeric(value):
            metrics.append({"name": key, "value": value, "unit": "µs" if key == "prediction_age_us" else None, "clock": None})

    for sample in measurements:
        if not any((item["name"], item["clock"]) == (sample["name"], sample["clock"]) for item in metrics):
            metrics.append(sample)

    finding_rows = [{key: rule[key] for key in ("diagnostic_id", "rule_id", "evidence_status")} for rule in diagnostics]
    if legacy:
        finding_rows.append({"diagnostic_id": None, "rule_id": legacy["rule_id"], "evidence_status": UNKNOWN})
    has_warning = bool(old) or any(row.get("level") == "B" for _, row in warnings) or any(
        rule["evidence_status"] == "SUPPORTED" for rule in diagnostics)
    warning_state = ("present" if has_warning else "none" if diagnostics and all(
        row["evidence_status"] != "INSUFFICIENT_EVIDENCE" for row in diagnostics) else UNKNOWN)
    fail_type = (official or {}).get("event_type")
    failure_status = UNKNOWN
    if fail_type in OFFICIAL_FAILURES:
        failure_status = ("fixture_recorded" if meta["source_kind"] != CARLA else "confirmed"
                          if meta["official_result"]["corroborated"] else UNKNOWN)
    elif group == "warning":
        failure_status = "unlinked"
        types = {row.get("event_type") for _, row in warnings if row.get("event_type")}
        fail_type = next(iter(types)) if len(types) == 1 else "risk_warning" if has_warning else None
    if candidates:
        reason = "supported_diagnostic_candidates"
    elif any(row.get("level") == "B" for _, row in warnings):
        reason = "recorded_risk_warning"
    elif official:
        reason = "check_evaluator_event"
    else:
        reason = "warning_event_relation_unconfirmed"
    severity_values = {item.get("severity") for item in [official or {}, *(row for _, row in warnings)]
                       if isinstance(item.get("severity"), str)}
    return {**meta, "event_id": event_id, "group": group, "actor_id": actor_id, "part": part,
            "original_event_key": (official or {}).get("original_event_key"), "native_event_id": (official or {}).get("native_event_id"),
            "event_revision": (official or {}).get("revision"), "official_failure": failure_status,
            "diagnostic_warning": warning_state, "failure_type": fail_type, "severity": next(iter(severity_values)) if len(severity_values) == 1 else None,
            "warning_rows": warning_links(event_id, warnings), "findings": finding_rows,
            "candidate_causes": candidates, "metrics": metrics[:20], "review_reason": reason, "evidence": evidence, "review": review,
            "occurred": occur, "first_seen": observed, "start": begin, "end": end, "anchor": anchor,
            "diagnosis_sha256": diagnostic.sha if diagnostic else None,
            "missing_reasons": {
                "model": None if meta["model"] else "recorded_model_missing",
                "town": None if meta["town"] else "recorded_town_missing",
                "scenario": None if meta["scenario"] else "scenario_binding_missing",
                "official_failure": None if failure_status != UNKNOWN else "official_failure_not_corroborated",
                "diagnostic_warning": None if warning_state != UNKNOWN else "diagnostic_evidence_missing_or_incomplete",
                "failure_type": None if fail_type else "warning_type_missing",
                "candidate_cause": None if candidates else "no_supported_cause_recorded",
                "severity": None if len(severity_values) == 1 else "severity_not_recorded_or_conflicting",
                "occurred": None if occur else (official or {}).get("occurred_time_missing_reason") or "occurrence_not_recorded",
                "start": None if begin else "event_start_not_recorded", "end": None if end else "event_end_not_recorded",
            }}


def native_events(db, event_id):
    if event_id is None:
        yield from (row[0] for row in db.execute("SELECT DISTINCT event FROM events ORDER BY event"))
    else:
        yield event_id


def native_clock(db, choices):
    for time in choices:
        if time is None:
            continue
        found = db.execute("SELECT row FROM frames WHERE kind='observations' AND frame=? LIMIT 1", (time["world_frame"],)).fetchone()
        if found and clock(json_object(found[0].encode())) == time:
            return time
    return None


def scenario_types(seal, receipt, folder):
    if EXPOSURES not in seal.meta["files"]:
        return {}
    types = defaultdict(set)
    for row in rows(verified_artifact(folder, receipt, EXPOSURES)):
        if row.get("scenario_id") and row.get("scenario_type"):
            types[row["scenario_id"]].add(row["scenario_type"])
    return {key: next(iter(values)) for key, values in types.items() if len(values) == 1}


def evidence_for(seal, db, event, group, actor_id, diagnostic, anchor, official, *, timeout_signal=None):
    declared = seal.meta["evidence"]
    clip = db.execute("SELECT video,row FROM videos WHERE event=? ORDER BY video", (event,))
    clips = [(video, json_object(raw.encode())) for video, raw in clip]
    level = "A" if group == "official" else "B"
    timeout_video = {}
    if event == TIMEOUT_ID:
        matches = [(video, row) for video, row in clips if timeout_signal is not None
                   and row.get("actor_id", False) is None and row.get("signal") == timeout_signal]
        associated = [matches[0][1]] if len(matches) == 1 else []
        if associated:
            timeout_video["video_id"] = matches[0][0]
    else:
        associated = [row for _, row in clips if row.get("actor_id", False) == actor_id
                      and (signal := row.get("signal") or {}).get("level") == level
                      and (actor_id is not None or (group == "official" and official_signal_matches(official, signal)))]
    if associated:
        missing = sorted({reason for item in associated for reason in item.get("partial_reasons", [])})
        windows = [{"start_route_time_us": item.get("actual_first_route_time_us"),
                    "end_route_time_us": item.get("actual_last_route_time_us"),
                    "requested_start_route_time_us": item.get("requested_start_route_time_us"),
                    "requested_end_route_time_us_exclusive": item.get("requested_end_route_time_us_exclusive")}
                   for item in associated]
        return {"status": "partial" if any(row.get("state") == "partial" for row in associated) else "available",
                "reason": " · ".join(missing) or None, "media_windows": windows, **timeout_video}
    if diagnostic or anchor is not None:
        return {"status": "partial", "reason": declared.get("reason") or "no_linked_clip", "media_windows": []}
    return {"status": "insufficient" if declared.get("state") in {"not_requested", "missing_error", "no_records"} else UNKNOWN,
            "reason": declared.get("reason") or "no_linked_clip", "media_windows": []}


def recorded_measurements(frame, at):
    if not frame:
        return []
    sample = sample_for(frame["observation"], frame["controls"], [], [], None)
    names = (("ego_speed", "ego_snapshot_speed", "m/s"), ("target_speed", "actual_controller_target_speed", "m/s"),
             ("brake", "applied_brake", "0–1"))
    return [{"name": name, "value": sample["values"][key]["value"], "unit": unit, "clock": at}
            for key, name, unit in names if sample["values"][key]["value"] is not None]


def timeout_summary(seal, receipt, folder, db, plan, model, disposition, record, include_route_results):
    node, detection = observed_node(db, seal, receipt, folder)
    if node is None and not include_route_results:
        return None
    result = {"status": record["status"], "corroborated": True, "driving_score": score(record, "score_composed"),
              "route_completion": score(record, "score_route"), "reason": None}
    scenario = plan.get("scenario")
    meta = metadata(seal.scope, seal.digest, receipt["source_kind"], model.get("model_id") or model.get("name"),
                    plan.get("town"), scenario, result, disposition["state"])
    meta["scenario_basis"] = "planned_route_xml" if scenario else None
    anchor = clock(node, "first_seen_") if node is not None else None
    signal = detection[1] if detection else None
    evidence = (evidence_for(seal, db, TIMEOUT_ID, "official", None, None, anchor, node, timeout_signal=signal)
                if node is not None else {"status": "insufficient", "reason": "timeout_checkpoint_only", "media_windows": []})
    if signal and "video_tiers" in receipt:
        clips = db.execute("SELECT clip,row FROM camera_clips WHERE event=? ORDER BY clip", (TIMEOUT_ID,))
        evidence["camera_clip_ids"] = [clip for clip, raw in clips if (item := json_object(raw.encode())).get("signal") == signal
                                       and item.get("actor_id", False) is None]
    row = summary(meta, TIMEOUT_ID if node is not None else None, "official" if node is not None else "route_result",
                  None, None, node, [detection] if detection else [], evidence=evidence,
                  review={"status": UNKNOWN, "reason": "native_review_store_unavailable", "revision": None},
                  anchor=anchor, measurements=recorded_measurements(read_frame(db, anchor["world_frame"]), anchor) if anchor else [])
    row["missing_reasons"]["official_failure"] = None
    return {**row, "failure_type": TIMEOUT_TYPE, "official_failure": "confirmed", "event_anchor": anchor,
            "review_reason": "timeout_checkpoint_only" if node is None else row["review_reason"],
            "route_timeout": {"basis": "checkpoint_only" if node is None else "node_observed",
                              "message": TIMEOUT_MESSAGE, "detection": clock(signal["source"]) if signal else None}}


def native_rows(store, run, attempt, digest=None, event_id=None, *, include_route_results=True):
    seal, receipt, folder = store.read(run, attempt, digest)
    if receipt.get("execution_state") in {"infrastructure_error", "interrupted"}:
        return
    original = sealed_json(seal, receipt, folder, "run.json")
    disposition = sealed_json(seal, receipt, folder, "outcome.json")
    plan = next((row for row in original.get("routes", []) if row.get("route") == seal.scope["route_id"]), {})
    model = original.get("model") or {}
    record = disposition.get("official_record") or {}
    audit = seal.meta["telemetry"].get("official_event_audit") or {}
    diagnostic = read_diagnostic(store, seal, folder, receipt)
    observed_scenarios = None
    with readable_index(store.index(folder, receipt)) as db:
        for event in native_events(db, event_id):
            if event == TIMEOUT_ID:
                continue
            indexed = list(db.execute("SELECT row FROM events WHERE event=? AND kind='official' ORDER BY rowid LIMIT ?",
                                      (event, MAX_OFFICIAL_EVENT_ROWS + 1)))
            require(len(indexed) <= MAX_OFFICIAL_EVENT_ROWS, "failure queue official event exceeds the sealed row limit")
            official_rows = [json_object(raw.encode()) for raw, in indexed]
            official_rows = [row for row in official_rows if not timeout_row(row)]
            signals = ((offset, row) for offset, row in indexed_signals(db, event) if not timeout_row(row))
            last = max(official_rows, key=lambda row: row["revision"], default=None)
            for group, actor_id, part, official, warnings in warning_groups(event, last, signals):
                inconsistent = bool(invalid_risk_lifecycles(row for _, row in warnings))
                if inconsistent:
                    warnings = []
                found = diagnostic if official and diagnostic and diagnostic.document["event_id"] == event else None
                if official and official["event_type"] not in OFFICIAL_FAILURES and not warnings and not found:
                    continue
                raw_message = event_message(official) if official else None
                label = INFRACTIONS.get(official["event_type"]) if official else None
                messages = record.get("infractions", {}).get(label)
                corroborated = (isinstance(raw_message, str) and isinstance(messages, list) and raw_message in messages
                                and audit.get("counts", {}).get(label, {}).get("messages_match") is True)
                valid = receipt["statistics"].get("official_route_result_eligible") is True
                if valid and official and official["event_type"] in OFFICIAL_FAILURES and not corroborated:
                    corroborated = partial_official_event(seal, receipt, folder, original, disposition, official, warnings)
                official_result = {"status": record.get("status"), "corroborated": bool(corroborated and valid),
                                   "driving_score": score(record, "score_composed") if valid else None,
                                   "route_completion": score(record, "score_route") if valid else None,
                                   "reason": seal.meta["official"].get("reason")}
                scenario = plan.get("scenario")
                if group == "warning":
                    if observed_scenarios is None:
                        observed_scenarios = scenario_types(seal, receipt, folder)
                    ids = {scenario_id for _, row in warnings
                           if (scenario_id := (row.get("source") or {}).get("scenario_id")) is not None}
                    scenario = observed_scenarios.get(next(iter(ids))) if len(ids) == 1 else None
                meta = metadata(seal.scope, seal.digest, receipt["source_kind"], model.get("model_id") or model.get("name"),
                                plan.get("town"), scenario, official_result, disposition.get("state"))
                meta["scenario_basis"] = ("linked_exposure_journal" if group == "warning" else "planned_route_xml") if scenario else None
                event_clocks = [
                    clock(official or {}, "occurred_"), clock(official or {}, "first_seen_"),
                    phase_clock(warnings, "candidate"), phase_clock(warnings, "detected"),
                ]
                event_anchor = native_clock(db, event_clocks)
                diagnostic_clock = found.anchors.get(found.document["requested_world_frame"]) if found else None
                anchor = native_clock(db, [diagnostic_clock]) or event_anchor
                frame = read_frame(db, anchor["world_frame"]) if anchor else None
                evidence = ({"status": "insufficient", "reason": INCONSISTENT, "media_windows": []} if inconsistent
                            else evidence_for(seal, db, event, group, actor_id, found, anchor, official))
                result = summary(meta, event, group, actor_id, part, official, warnings, diagnostic=found,
                                 evidence=evidence,
                                 review={"status": UNKNOWN, "reason": "native_review_store_unavailable", "revision": None},
                                 anchor=anchor, measurements=recorded_measurements(frame, anchor))
                if inconsistent:
                    result.update(failure_type="risk_warning", review_reason=INCONSISTENT)
                    for field in ("diagnostic_warning", "start", "end"):
                        result["missing_reasons"][field] = INCONSISTENT
                yield {**result, "event_anchor": event_anchor}
        if event_id in (None, TIMEOUT_ID):
            timeout = checkpoint_record(seal, receipt, folder, original, disposition)
            if timeout:
                row = timeout_summary(seal, receipt, folder, db, plan, model, disposition, timeout,
                                      include_route_results and event_id is None)
                if row:
                    yield row


def synthetic_rows(store, run, attempt, digest=None, event_id=None, *, reviews=None):
    bundle = store.read(run, attempt, digest)
    meta = metadata({key: bundle.manifest[key] for key in ("evaluation_batch_id", "evaluation_run_id", "attempt_id", "route_id")},
                    bundle.digest, SYNTHETIC, bundle.manifest.get("model_id"), bundle.manifest.get("town"), bundle.manifest.get("scenario"),
                    {"status": None, "corroborated": False, "reason": "synthetic_evaluator_result_unavailable"}, None)
    for event in sorted({row["event_id"] for row in bundle.records["official_events"]}):
        if event_id is not None and event != event_id:
            continue
        context = event_context(bundle, event)
        official = context["event"]
        diagnosis = context["automatic_diagnosis"]
        if official["event_type"] not in OFFICIAL_FAILURES and not diagnosis and official["event_type"] != "TEST_MISSING_EVIDENCE":
            continue
        chosen = None
        for at in (clock(official, "occurred_"), clock(official, "first_seen_")):
            if at and any(clock(row) == at for row in bundle.records["observations"]):
                chosen = at
                break
        frame = frame_payload(bundle, chosen["world_frame"]) if chosen else None
        yield summary(meta, event, "official", actor(official), None, official, [], legacy=diagnosis,
                      evidence={"status": context["evidence_state"], "reason": "no_linked_diagnostic_evidence" if not diagnosis else None,
                                "media_windows": []},
                      review=review_status(reviews, bundle, event), anchor=chosen, measurements=recorded_measurements(frame, chosen))


def iter_queue(capture, synthetic):
    for store, reader in ((capture, native_rows), (synthetic, synthetic_rows)):
        if store is None:
            continue
        options = {"reviews": existing_reviews(store.root)} if reader is synthetic_rows else {}
        for run, attempt in stored_ids(store.root / "sealed"):
            yield from reader(store, run, attempt, **options)


def filter_values(item):
    return {key: [str(value) if value is not None else UNKNOWN] for key, value in {
        "source_kind": item["source_kind"], "run": item["evaluation_run_id"], "model": item["model"], "route": item["route_id"],
        "town": item["town"], "scenario": item["scenario"], "official_failure": item["official_failure"],
        "diagnostic_warning": item["diagnostic_warning"], "failure_type": item["failure_type"], "severity": item["severity"],
        "evidence_status": item["evidence"]["status"], "review_status": item["review"]["status"],
    }.items()} | {"candidate_cause": item["candidate_causes"] or [UNKNOWN]}


def queue_page(rows, filters, offset, limit):
    options = {key: Counter() for key in FILTERS}
    total, page = 0, []
    for row in rows:
        values = filter_values(row)
        for key in FILTERS:
            options[key].update(set(values[key]))
        if any(value not in values[key] for key, value in filters.items()):
            continue
        if offset <= total < offset + limit:
            page.append(row)
        total += 1
    return {"groups": page, "facets": {key: dict(sorted(items.items())) for key, items in options.items()},
            "total": total, "offset": offset, "limit": limit}
