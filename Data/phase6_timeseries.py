"""Read same-Attempt native telemetry without filling gaps or deriving labels."""

from collections import defaultdict
from functools import lru_cache
import json
from math import hypot, isfinite

from phase6_capture_index import bounded, decoded, page_size, recorded_signals
from phase6_ingest import integer, require
from phase6_route_timeout import timeout_row
from phase6_sim_export_check import STREAM_PATHS, rows
from phase6_trigger_lifecycle import INCONSISTENT

FRAME_SPAN = 600
DEFAULT_SPAN = 95
EVENT_LIMIT = 128
EXPOSURES = STREAM_PATHS["exposures"]
CLOCKS = ("world_frame", "simulation_time_us", "route_time_us")

# Each missing value carries a reason. Context-specific reasons may refine these defaults.
METRICS = {
    "ego_speed": ("m/s", "snapshot_velocity_not_recorded"),
    "target_speed": ("m/s", "applied_target_speed_not_recorded"),
    "actor_speed": ("m/s", "same_frame_actor_velocity_not_recorded"),
    "clearance": ("m", "same_lane_footprint_gap_not_recorded"),
    "ttc": ("s", "applicable_ttc_not_recorded"),
    "headway": ("s", "headway_not_recorded_or_validated"),
    "acceleration": ("m/s²", "acceleration_not_recorded"),
    "jerk": ("m/s³", "jerk_not_recorded"),
    "steering": ("", "applied_steering_not_recorded"),
    "throttle": ("", "applied_throttle_not_recorded"),
    "brake": ("", "applied_brake_not_recorded"),
    "cross_track_error": ("m", "cross_track_reference_not_validated"),
    "route_progress": ("", "per_frame_route_progress_not_recorded"),
}
MARKER_TYPES = ("scenario_activation", "exposure_start", "candidate", "failure_detection", "official_failure", "recovery", "event_end")
SOURCES = {
    "ego_snapshot": "phase6/observations.jsonl · ego_pose.snapshot_velocity · CARLA World XYZ 속도 벡터의 크기",
    "applied_control": "phase6/controls.jsonl · 같은 Frame과 시각의 실제 적용 행",
    "applied_target": "phase6/controls.jsonl · 실제 적용 행의 Controller reference.target_speed_mps",
    "actor_snapshot": "phase6-tiers/camera-clips.jsonl · 같은 Frame/관측의 CARLA World Actor 속도 벡터의 크기",
    "risk_signal": "phase6-evidence/signals.jsonl · 같은 차로의 종방향 차체 간격 또는 Producer TTC",
    "trigger_signal": "phase6-evidence/signals.jsonl · Producer의 후보·감지·회복 후보·종료 행",
    "exposure": "phase6/exposures.jsonl · 최초로 기록된 활성 또는 노출 확인",
    "official_event": "phase6/official_events.jsonl · 공식 기록에 포함된 발생 또는 최초 관측 시각",
}
OFFICIAL_FAILURES = frozenset({
    "COLLISION_STATIC", "COLLISION_VEHICLE", "COLLISION_PEDESTRIAN", "TRAFFIC_LIGHT_INFRACTION", "STOP_INFRACTION",
    "OUTSIDE_ROUTE_LANES_INFRACTION", "SCENARIO_TIMEOUT", "YIELD_TO_EMERGENCY_VEHICLE", "VEHICLE_BLOCKED",
    "ROUTE_DEVIATION", "ROUTE_TIMEOUT",
})


def bounds(start, end, offset, limit):
    page_size(offset, limit)
    require((start is None and end is None) or (integer(start) and integer(end) and end < 2**63 and start <= end
                                                and end - start < FRAME_SPAN), "invalid native timeseries frame range")


def empty_series(start, end, offset, limit, reason):
    bounds(start, end, offset, limit)
    return {"reason": reason, "start_frame": start, "end_frame": end, "offset": offset, "limit": limit, "total": 0,
            "metrics": {k: {"unit": v[0], "missing_reason": v[1]} for k, v in METRICS.items()},
            "sources": SOURCES, "marker_types": MARKER_TYPES, "marker_status": {key: reason for key in MARKER_TYPES},
            "marker_count": 0, "markers_truncated": False, "markers": [], "samples": []}


