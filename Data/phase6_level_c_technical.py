"""Read the pinned Level C technical handoff without admitting a capture or an exposure."""

import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile

from phase6_ingest import INCOMING, directory, integer, json_object, read_file, require, row_id, vector
from phase6_live import CARLA, SCOPE
from phase6_live_records import matching_scope
from phase6_producer_attestation import LOCK_SCHEMA
from phase6_sim_export_check import BUNDLE, CLOCK, SCHEMA

SOURCE = INCOMING / "w4-level-c-native-technical"
ARCHIVE = "level-c-native-technical-evidence.tar.gz"
ARCHIVE_SHA = "6c68a064dae8f53ceea5866e63b40aa1cf52a74b38af1aebf84b5facde579cc7"
ARCHIVE_BYTES = 438_527
MANAGER = "manager-independent-check.json"
MANAGER_SHA = "04396f3061fb756d9f354eefbc4a7b753f62e337900a9c5ce0fc460d7f5b2da4"
RUNTIME = "ed8b431b597af00f299719ad80f59c26280aa4de"
SIDECAR = "phase6-level-c-observation/candidate-v1"
SOURCES = {
    "phase6_level_c_observer.py": "4e38a62b1e9e3606ad98b692e573eccbbbd64c853307822d0adc22115404643b",
    "phase6_level_c_runtime.py": "dacaaad37c557e9de2ab5fd5e1c3d43f5f1f48c30bad4ab102cca808d583bfdf",
}
ROUTES = {3255: ("ParkingCrossingPedestrian", "Town13"), 26405: ("StaticCutIn", "Town15")}
SUFFIXES = {"capture-timing.json", "checkpoint_endpoint.json", "level-c-observations.jsonl",
            "native-check.json", "observations.jsonl", "official_events.jsonl", "status.json"}
FILES = {f"{route}-{suffix}" for route in ROUTES for suffix in SUFFIXES} | {
    "cpu-final.log", "pinned-inputs.json", "pre-existing-seals.json", "scope.json",
}
EVENT_FIELDS = ("event_id", "original_event_key", "revision", "event_type", "criterion",
                "criterion_subject_id", "actor_id", "native_event_id")
NULL_OUTCOMES = dict.fromkeys(("actual_exposure", "valid_exposure", "scenario_success", "scenario_failure",
                              "independent_normal_reference", "video_pts", "applied_policy"))


def digest(raw):
    return sha256(raw).hexdigest()


def read_handoff(source):
    source = Path(source).absolute()
    require(source.is_relative_to(INCOMING), "technical Level C source outside approved incoming")
    with directory(source) as fd:
        archive = read_file(fd, ARCHIVE, ARCHIVE_BYTES)
        independent = read_file(fd, MANAGER)
    require(digest(archive) == ARCHIVE_SHA and digest(independent) == MANAGER_SHA, "Level C handoff SHA mismatch")
    manager = json_object(independent)
    specs = manager["proof_files"]
    require(specs.keys() == FILES and manager["runtime_commit"] == RUNTIME, "unexpected Level C handoff inventory or runtime")
    payload = {}
    with tarfile.open(fileobj=BytesIO(archive), mode="r|gz") as tar:
        for member in tar:
            name = member.name
            require(member.isfile() and name in FILES | {MANAGER} and name not in payload,
                    "unexpected, duplicate or non-regular Level C member")
            size = len(independent) if name == MANAGER else specs[name]["bytes"]
            require(member.size == size and 0 < size <= 8 * 1024**2, "Level C member size mismatch")
            with tar.extractfile(member) as stream:
                content = stream.read(size + 1)
            expected = MANAGER_SHA if name == MANAGER else specs[name]["sha256"]
            require(len(content) == size and digest(content) == expected, "Level C member SHA or size mismatch")
            payload[name] = content
    require(payload.keys() == FILES | {MANAGER} and payload[MANAGER] == independent, "incomplete Level C handoff")
    scope = json_object(payload["scope.json"])
    require(scope["data_role"] == "evaluation_only" and scope["role"] == "technical_validation_only"
            and scope["first_dev10_evaluation"] is False and scope["routes"] == list(ROUTES)
            and scope["profile"] == {"mode": "light", "level_c_observer": True}, "Level C scope is not technical-only")
    return manager, payload


