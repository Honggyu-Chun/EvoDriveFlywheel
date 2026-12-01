"""Validate the observed order of a native Level B trigger journal."""

from collections import defaultdict

from phase6_ingest import integer

CLOCKS = ("world_frame", "simulation_time_us", "route_time_us")
SIGNALS = "phase6-evidence/signals.jsonl"
JOURNAL_LIMIT_MIB = 16
ACTIVE_SNAPSHOT = "carla_active_scenario_snapshot"
ROUTE_END_SOURCE = "route_observation_ended"
ROUTE_END_REASON = "route_ended_before_resolution"
INCONSISTENT = "risk_lifecycle_inconsistent"


def risk_key(row):
    return row["event_id"], row.get("actor_id")


def valid_risk_lifecycle(rows):
    candidate = rows[0]
    onset = candidate.get("onset_route_time_us")
    if (candidate.get("phase") != "candidate" or not integer(candidate.get("actor_id"))
            or not integer(onset) or onset != candidate.get("route_time_us")):
        return False
    previous = None
    last_phase = None
    detected = recovered = False
    for row in rows:
        phase, reason = row.get("phase"), row.get("reason")
        source = row.get("source")
        if not isinstance(source, dict):
            return False
        stamp = tuple(source.get(key) for key in CLOCKS)
        recorded_onset = row.get("onset_route_time_us")
        if (not all(map(integer, stamp)) or not integer(row.get("route_time_us")) or row["route_time_us"] != stamp[2]
                or not integer(recorded_onset) or recorded_onset != onset):
            return False
        if last_phase == "ended":
            return False
        expected_source = ROUTE_END_SOURCE if phase == "ended" and reason == ROUTE_END_REASON else ACTIVE_SNAPSHOT
        if source.get("kind") != expected_source or (phase != "ended" and (reason is not None or source.get("applicable") is not True)):
            return False
        if previous is not None and not all(now > before for now, before in zip(stamp, previous)):
            # Native budget rejection and the final flush can close a history on its last Tick.
            if not (phase == "ended" and stamp == previous
                    and (reason == ROUTE_END_REASON or (last_phase == "candidate" and reason == "actor_state_budget"))):
                return False
        if phase == "candidate":
            if previous is not None:
                return False
        elif phase == "detected":
            if detected:
                return False
            detected = True
        elif phase == "recovery_candidate":
            if not detected:
                return False
            recovered = True
        elif phase == "ended":
            if reason == "actor_state_budget":
                if last_phase != "candidate" or stamp != previous:
                    return False
            elif reason == "persistence_not_met":
                if detected:
                    return False
            elif reason == "recovery_confirmed":
                if not recovered:
                    return False
            elif reason not in (ROUTE_END_REASON, "evidence_gap_or_inapplicable"):
                return False
        else:
            return False
        previous, last_phase = stamp, phase
    return True


def invalid_risk_lifecycles(signals):
    groups = defaultdict(list)
    for row in signals:
        if row.get("level") == "B":
            groups[risk_key(row)].append(row)
    return {key for key, history in groups.items() if not valid_risk_lifecycle(history)}


def trusted_signal(row, invalid):
    return row.get("level") != "B" or risk_key(row) not in invalid