def vector(value):
    return isinstance(value, list) and len(value) == 3 and all(number(item) for item in value)


def number(value):
    return type(value) in (int, float) and isfinite(value)


def measurement(value, source, *, reason):
    return {"value": value, "source": source, "missing_reason": None} if number(value) else {"value": None, "source": None, "missing_reason": reason}


def same_clock(first, second, prefix=""):
    return all(integer(second.get(key)) and second[key] == first.get(prefix + key) for key in CLOCKS)


def group_rows(rows, field="world_frame"):
    result = defaultdict(list)
    for item in rows:
        result[item[field]].append(item)
    return result


def canonical_vectors(world_rows, observation, actor_id):
    for pack in world_rows:
        capture = pack.get("capture", {})
        context = capture.get("world_context") or {}
        if not (same_clock(pack, observation) and capture.get("observation_id") == observation.get("observation_id")
                and context.get("state") == "observed" and context.get("coordinate_frame") == "carla_world"):
            continue
        for actor in context.get("actors", []):
            velocity = actor.get("velocity_world_mps")
            if actor.get("actor_id") == actor_id and vector(velocity):
                yield tuple(velocity)


def risk_at(signals, observation, actor_id):
    relevant = [signal for signal in signals if signal.get("level") == "B" and signal.get("actor_id") == actor_id
                and (signal.get("source") or {}).get("kind") == "carla_active_scenario_snapshot"
                and same_clock(signal["source"], observation)]
    if not relevant:
        return {}, "same_frame_risk_signal_not_recorded"
    applicable = [row for row in relevant if row["source"].get("applicable") is True]
    reason = next((row["source"]["missing_reason"] for row in relevant if row["source"].get("missing_reason")), None)
    if not applicable:
        return {}, reason or "risk_context_inapplicable_or_unresolved"
    result = {}
    for metric, values in (("clearance", [row["source"].get("gap_m") for row in applicable]),
                           ("ttc", [row.get("ttc_s") for row in applicable])):
        positive = {value for value in values if number(value) and value > 0}
        if len(positive) == 1:
            result[metric] = positive.pop()
    return result, reason or "applicable_risk_value_not_recorded_or_conflicting"


def sample_for(observation, controls, signals, packs, actor_id):
    values = {key: measurement(None, None, reason=facts[1]) for key, facts in METRICS.items()}
    pose = observation.get("ego_pose") or {}
    velocity = pose.get("snapshot_velocity") or {}
    if (same_clock(velocity, observation) and velocity.get("coordinate_frame") == "carla_world" and velocity.get("unit") == "m/s"
            and velocity.get("source") == "CARLA WorldSnapshot.find(ego_actor_id).get_velocity()"):
        sample = velocity.get("xyz_mps")
        values["ego_speed"] = measurement(hypot(*sample) if vector(sample) else None, "ego_snapshot",
                                          reason=velocity.get("missing_reason") or "snapshot_velocity_not_recorded")
    current = [row for row in controls if row.get("record_kind") == "applied"
               and row.get("world_frame") == observation["world_frame"]
               and all(row.get("applied_" + k) == observation[k] for k in CLOCKS[1:])]
    applied = current[0] if len(current) == 1 else {}
    if applied:
        command, reference = applied.get("applied") or {}, applied.get("reference") or {}
        values["target_speed"] = measurement(reference.get("target_speed_mps"), "applied_target",
                                             reason=reference.get("target_speed_missing_reason") or "applied_target_speed_not_recorded")
        for key, original in (("steering", "steer"), ("throttle", "throttle"), ("brake", "brake")):
            values[key] = measurement(command.get(original), "applied_control", reason=METRICS[key][1])
    elif len(current) > 1:
        for key in ("target_speed", "steering", "throttle", "brake"):
            values[key]["missing_reason"] = "multiple_same_frame_applications"
    if actor_id is not None:
        velocities = set(canonical_vectors(packs, observation, actor_id))
        if len(velocities) == 1:
            values["actor_speed"] = measurement(hypot(*velocities.pop()), "actor_snapshot", reason=METRICS["actor_speed"][1])
        elif velocities:
            values["actor_speed"]["missing_reason"] = "same_frame_actor_velocity_conflicting"
        risk, reason = risk_at(signals, observation, actor_id)
        for key in ("ttc", "clearance"):
            values[key] = measurement(risk.get(key), "risk_signal", reason=reason)
    else:
        for key in ("actor_speed", "ttc", "clearance"):
            values[key]["missing_reason"] = "related_actor_not_identified"
    ego = pose.get("actor_origin_xyz_m")
    ego = ego[:2] if pose.get("frame") == "carla_world" and vector(ego) else None
    return {**{key: observation[key] for key in CLOCKS}, "observation_id": observation.get("observation_id"),
            "actor_id": actor_id, "applied_control_id": applied.get("control_id"), "applied_prediction_id": applied.get("prediction_id"),
            "ego_world_xy_m": ego, "values": values}