def clocks(row, prefix=""):
    return {key: row[prefix + key] for key in CLOCK}


def rows(payload):
    return [json_object(line) for line in payload.splitlines()]


def indexes(data, key):
    result = {}
    for row in data:
        identity = key(row)
        require(identity not in result, "duplicate technical Level C row identity")
        result[identity] = row
    return result


def technical(row, identity):
    require(matching_scope(row, identity) and row["schema"] == SIDECAR and row["source_kind"] == CARLA
            and row["data_role"] == "evaluation_only" and row["final_statistics_eligible"] is False,
            "technical Level C scope or eligibility mismatch")


def frame_review(world, observation, previous):
    anchor = clocks(world)
    require(anchor == clocks(observation) and all(map(integer, anchor.values()))
            and observation["observation_state"] == "observed"
            and observation["observation_id"] == f"obs:{anchor['world_frame']}"
            and integer(world["monotonic_time_ns"]) and world["monotonic_time_ns"] > observation["monotonic_time_ns"]
            and (world["snapshot_phase"], world["behavior_phase"]) ==
            ("world_tick_snapshot_before_current_tree_update", "post_tick_observation"),
            "Level C observation clock, actual frame or sampling phase mismatch")
    pose = observation["ego_pose"]
    velocity = pose["snapshot_velocity"]
    ego = world["ego_snapshot"]
    require(ego["pose"] == {"frame": "carla_world", "origin_xyz_m": pose["actor_origin_xyz_m"],
                           "velocity_xyz_mps": velocity["xyz_mps"], "velocity_missing_reason": velocity["missing_reason"]}
            and clocks(velocity) == anchor and velocity["coordinate_frame"] == "carla_world" and velocity["unit"] == "m/s"
            and ego["lane"] == {key: value for key, value in observation["lane"].items() if key != "source"}
            and integer(world["ego_actor_id"]) and world["ego_actor_id"] == velocity["ego_actor_id"],
            "Level C Ego pose, velocity, lane or actor identity mismatch")
    scenario, = world["scenarios"]
    actor = scenario["actor_snapshot"]
    require(scenario["ego_actor_id"] == world["ego_actor_id"] and integer(scenario["actor_id"])
            and scenario["actor_id"] != world["ego_actor_id"]
            and scenario["actor_id"] in [item["actor_id"] for item in scenario["actor_roster"] if item["role"] == "primary"]
            and scenario["native_occurrence"] is None and scenario["occurrence_reason"],
            "Ego, primary Actor or native occurrence scope mismatch")
    actor_pose = actor["pose"]
    if actor_pose is not None:
        require(actor_pose["frame"] == "carla_world" and vector(actor_pose["origin_xyz_m"], 3)
                and vector(actor_pose["velocity_xyz_mps"], 3)
                and (actor["lane"] is not None or actor["reason"])
                and scenario["ego_to_actor_xyz_m"] == [target - origin for target, origin in
                    zip(actor_pose["origin_xyz_m"], ego["pose"]["origin_xyz_m"])], "invalid same-snapshot Actor evidence")
    else:
        require(actor["lane"] is None and actor["reason"] and scenario["ego_to_actor_xyz_m"] is None,
                "absent Actor acquired a lane or distance")
    movement = scenario["movement_between_snapshots"]
    if movement is not None:
        require(previous is not None, "Actor movement has no previous world sample")
        prior, = previous["scenarios"]
        old = prior["actor_snapshot"]["pose"]
        status = prior["nodes"]["primary_behavior"]["status"]
        require((prior["instance_id"], prior["actor_id"]) == (scenario["instance_id"], scenario["actor_id"])
                and movement["from_world_frame"] == previous["world_frame"] == anchor["world_frame"] - 1
                and old is not None and actor_pose is not None
                and movement["delta_xyz_m"] == [now - then for now, then in zip(actor_pose["origin_xyz_m"], old["origin_xyz_m"])]
                and movement["prior_post_tick_primary_status"] == status
                and movement["interpretation"] == ("after_observed_primary_running" if status == "RUNNING"
                                                    else "no_prior_confirmed_primary_behavior"), "unverified Actor movement")
    else:
        require(scenario["movement_reason"], "missing Actor movement reason")
    branch = scenario["observed_cutin_branch"]
    if branch is not None:
        nodes = scenario["nodes"]
        require(scenario["family"] == "StaticCutIn" and branch == "observed_movement_sequence_success"
                and nodes["movement_sequence"]["status"] == "SUCCESS" and nodes["idle_30s"]["status"] != "SUCCESS",
                "cut-in branch not supported by native node observations")
    return {"clock": anchor, "observation_id": observation["observation_id"], "ego_actor_id": world["ego_actor_id"],
            "observation_monotonic_time_ns": observation["monotonic_time_ns"],
            "post_tick_monotonic_time_ns": world["monotonic_time_ns"], "ego": ego, "scenario": scenario}


