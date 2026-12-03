"""Read the evaluator's Route Timeout and its separately recorded node evidence."""

from itertools import islice

from phase6_evaluation_overview import OFFICIAL, TERMINAL, official_infraction_inventory_error, sealed_json
from phase6_ingest import integer, json_object
from phase6_live import CARLA, verified_artifact
from phase6_sim_export_check import STREAM_PATHS, rows

EVENT_TYPE = "ROUTE_TIMEOUT"
EVENT_KEY = "route_timeout_node"
EVENT_ID = "off:route_timeout_node"
CRITERION = "RouteTimeoutBehavior"
SOURCE_KIND = "bench2drive_route_timeout_node"
MESSAGE = "Route timeout."
CLOCK_MISSING = "route timeout transition clock was not observed"
OFFICIAL_EVENTS = STREAM_PATHS["official_events"]
SIGNALS = "phase6-evidence/signals.jsonl"
CLOCKS = ("world_frame", "simulation_time_us", "route_time_us")
RECORD_STATUSES = {
    "completed": ("Completed",),
    "driving_failed": ("Failed", "Failed - Agent timed out", "Failed - Agent got blocked", "Failed - Agent deviated from the route"),
}


def timeout_row(row):
    source = row.get("source")
    if not isinstance(source, dict):
        source = {}
    return (row.get("event_id") == EVENT_ID or row.get("event_type") == EVENT_TYPE
            or row.get("original_event_key") == EVENT_KEY or source.get("kind") == SOURCE_KIND
            or source.get("original_event_key") == EVENT_KEY)


def checkpoint_record(seal, receipt, folder, run, outcome):
    """Confirm the result from the original checkpoint, independently of detection."""
    record = outcome.get("official_record")
    scope = seal.scope
    if (seal.meta.get("source_kind") != CARLA or receipt["source_kind"] != CARLA
            or receipt["statistics"].get("official_route_result_eligible") is not True
            or outcome.get("state") not in TERMINAL or outcome["state"] != receipt.get("execution_state")
            or not isinstance(record, dict)):
        return None
    inventory = record.get("infractions")
    if not isinstance(inventory, dict) or inventory.get("route_timeout") != [MESSAGE]:
        return None
    if (official_infraction_inventory_error(record) or record.get("status") not in RECORD_STATUSES[outcome["state"]]
            or record.get("route_id") != f"RouteScenario_{scope['route_id']}_rep0"
            or run.get("data_role") != "evaluation_only" or run.get("run_id") != scope["evaluation_batch_id"]
            or scope["route_id"] not in run.get("route_ids", [])):
        return None
    spec = seal.meta["files"].get(OFFICIAL)
    artifact = outcome.get("official_artifact")
    if (seal.meta["official"].get("state") != "present" or not spec or spec.get("role") != "official_evaluator_json"
            or not isinstance(artifact, dict) or any(artifact.get(key) != spec[key] for key in ("bytes", "sha256"))):
        return None
    attempt = sealed_json(seal, receipt, folder, "attempt.json")
    if (attempt.get("run_id") != scope["evaluation_batch_id"] or attempt.get("route") != scope["route_id"]
            or any(attempt.get(key) != scope[key] for key in ("evaluation_batch_id", "evaluation_run_id", "attempt_id"))):
        return None
    checkpoint = sealed_json(seal, receipt, folder, OFFICIAL)
    result = checkpoint.get("_checkpoint")
    if (checkpoint.get("eligible") is True and checkpoint.get("entry_status") == "Finished"
            and isinstance(result, dict) and result.get("progress") == [1, 1] and result.get("records") == [record]):
        return record
    return None


def clock_values(row, prefix=""):
    return tuple(row.get(prefix + key) for key in CLOCKS)


