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


def motion(ticks, measured, metadata, clearance, scenario, limits):
    """Keep raw samples and group sustained-window alarms around the worst tick."""
    clock = np.asarray(sorted(measured))
    seconds = np.asarray([ticks[t]["world_seconds"] for t in clock], dtype=float)
    duration = limits["window_seconds"]
    velocity = np.asarray([ticks[t]["ego"]["velocity"][:2] for t in clock])
    speed = np.linalg.norm(velocity, axis=1)
    yaw = np.deg2rad([ticks[t]["ego"]["yaw"] for t in clock])
    dt = np.diff(seconds)
    raw_accel = np.insert(np.diff(speed) / dt, 0, np.nan)
    raw_jerk = np.insert(np.diff(raw_accel[1:]) / dt[1:], 0, [np.nan, np.nan])
    candidates = {}
    physical = {}

    def flag(key, index, value, raw, actor=None, **context):
        timestamp = int(clock[index])
        meta = metadata.get(timestamp, {})
        candidates.setdefault(key, []).append(
            {
                "metric": key,
                "time_us": timestamp,
                "frame": ticks[timestamp]["frame"],
                "value": float(value),
                "raw_value": float(raw) if np.isfinite(raw) else None,
                "threshold": limits[key],
                "actor_id": actor,
                "speed_mps": float(speed[index]),
                "brake": meta.get("brake"),
                "throttle": meta.get("throttle"),
                **context,
            }
        )

    midpoint_offset = round(duration * 500_000)
    lower = np.searchsorted(clock, clock - midpoint_offset)
    upper = np.searchsorted(clock, clock + midpoint_offset)
    valid = (clock - clock[0] >= midpoint_offset) & (upper < len(clock))
    filtered = np.full(len(clock), np.nan)
    filtered[valid] = (speed[upper[valid]] - speed[lower[valid]]) / (
        seconds[upper[valid]] - seconds[lower[valid]]
    )
    extrema = {}
    for kind, values in (
        ("speed_derivative_mps2", raw_accel),
        ("speed_jerk_mps3", raw_jerk),
    ):
        if np.isfinite(values).any():
            for direction, index in (
                ("min", np.nanargmin(values)),
                ("max", np.nanargmax(values)),
            ):
                meta = metadata.get(int(clock[index]), {})
                extrema[f"{kind}_{direction}"] = {
                    "time_us": int(clock[index]),
                    "frame": ticks[clock[index]]["frame"],
                    "value": float(values[index]),
                    "carla_acceleration_iso_mps2": measured[clock[index]].tolist(),
                    "filtered_acceleration_mps2": float(filtered[index])
                    if np.isfinite(filtered[index])
                    else None,
                    "brake": meta.get("brake"),
                    "throttle": meta.get("throttle"),
                    "affected_actor": meta.get("speed_reduced_by_obj_id"),
                }
    stopped = None
    for i, t in enumerate(clock):
        t = int(t)
        meta = metadata.get(t, {})
        actor = meta.get("speed_reduced_by_obj_id")
        if actor in (-1, None):
            actor = None
        found = {"direct_acceleration_iso_mps2": measured[t].tolist()}
        physical[t] = found
        if seconds[i] - seconds[0] < limits["warmup_seconds"]:
            continue
        before, after = lower[i], upper[i]
        if valid[i]:
            a = filtered[i]
            j = (filtered[after] - filtered[before]) / (
                seconds[after] - seconds[before]
            )
            lat = (
                (velocity[after] - velocity[before])
                / (seconds[after] - seconds[before])
            ) @ np.array([-np.sin(yaw[i]), np.cos(yaw[i])])
            found.update(
                accel_mps2=float(a),
                jerk_mps3=float(j) if np.isfinite(j) else None,
                lateral_accel_mps2=float(lat),
            )
            for key, value, raw, direction in (
                ("acceleration_mps2", a, raw_accel[i], 1),
                ("deceleration_mps2", a, raw_accel[i], -1),
                ("jerk_mps3", abs(j), raw_jerk[i], 1),
                ("lateral_acceleration_mps2", abs(lat), np.nan, 1),
            ):
                if direction * value > direction * limits[key]:
                    flag(
                        key,
                        i,
                        value,
                        raw,
                        actor,
                        window_seconds=duration,
                        method="centered_velocity_windows",
                    )
        distances = clearance.get(t, {})
        tracked = distances.get("tracked")
        if tracked and tracked["distance_m"] <= limits["tracked_clearance_m"]:
            flag(
                "tracked_clearance_m",
                i,
                tracked["distance_m"],
                tracked["distance_m"],
                tracked["actor_id"],
                method="same_height_2d_footprint",
                overlap_m2=tracked["overlap_m2"],
            )
        row = ticks[t]
        direction = np.array([np.cos(yaw[i]), np.sin(yaw[i])])
        ego = row["ego"]
        leads = []
        for lead in row.get("stopped_leads", []):
            if (lead["road_id"], lead["lane_id"]) != (ego["road_id"], ego["lane_id"]):
                continue
            gap = (np.asarray(lead["position"][:2]) - ego["position"][:2]) @ direction
            if gap > 0:
                leads.append((gap, lead))
        if leads and speed[i] > 0.5:
            gap, lead = min(leads, key=lambda item: item[0])
            closing = speed[i] - np.asarray(lead["velocity"][:2]) @ direction
            ratios = {
                "headway_seconds": gap / speed[i],
                "ttc_seconds": gap / closing if closing > 0.5 else None,
            }
            found.update(
                headway_s=float(ratios["headway_seconds"]),
                ttc_s=None
                if ratios["ttc_seconds"] is None
                else float(ratios["ttc_seconds"]),
            )
            for key, value in ratios.items():
                if value is not None and value < limits[key]:
                    flag(
                        key,
                        i,
                        value,
                        value,
                        lead["id"],
                        method="same_lane_center_separation",
                        gap_m=float(gap),
                    )
        stopped = (
            (seconds[i] if stopped is None else stopped) if speed[i] < 0.25 else None
        )
        if stopped is not None and seconds[i] - stopped > limits["stopped_seconds"]:
            value = seconds[i] - stopped
            flag(
                "stopped_seconds",
                i,
                value,
                value,
                actor,
                method="continuous_low_speed",
                light_hazard=meta.get("light_hazard"),
            )
        error = meta.get("distance_ego_to_route")
        if isinstance(error, (int, float)) and abs(error) > limits["tracking_error_m"]:
            flag(
                "tracking_error_m",
                i,
                abs(error),
                error,
                actor,
                method="expert_routed_path_error",
                changed_route=meta.get("changed_route"),
            )
    triggered = {}
    for item in sorted(scenario.get("events", []), key=lambda event: event["time_us"]):
        if item["state"] == "TRIGGERED":
            triggered[item["name"]] = item["time_us"]
        if item["state"] == "RESOLVED" and item["name"] in triggered:
            elapsed = (item["time_us"] - triggered[item["name"]]) / 1_000_000
            if elapsed > limits["scenario_seconds"]:
                flag(
                    "scenario_seconds",
                    np.searchsorted(clock, item["time_us"]),
                    elapsed,
                    elapsed,
                    method="trigger_to_resolution",
                    scenario=item["name"],
                )
    intervals = []
    for key, flags in candidates.items():
        groups = [[]]
        for flag_row in flags:
            if groups[-1] and flag_row["time_us"] - groups[-1][-1]["time_us"] > 500_000:
                groups.append([])
            groups[-1].append(flag_row)
        smaller = key in {
            "deceleration_mps2",
            "tracked_clearance_m",
            "ttc_seconds",
            "headway_seconds",
        }
        for group in groups:
            peak = (min if smaller else max)(group, key=lambda row: row["value"])
            intervals.append(
                {
                    **peak,
                    "start_us": group[0]["time_us"],
                    "end_us": group[-1]["time_us"],
                    "status": "REVIEW",
                }
            )
    return {
        "intervals": sorted(intervals, key=lambda row: row["time_us"]),
        "raw_extrema": extrema,
        "tick_min_seconds": float(dt.min()),
        "tick_max_seconds": float(dt.max()),
        "policy": limits,
    }, physical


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
    dt = np.diff([tick["world_seconds"] for tick in ticks])
    valid_time = np.isfinite(dt).all() and (dt > 0).all()
    acceleration = np.diff(speed) / dt if valid_time else np.empty(0)
    jerk = np.diff(acceleration) / dt[1:] if valid_time else np.empty(0)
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