def event_key(row):
    require(integer(row["revision"]) and row["revision"] > 0, "invalid technical event revision")
    return row_id(row["event_id"]), row["revision"]


def canonical_event_source(row):
    canonical = json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"
    return {"file": "phase6/official_events.jsonl", "canonical_row_sha256": digest(canonical)}


def event_review(link, raw, frames, last):
    require(all(link[key] == raw[key] for key in EVENT_FIELDS), "technical event identity or actor mismatch")
    require(link["original"] == canonical_event_source(raw),
            "canonical official event SHA mismatch")
    emitted, seen, occurred = (clocks(raw, prefix) for prefix in ("", "first_seen_", "occurred_"))
    require((link["emitted_at"], link["first_seen"], link["occurred"]) == (emitted, seen, occurred)
            and link["emitted_monotonic_time_ns"] == raw["monotonic_time_ns"]
            and all(map(integer, [*emitted.values(), *seen.values()]))
            and all(seen[key] <= emitted[key] for key in CLOCK), "technical event clock mismatch")
    if occurred["world_frame"] is None:
        require(all(value is None for value in occurred.values()) and raw["occurred_time_missing_reason"]
                and link["occurrence_reason"] and link["link_reason"] == "native_occurrence_clock_unavailable",
                "unrecorded occurrence has no missing reason or contains a fabricated clock")
    else:
        require(occurred == frames.get(occurred["world_frame"], {}).get("clock")
                and all(occurred[key] <= seen[key] for key in CLOCK)
                and link["link_reason"] == "primary_actor_and_ego_pair_unconfirmed_at_occurrence",
                "occurrence not bound to this technical observation")
    for time in (seen, emitted):
        frame = frames.get(time["world_frame"])
        if frame is None:
            require(raw["event_type"] == "MIN_SPEED_INFRACTION" and occurred == last and seen == emitted == time
                    and time["world_frame"] == last["world_frame"] + 1
                    and time["simulation_time_us"] == last["simulation_time_us"] + 50_000
                    and time["route_time_us"] == last["route_time_us"], "unrecorded technical event frame")
        else:
            require(time == frame["clock"], "official event clock differs from matched frame")
    require(link["scenario_id"] is None and link["instance_id"] is None and link["actor_id"] is None
            and raw["actor_missing_reason"] and raw["native_event_id"] is None and raw["native_event_id_missing_reason"]
            and link["ego_actor_id"] == raw["criterion_subject_id"] == frames[last["world_frame"]]["ego_actor_id"],
            "technical event has unverified scenario or actor attribution")
    return {"official_source_row": raw, "sidecar_link": link, "occurrence": frames.get(occurred["world_frame"], {}).get("clock"),
            "first_seen_observation": frames.get(seen["world_frame"], {}).get("clock")}