def valid_node(row, scope):
    payload = row.get("payload")
    if not isinstance(payload, dict) or not isinstance(values := payload.get("values"), dict):
        return False
    transition = values.get("transition_observed")
    first = clock_values(row, "first_seen_")
    occurrence = clock_values(row, "occurred_")
    reason = row.get("occurred_time_missing_reason")
    return (row.get("event_id") == EVENT_ID and row.get("event_type") == EVENT_TYPE
            and row.get("original_event_key") == EVENT_KEY and row.get("criterion") == CRITERION
            and row.get("actor_id", False) is None and row.get("native_event_id", False) is None
            and integer(row.get("revision")) and row["revision"] > 0
            and integer(row.get("criterion_subject_id"))
            and all(row.get(key) == value for key, value in scope.items())
            and payload.get("message") == MESSAGE and values.get("source") == SOURCE_KIND
            and values.get("phase") in ("after_tick", "after_stop") and values.get("native_timeout") is True
            and all(integer(value) for value in first) and first == clock_values(row)
            and all(integer(value) for value in clock_values(row))
            and all("occurred_" + key in row for key in CLOCKS)
            and ((transition is True and values["phase"] == "after_tick" and all(integer(value) for value in occurrence)
                  and occurrence == first and reason is None)
                 or (transition is False and occurrence == (None, None, None) and reason == CLOCK_MISSING)))


def valid_signal(node, signal, scope):
    source = signal.get("source")
    if not isinstance(source, dict):
        return False
    first = clock_values(node, "first_seen_")
    occurrence = clock_values(source, "occurred_")
    return (signal.get("event_id") == EVENT_ID and signal.get("event_type") == EVENT_TYPE
            and signal.get("level") == "A" and signal.get("phase") == "detected" and signal.get("actor_id", False) is None
            and source.get("kind") == SOURCE_KIND and source.get("original_event_key") == EVENT_KEY
            and source.get("criterion") == CRITERION and source.get("native_event_id", False) is None
            and source.get("message") == MESSAGE and integer(signal.get("route_time_us")) and signal["route_time_us"] == first[2]
            and all(integer(value) for value in clock_values(source))
            and clock_values(source) == first and all("occurred_" + key in source for key in CLOCKS)
            and occurrence == clock_values(node, "occurred_")
            and all(value is None or integer(value) for value in occurrence)
            and source.get("occurred_time_missing_reason") == node.get("occurred_time_missing_reason")
            and all(item.get(key, value) == value for item in (signal, source) for key, value in scope.items()))


def indexed_row(db, seal, receipt, folder, name, kind):
    if name not in seal.meta["files"]:
        return None
    candidates = islice((row for row in rows(verified_artifact(folder, receipt, name)) if timeout_row(row)), 2)
    row = next(candidates, None)
    if row is None or next(candidates, None) is not None:
        return None
    indexed = db.execute("SELECT rowid,row FROM events WHERE event=? AND kind=? LIMIT 2", (EVENT_ID, kind)).fetchall()
    if len(indexed) == 1 and json_object(indexed[0][1].encode()) == row:
        return indexed[0][0], row
    return None


def observed_node(db, seal, receipt, folder):
    indexed = indexed_row(db, seal, receipt, folder, OFFICIAL_EVENTS, "official")
    if indexed is None or not valid_node(indexed[1], seal.scope):
        return None, None
    _, node = indexed
    first = clock_values(node, "first_seen_")
    if db.execute("SELECT MAX(frame) FROM frames WHERE kind='observations'").fetchone()[0] != first[0]:
        return None, None
    observed = db.execute("SELECT row FROM frames WHERE kind='observations' AND frame=? LIMIT 2", (first[0],)).fetchall()
    if len(observed) != 1:
        return None, None
    frame = json_object(observed[0][0].encode())
    ego_pose = frame.get("ego_pose") or {}
    velocity = ego_pose.get("snapshot_velocity") or {}
    if (clock_values(frame) != first or not all(integer(value) for value in clock_values(frame))
            or any(frame.get(key) != value for key, value in seal.scope.items())
            or velocity.get("ego_actor_id", node["criterion_subject_id"]) != node["criterion_subject_id"]):
        return None, None
    signal = indexed_row(db, seal, receipt, folder, SIGNALS, "signal")
    return node, signal if signal and valid_signal(node, signal[1], seal.scope) else None
