"""Admit explicitly selected, same-condition replay references without aligning clocks."""

from phase6_capture_index import readable_index, read_timeline
from phase6_evaluation_overview import official_infraction_inventory_error, sealed_json
from phase6_failure_queue import clock
from phase6_ingest import json_object
from phase6_live import CARLA, TEST, verified_artifact
from phase6_timeseries import OFFICIAL_FAILURES

SYNTHETIC_REFERENCE = "synthetic_replay_comparison_reference_v1"


def official_infraction_reason(record):
    reason = official_infraction_inventory_error(record)
    return reason or ("reference_contains_official_infraction" if record["num_infractions"] else None)


def attempt_facts(seal, receipt, folder):
    run = sealed_json(seal, receipt, folder, "run.json")
    outcome = sealed_json(seal, receipt, folder, "outcome.json")
    route = next((row for row in run.get("routes", []) if row.get("route") == seal.scope["route_id"]), {})
    return run, outcome, route


def compare_reference(store, primary, reference):
    primary_seal, primary_receipt, primary_folder = primary
    seal, receipt, folder = reference
    if "index_identity" not in primary_receipt or "index_identity" not in receipt:
        return "unconfirmed", "infrastructure_or_telemetry_missing", None
    if (primary_seal.scope["evaluation_run_id"], primary_seal.scope["attempt_id"]) == (
            seal.scope["evaluation_run_id"], seal.scope["attempt_id"]):
        return "unconfirmed", "same_attempt", None
    if primary_seal.meta["source_kind"] != seal.meta["source_kind"]:
        return "unconfirmed", "different_source", None
    a, a_outcome, a_route = attempt_facts(*primary)
    b, outcome, route = attempt_facts(*reference)
    if a_outcome.get("state") not in {"completed", "driving_failed"}:
        return "unconfirmed", "primary_incomplete", None
    if not a_route or seal.scope["route_id"] != primary_seal.scope["route_id"] or route != a_route:
        return "unconfirmed", "route_or_xml_unmatched", None
    keys = ("set", "manifest_sha256", "protocol", "model")
    if any(not a.get(key) or a[key] != b.get(key) for key in keys):
        return "unconfirmed", "run_conditions_unmatched", None
    kind = seal.meta["source_kind"]
    record = outcome.get("official_record") or {}
    if (outcome.get("state") != "completed" or receipt["official"].get("state") != "present"
            or record.get("status") not in {"Completed", "Perfect"}):
        return "unconfirmed", "normal_result_unverified", None
    if kind == CARLA:
        reason = official_infraction_reason(record)
        if reason:
            return "unconfirmed", reason, None
    else:
        infractions = record.get("infractions")
        if not isinstance(infractions, dict) or any(values != [] for values in infractions.values()):
            return "unconfirmed", "normal_result_unverified", None
    scores = record.get("scores") or {}
    if scores.get("score_route") != 100 or scores.get("score_penalty") != 1 or scores.get("score_composed") != 100:
        return "unconfirmed", "normal_result_unverified", None
    if receipt["telemetry"].get("state") != "complete" or receipt["telemetry"].get("official_event_audit", {}).get("state") != "matched":
        return "unconfirmed", "normal_telemetry_unverified", None
    if kind == TEST:
        if b.get("fixture_provenance") != SYNTHETIC_REFERENCE:
            return "unconfirmed", "normal_result_unverified", None
    elif kind == CARLA:
        first_weather = (a_outcome.get("official_record") or {}).get("weather_id")
        if first_weather is None or first_weather != record.get("weather_id"):
            return "unconfirmed", "weather_unmatched", None
        if receipt["statistics"].get("official_route_result_eligible") is not True or not receipt.get("producer_lock_sha256"):
            return "unconfirmed", "normal_result_unverified", None
        if receipt["profile"].get("mode") != "full" or receipt["evidence"].get("state") != "complete":
            return "unconfirmed", "risk_evidence_unverified", None
    else:
        return "unconfirmed", "different_source", None

    with readable_index(store.index(folder, receipt)) as db:
        for journal, raw in db.execute("SELECT kind,row FROM events"):
            row = json_object(raw.encode())
            if (journal == "official" and row.get("event_type") in OFFICIAL_FAILURES
                    or journal == "signal" and row.get("level") in {"A", "B"}):
                return "unconfirmed", "reference_contains_failure_or_risk", None
        for video_id in ("reference", "route_overview"):
            video = read_timeline(db, video_id, 0, 1)
            if not video or not video["frames"] or video["metadata"].get("state") != "complete":
                continue
            first = video["frames"][0]
            first_clock = clock(first)
            observation = db.execute("SELECT row FROM frames WHERE kind='observations' AND frame=?", (first["world_frame"],)).fetchone()
            if first_clock is None or not observation or clock(json_object(observation[0].encode())) != first_clock:
                continue
            verified_artifact(folder, receipt, video["artifact"])
            return ("synthetic_reference" if kind == TEST else "confirmed_route_reference"), None, {
                "video_id": video["video_id"], "artifact": video["artifact"],
                "video_sha256": seal.meta["files"][video["artifact"]]["sha256"], "first_frame": first_clock,
                "route": route, "traffic_seed": b["protocol"].get("traffic_manager_seed"),
                "weather_id": record.get("weather_id"), "official_status": record["status"],
                "model": b["model"].get("model_id") or b["model"].get("name"),
            }
    return "unconfirmed", "complete_reference_video_missing", None