def review_attempt(route, reference, payload):
    def content(name):
        return payload[f"{route}-{name}"]

    identity, seal = reference["identity"], reference["sealed_manifest_sha256"]
    report, status, timing = (json_object(content(name)) for name in ("native-check.json", "status.json", "capture-timing.json"))
    require(set(identity) == set(SCOPE) and identity["route_id"] == route and report["identity"] == identity
            and report["official_seal_sha256"] == seal and report["runtime_commit"] == RUNTIME
            and report["registered_sources"] == {"role": "technical_validation_only", "schema": SIDECAR, "sources": SOURCES}
            and report["first_dev10_evaluation"] is False and report["exposure"] is None and report["scenario_success"] is None
            and reference["exposure"] is None and reference["scenario_success"] is None, "technical native check provenance differs")
    for control in (status, timing):
        technical(control, identity)
    sidecar = content("level-c-observations.jsonl")
    records = rows(sidecar)
    require(status["journal"] == {"file": "level-c-observations.jsonl", "bytes": len(sidecar), "sha256": digest(sidecar)}
            and status["accepted_rows"] == len(records) and status["dropped_rows"] == 0
            and status["state"] == "complete" and status["upstream_completed"] is True and status["issues"] == {},
            "incomplete or modified technical sidecar")
    for row in records:
        technical(row, identity)
        require(row["kind"] in ("world_sample", "official_event_link"), "unexpected technical Level C row kind")
    observations, official = (rows(content(name)) for name in ("observations.jsonl", "official_events.jsonl"))
    for row in (*observations, *official):
        require(row["schema"] == SCHEMA and matching_scope(row, identity), "original row belongs to another Attempt")
    obs = indexes(observations, lambda row: row["world_frame"])
    worlds = indexes((row for row in records if row["kind"] == "world_sample"), lambda row: row["world_frame"])
    require(obs.keys() == worlds.keys() and len(obs) == reference["frames"] == timing["calls"] == timing["timed_calls"]
            and timing == report["capture_timing"] and timing["p95_ns"] == reference["sidecar_p95_ns"],
            "sidecar and original observation inventory differs")
    frames = {frame: frame_review(worlds[frame], obs[frame], worlds.get(frame - 1)) for frame in sorted(worlds)}
    family, town = ROUTES[route]
    require(all(item["scenario"]["family"] == family for item in frames.values()), "unexpected observed scenario family")
    movements = [item["scenario"]["movement_between_snapshots"] for item in frames.values()]
    nonzero_after_running = sum(any(row["delta_xyz_m"]) for row in movements
                                if row and row["interpretation"] == "after_observed_primary_running")
    require(nonzero_after_running == reference["observed_nonnominal_motion_count"]
            == report["alignment"]["nonzero_motion_after_prior_observed_behavior"],
            "nonzero Actor movement count differs from the delivery check")
    last = frames[max(frames)]["clock"]
    original = indexes(official, event_key)
    links = indexes((row for row in records if row["kind"] == "official_event_link"), event_key)
    require(original.keys() == links.keys() and len(links) == reference["official_events"],
            "canonical official event revision inventory differs")
    events = {key: event_review(links[key], row, frames, last) for key, row in original.items()}
    event_types = Counter(event["sidecar_link"]["link_reason"] for event in events.values())
    require(report["event_links"] == {"source_rows": len(official), "exact_canonical_v01_rows": len(events),
                                     "scope_by_reason": event_types}, "technical event counts disagree with native check")
    terminal = [event["sidecar_link"]["first_seen"] for event in events.values() if event["first_seen_observation"] is None]
    require(len(terminal) == 1, "unexpected number of terminal event observations missing")
    endpoint = json_object(content("checkpoint_endpoint.json"))
    result, = endpoint["_checkpoint"]["records"]
    scores = {"completion": result["scores"]["score_route"], "driving_score": result["scores"]["score_composed"]}
    messages = {row["event_id"]: row["payload"]["message"] for row in sorted(official, key=lambda row: row["revision"])
                if row["event_type"] == "MIN_SPEED_INFRACTION"}
    require(result["route_id"] == f"RouteScenario_{route}_rep0" and result["town_name"] == town
            and result["status"] == "Completed" and endpoint["entry_status"] == "Finished"
            and scores == report["official_scores"] == reference["official"]
            and Counter(messages.values()) == Counter(result["infractions"]["min_speed_infractions"]),
            "official checkpoint result or MinSpeed messages disagree")
    return frames, events, {
        "schema_version": "phase6-data-level-c-technical-review/v1",
        "scope": identity, "upstream_seal_sha256": seal, "upstream_seal_reverified": False,
        "scope_role": "technical_validation_only", "data_role": "evaluation_only", "first_dev10_evaluation": False,
        "final_statistics_eligible": False, "expert_eligible": False, "runtime_commit": RUNTIME, "observer_source_shas": SOURCES,
        "route_scores_only": scores, "matching_world_frames": len(frames), "canonical_official_event_rows": len(events),
        "event_link_missing_reasons": event_types, "min_speed_messages_matched": len(messages),
        "actor_snapshot_missing": sum(item["scenario"]["actor_snapshot"]["pose"] is None for item in frames.values()),
        "nonzero_actor_motion_after_observed_running_frames": nonzero_after_running,
        "post_tick_cutin_branch_observations": Counter(item["scenario"]["observed_cutin_branch"] for item in frames.values()
                                                      if item["scenario"]["observed_cutin_branch"] is not None),
        "first_branch_world_frame": next((frame for frame, item in frames.items() if item["scenario"]["observed_cutin_branch"]), None),
        "official_first_seen_without_observation": terminal,
        "first_frame": min(frames), "last_frame": max(frames), "sidecar_p95_ns": timing["p95_ns"],
        "missing_reason": "technical source has no eligible exposure/outcome/reference, video or applied Control/Prediction journal",
        **NULL_OUTCOMES,
    }