def marker(kind, source, row, basis, identity, *, prefix="", missing_reason=None):
    time = {key: row.get(prefix + key) for key in CLOCKS}
    if not all(integer(value) for value in time.values()):
        time = dict.fromkeys(CLOCKS)
        missing_reason = missing_reason or "marker_clock_not_recorded"
    return {"type": kind, "source": source, "basis": basis, "id": identity, **time, "missing_reason": missing_reason}


@lru_cache(maxsize=8)
def exposure_markers(path, digest):
    # The caller checks the file identity; digest keeps cache entries relative to a seal.
    found = {}
    for row in rows(path):
        for flag, kind in (("actual_active", "scenario_activation"), ("exposed", "exposure_start")):
            ident = row["scenario_id"]
            if row.get(flag) is True and (ident, kind) not in found:
                found[ident, kind] = marker(kind, "exposure", row, "first_recorded", ident)
    return tuple(found.values())


def event_markers(event_id, signals, official):
    markers = []
    if official and official["event_type"] in OFFICIAL_FAILURES:
        for prefix, basis in (("occurred_", "occurred"), ("first_seen_", "first_observed")):
            markers.append(marker("official_failure", "official_event", official, basis, event_id, prefix=prefix,
                                  missing_reason=official.get("occurred_time_missing_reason") if prefix == "occurred_" else None))
    kinds = {"candidate": "candidate", "detected": "failure_detection", "recovery_candidate": "recovery", "ended": "event_end"}
    for signal in signals:
        if signal.get("phase") not in kinds:
            continue
        source = signal.get("source") or {}
        clock = source if signal.get("route_time_us") == source.get("route_time_us") else {}
        basis = "official_trigger" if signal.get("level") == "A" else signal["phase"]
        item = marker(kinds[signal["phase"]], "trigger_signal", clock, basis, event_id)
        evidence_reason = source.get("missing_reason") or signal.get("reason")
        if evidence_reason:
            item["evidence_reason"] = evidence_reason
        markers.append(item)
        if signal["phase"] == "ended" and signal.get("reason") == "recovery_confirmed":
            markers.append(marker("recovery", "trigger_signal", clock, "recovery_confirmed", event_id))
    return markers


