"""Optional same-seal CARLA snapshots for native diagnostic context."""

import math

from phase6_diagnostic_geometry import number
from phase6_diagnostic_inputs import source_clock
from phase6_export_tiers import CLIPS
from phase6_export_validation import integer
from phase6_stop_provenance import lane_fact, same_frame_context, velocity_fact


SNAPSHOT_SOURCE = "same CARLA WorldSnapshot and selected native Actor metadata"


def missing(reason):
    return {"state": "UNKNOWN", "reason": reason, "sample": None, "source": None}


def vector3(value):
    return (
        isinstance(value, list)
        and len(value) == 3
        and all(number(item) for item in value)
    )


def actor_snapshot(clips, observation, subject, actor):
    """Check the detailed clip row independently of any synthetic case assertions."""
    if not integer(subject) or not integer(actor) or actor == subject:
        return missing("native_event_ego_or_distinct_related_actor_unknown")
    if not isinstance(observation.get("observation_id"), str):
        return missing("native_application_observation_id_missing")
    result = same_frame_context(
        clips, observation, velocity_fact(observation), lane_fact(observation)
    )
    if result["state"] != "OBSERVED":
        return missing(result["reason"])
    data = result["value"]
    if (
        data.get("source") != SNAPSHOT_SOURCE
        or data.get("coordinate_frame") != "carla_world"
        or not integer(data.get("ego_actor_id"))
        or data["ego_actor_id"] != subject
    ):
        return missing("native_actor_snapshot_source_ego_or_coordinates_unverified")
    matches = [row for row in data["actors"] if row["actor_id"] == actor]
    if len(matches) != 1:
        return missing("related_actor_not_unique_in_bounded_native_snapshot")
    sample = matches[0]
    origin = sample.get("origin_world_m")
    if not vector3(origin):
        return missing("related_actor_world_position_unavailable")
    velocity = sample.get("velocity_world_mps")
    speed = math.hypot(*velocity) if vector3(velocity) else None
    if speed is None or not math.isfinite(speed):
        velocity = None
    distance = sample.get("distance_m")
    if not number(distance) or distance < 0:
        distance = None
    kind = sample.get("type_id")
    return {
        "state": "OBSERVED",
        "reason": None,
        "sample": {
            "coordinate_frame": "carla_world",
            "origin_world_m": origin,
            "velocity_world_mps": velocity,
            "velocity_missing_reason": "native_velocity_unavailable"
            if velocity is None
            else None,
            "distance_m": distance,
            "distance_missing_reason": "native_distance_unavailable"
            if distance is None
            else None,
            "type_id": kind,
            "type_missing_reason": (
                sample.get("type_missing_reason") or "native_actor_type_unavailable"
            )
            if kind is None
            else None,
            "coverage": {
                key: data.get(key)
                for key in ("radius_m", "scan_truncated", "selection_truncated")
            },
        },
        "source": {
            **source_clock(observation),
            "actor_id": actor,
            "ego_actor_id": subject,
            "observation_id": observation["observation_id"],
            "clip_ids": result["clip_ids"],
        },
    }


def sealed_actor_context(ctx):
    if not ctx.event["official_corroborated"]:
        return missing("official_native_event_corroboration_missing")
    if ctx.observed is None:
        return missing(ctx.selected["reason"])
    if CLIPS not in ctx.attempt.manifest["files"]:
        return missing("sealed_six_camera_actor_context_not_available")
    result = actor_snapshot(
        ctx.attempt.journal(CLIPS), ctx.observed, ctx.subject, ctx.other
    )
    if result["source"] is not None:
        source = result["source"]
        result["source"] = ctx.attempt.reference(
            CLIPS,
            time=source_clock(source),
            actor_id=source["actor_id"],
            ego_actor_id=source["ego_actor_id"],
            observation_id=source["observation_id"],
            clip_ids=source["clip_ids"],
        )
    return result


def actor_measurements(context):
    sample = context["sample"]
    if sample is None:
        return []
    velocity, distance = sample["velocity_world_mps"], sample["distance_m"]
    return [
        {
            "quantity": quantity,
            "value": value,
            "unit": unit,
            "source": context["source"],
        }
        for quantity, value, unit in (
            (
                "related_actor_snapshot_speed",
                math.hypot(*velocity) if velocity is not None else None,
                "m/s",
            ),
            ("related_actor_snapshot_distance", distance, "m"),
        )
        if value is not None
    ]