def read_scope(summary, run, attempt, seal):
    scope = summary["scope"]
    require((run, attempt, seal) == (scope["evaluation_run_id"], scope["attempt_id"], summary["upstream_seal_sha256"]),
            "requested Run, Attempt or upstream seal differs from the technical handoff")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", type=int, choices=tuple(ROUTES))
    parser.add_argument("--source", type=Path, default=SOURCE)
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument("--world-frame", type=int)
    selector.add_argument("--event", nargs=2, metavar=("ID", "REVISION"))
    for name in ("run", "attempt", "seal"):
        parser.add_argument("--" + name)
    args = parser.parse_args()
    try:
        manager, payload = read_handoff(args.source)
        frames, events, summary = review_attempt(args.route, manager["counts"][str(args.route)], payload)
        if args.world_frame is not None or args.event:
            read_scope(summary, args.run, args.attempt, args.seal)
            if args.world_frame is not None:
                require(args.world_frame in frames, "this technical World Frame has no observation")
                evidence = frames[args.world_frame]
            else:
                key = row_id(args.event[0]), int(args.event[1])
                require(key in events, "official revision is unavailable for this technical Attempt")
                evidence = events[key]
            summary = {**summary, "evidence": evidence}
        summary["formal_intake"] = {
            "status": "NOT_ADMITTED", "capture_contract": BUNDLE, "producer_lock_base": LOCK_SCHEMA,
            "required": "complete sealed Attempt, independently pinned runtime and export verifier, "
                        "and an approved lock binding sidecar roles, schema and exact Run-source hashes",
        }
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError) as error:
        parser.exit(1, f"Level C technical review rejected: {error}\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