def read_series(db, start, end, offset, limit, event_id, exposure_path=None, exposure_sha=None, *, tiers=False, event_evidence=None):
    bounds(start, end, offset, limit)
    if start is None:
        start = db.execute("SELECT MIN(frame) FROM frames WHERE kind='observations'").fetchone()[0]
        if start is not None:
            end = min(start + DEFAULT_SPAN, 2**63 - 1)
    result = empty_series(start, end, offset, limit, "observations_not_recorded")
    if event_id is not None:
        require(isinstance(event_id, str) and 0 < len(event_id) <= 256, "invalid native series event")
    if start is None:
        return result if event_id is None else None

    total = db.execute("SELECT COUNT(*) FROM frames WHERE kind='observations' AND frame BETWEEN ? AND ?", (start, end)).fetchone()[0]
    observations = decoded(db.execute("SELECT row FROM frames WHERE kind='observations' AND frame BETWEEN ? AND ? ORDER BY frame LIMIT ? OFFSET ?",
                                     (start, end, limit, offset)))
    official, actor_id, signals, packs, inconsistent = None, None, [], {}, False
    if event_id is not None:
        if event_evidence is not None:
            official, signals = event_evidence
        else:
            last = db.execute("SELECT row FROM events WHERE event=? AND kind='official' ORDER BY rowid DESC LIMIT 1", (event_id,)).fetchone()
            official = json.loads(last[0]) if last else None
            if official and timeout_row(official):
                official = None
            signals, invalid = recorded_signals(db, event_id)
            inconsistent = bool(invalid)
            signals = [item for item in signals if not timeout_row(item)]
        if not (official or signals or inconsistent):
            return None
        actor_ids = {row.get("actor_id") for row in [*signals, official or {}] if integer(row.get("actor_id"))}
        if len(actor_ids) == 1:
            actor_id = actor_ids.pop()
    event_samples = group_rows(({**row, "world_frame": (row.get("source") or {}).get("world_frame")} for row in signals))
    controls = {}
    if observations:
        low, high = observations[0]["world_frame"], observations[-1]["world_frame"]
        controls = group_rows(decoded(db.execute("SELECT row FROM frames WHERE kind='controls' AND frame BETWEEN ? AND ?", (low, high))))
        if tiers and actor_id is not None and not inconsistent:
            packs = group_rows(decoded(db.execute("""SELECT packs.row FROM packs JOIN camera_clips USING(clip)
                                                       WHERE event=? AND frame BETWEEN ? AND ?""", (event_id, low, high))))

    candidates = list(exposure_markers(exposure_path, exposure_sha)) if exposure_path else []
    candidates.extend(event_markers(event_id, signals, official))
    markers = []
    matched_clocks = {}
    for index, row in enumerate(candidates):
        frame = row["world_frame"]
        if frame is not None and not start <= frame <= end:
            continue
        if frame is not None:
            if frame not in matched_clocks:
                match = db.execute("SELECT row FROM frames WHERE kind='observations' AND frame=? LIMIT 1", (frame,)).fetchone()
                matched_clocks[frame] = json.loads(match[0]) if match else {}
            if not same_clock(row, matched_clocks[frame]):
                row = {**row, **dict.fromkeys(CLOCKS), "missing_reason": "marker_clock_not_matched"}
                candidates[index] = row
        markers.append(row)
    markers.sort(key=lambda row: (row["simulation_time_us"] is None, row["simulation_time_us"] or 0, row["type"], row["basis"]))
    marker_status = {}
    for key in MARKER_TYPES:
        matched = [item for item in candidates if item["type"] == key]
        marker_status[key] = (None if any(row["simulation_time_us"] is not None for row in matched)
                              else matched[0]["missing_reason"] if matched else "marker_evidence_not_recorded")
    samples = [sample_for(row, controls.get(row["world_frame"], []), event_samples.get(row["world_frame"], []),
                          packs.get(row["world_frame"], []), actor_id) for row in observations]
    if inconsistent:
        for key in ("candidate", "failure_detection", "recovery", "event_end"):
            if marker_status[key] == "marker_evidence_not_recorded":
                marker_status[key] = INCONSISTENT
        if not signals:
            for sample in samples:
                for key in ("ttc", "clearance"):
                    sample["values"][key] = measurement(None, None, reason=INCONSISTENT)
    return bounded({**result, "reason": None if observations else "no_observations_in_requested_page", "total": total, "actor_id": actor_id,
                    "marker_status": marker_status, "markers": markers[:EVENT_LIMIT], "marker_count": len(markers),
                    "markers_truncated": len(markers) > EVENT_LIMIT,
                    "samples": samples})
