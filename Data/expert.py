"""Independently evaluate the official route record and measured driving dynamics."""

import numpy as np


HARD = {
    "collisions_layout",
    "collisions_pedestrian",
    "collisions_vehicle",
    "red_light",
    "stop_infraction",
    "outside_route_lanes",
    "route_dev",
    "vehicle_blocked",
    "route_timeout",
    "scenario_timeouts",
}


def inspect(record, ticks):
    if not record or not ticks or not HARD.issubset(record.get("infractions", {})):
        return "NOT TESTED", {"reason": "Missing official result or required criteria"}
    infractions = record["infractions"]
    failures = {
        key: value for key, value in infractions.items() if key in HARD and value
    }
    warnings = {
        key: value for key, value in infractions.items() if key not in HARD and value
    }
    speed = np.linalg.norm([tick["ego"]["velocity"][:2] for tick in ticks], axis=1)
    acceleration = np.diff(speed) / 0.05
    jerk = np.diff(acceleration) / 0.05
    return (
        "FAIL"
        if failures
        or record["scores"]["score_route"] != 100
        or record["status"] not in ("Perfect", "Completed")
        else "REVIEW"
        if warnings
        else "PASS"
    ), {
        "official_status": record["status"],
        "scores": record["scores"],
        "hard_failures": failures,
        "warnings": warnings,
        "simulation_seconds": record["meta"]["duration_game"],
        "wall_seconds": record["meta"]["duration_system"],
        "speed_max_mps": float(speed.max()),
        "accel_min_mps2": float(acceleration.min()) if len(acceleration) else None,
        "accel_max_mps2": float(acceleration.max()) if len(acceleration) else None,
        "jerk_abs_max_mps3": float(np.abs(jerk).max()) if len(jerk) else None,
    }
