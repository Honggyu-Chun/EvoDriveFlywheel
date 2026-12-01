"""Read a stop-review frame from an existing sealed SIM Attempt on CPU."""

import argparse
import json
import math
from pathlib import Path

from phase6_export import inspect, project_source
from phase6_export_tiers import CLIPS
from phase6_export_validation import IDENTITY, clock, integer, require, rows


OBSERVATIONS = "phase6/observations.jsonl"
CONTROLS = "phase6/controls.jsonl"
LANE_SOURCE = "CARLA Map.get_waypoint(project_to_road=False)"


def unknown(reason):
    return {"state": "UNKNOWN", "value": None, "reason": reason}


def lane_fact(observation):
    lane = observation.get("lane")
    if (
        not isinstance(lane, dict)
        or lane.get("source") != LANE_SOURCE
        or not all(integer(lane.get(key)) for key in ("road_id", "section_id"))
        or type(lane.get("lane_id")) is not int
        or lane["lane_id"] == 0
        or lane.get("lane_type") != "Driving"
    ):
        return unknown("exact_driving_waypoint_unavailable")
    return {"state": "OBSERVED", "value": lane, "reason": None}


def velocity_fact(observation):
    pose = observation.get("ego_pose")
    if pose is None:
        return unknown("ego_pose_unavailable")
    sample = pose.get("snapshot_velocity")
    if sample is None:
        return unknown("snapshot_velocity_not_recorded")
    velocity = sample["xyz_mps"]
    if velocity is None:
        return {**unknown(sample["missing_reason"]), "sample": sample}
    return {
        "state": "OBSERVED",
        "value": math.hypot(*velocity),
        "unit": "m/s",
        "sample": sample,
        "reason": None,
    }


def same_frame_context(clips, observation, velocity, lane):
    source_ids = []
    context = None
    ego = velocity.get("sample", {}).get("ego_actor_id")
    for clip in clips:
        for frame in clip["frames"]:
            if frame["world_frame"] != observation["world_frame"]:
                continue
            item = frame["capture"]
            if (
                clock(frame) != clock(observation)
                or item["observation_id"] != observation["observation_id"]
            ):
                return unknown("detailed_frame_or_observation_mismatch")
            value = item["world_context"]
            if value["state"] != "observed":
                continue
            if (ego is not None and value.get("ego_actor_id") != ego) or (
                lane["state"] == "OBSERVED" and value.get("lane") != lane["value"]
            ):
                return unknown("detailed_ego_or_waypoint_mismatch")
            if context is not None and value != context:
                return unknown("conflicting_same_frame_actor_context")
            context = value
            source_ids.append(clip["clip_id"])
    if context is None:
        return unknown("bounded_actor_snapshot_not_retained_for_frame")
    return {
        "state": "OBSERVED",
        "value": context,
        "clip_ids": source_ids,
        "reason": None,
    }


def review_frame(project, bundle, expected_sha, world_frame, *, allow_fixture=False):
    require(integer(world_frame), "world frame must be a nonnegative integer")
    bundle = project_source(project, bundle)
    manifest, _ = inspect(bundle, expected_sha, allow_fixture=allow_fixture)

    def records(path):
        return rows(bundle / path) if path in manifest["files"] else iter(())

    report = {
        "schema": "phase6-stop-provenance/v1",
        "data_role": "research_only",
        "source_kind": manifest["source_kind"],
        "attempt_manifest_sha256": expected_sha,
        **{key: manifest[key] for key in IDENTITY},
        "world_frame": world_frame,
        "simulation_time_us": None,
        "route_time_us": None,
        "observation_id": None,
        "progress_expected": unknown(
            "frame_matched_route_progress_requirement_missing"
        ),
        "governing_signal": unknown("route_lane_authority_and_native_state_missing"),
        "crossing_yield": unknown(
            "crossing_geometry_and_occupancy_or_priority_missing"
        ),
        "path_clear": unknown("route_corridor_coverage_and_conflict_check_missing"),
    }
    observation = next(
        (row for row in records(OBSERVATIONS) if row["world_frame"] == world_frame),
        None,
    )
    if observation is None:
        return {
            **report,
            "observation_state": "unrecorded",
            "observation_missing_reason": "world_frame_not_recorded_for_attempt",
            **{
                field: unknown("world_frame_not_recorded_for_attempt")
                for field in (
                    "ego_snapshot_speed",
                    "ego_standstill",
                    "lane",
                    "applied_controls",
                    "nearby_actors",
                )
            },
        }
    velocity = velocity_fact(observation)
    lane = lane_fact(observation)
    applied = [
        {
            "control_id": row["control_id"],
            "prediction_id": row["prediction_id"],
            "prediction_age_us": row["prediction_age_us"],
            "prediction_missing_reason": row["prediction_age_missing_reason"],
            "reference": row["reference"],
            "reference_missing_reason": row["reference_missing_reason"],
            "applied_monotonic_time_ns": row["applied_monotonic_time_ns"],
            "command": row["applied"],
            "source": row["applied_provenance"],
        }
        for row in records(CONTROLS)
        if row["record_kind"] == "applied" and row["world_frame"] == world_frame
    ]
    return {
        **report,
        **{
            key: observation[key]
            for key in (
                "observation_id",
                "observation_state",
                "observation_missing_reason",
                "simulation_time_us",
                "route_time_us",
            )
        },
        "ego_snapshot_speed": velocity,
        "ego_standstill": unknown(
            "offline_standstill_rule_and_history_required"
            if velocity["state"] == "OBSERVED"
            else velocity["reason"]
        ),
        "lane": lane,
        "applied_controls": (
            {"state": "OBSERVED", "value": applied, "reason": None}
            if applied
            else unknown("no_proven_control_application_for_frame")
        ),
        "nearby_actors": same_frame_context(
            records(CLIPS), observation, velocity, lane
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--world-frame", type=int, required=True)
    parser.add_argument("--allow-fixture", action="store_true")
    args = parser.parse_args()
    try:
        report = review_frame(
            args.project,
            args.bundle,
            args.manifest_sha256,
            args.world_frame,
            allow_fixture=args.allow_fixture,
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
