"""Label observed ego motion and measured interactions over timestamp windows."""

import numpy as np
from py123d.datatypes.map_objects.map_layer_types import MapLayer
from py123d.geometry import Point2D
from shapely.geometry import Point


def events(scenario, ticks):
    """Only emit scenario-level behaviors with both observed interaction and resolution."""
    behavior = {
        "ConstructionObstacle": "Obstacle Avoidance",
        "ParkedObstacle": "Obstacle Avoidance",
        "Accident": "Obstacle Avoidance",
        "PedestrianCrossing": "Yield to Pedestrian",
        "DynamicObjectCrossing": "Yield to Pedestrian",
        "HardBreakRoute": "Lead Vehicle Braking",
        "SignalizedJunctionRightTurn": "Right Turn",
        "SignalizedJunctionLeftTurn": "Left Turn",
        "NonSignalizedJunctionLeftTurn": "Left Turn",
    }
    by_name = {}
    for row in scenario.get("events", []):
        if row.get("name"):
            by_name.setdefault(row["name"], {})[row["state"]] = row
    result = []
    for name, states in by_name.items():
        observed, resolved = states.get("INTERACTION_OBSERVED"), states.get("RESOLVED")
        label = behavior.get(states.get("DEFINED", {}).get("scenario"))
        if observed and resolved and label:
            result.append(
                {
                    "label": label,
                    "name": name,
                    "start_us": observed["time_us"],
                    "end_us": resolved["time_us"],
                    "actor_ids": observed.get("actor_ids", []),
                    "evidence": "ScenarioRunner + CARLA ego/actor observation",
                }
            )
    stop, settled = None, None
    moving = False
    for timestamp, row in sorted(ticks.items()):
        speed = np.linalg.norm(row["ego"]["velocity"][:2])
        if speed < 0.25 and moving:
            if stop is None:
                stop = timestamp
            if timestamp - stop >= 500_000:
                settled = stop
        else:
            stop = None
        if speed > 1:
            if settled is not None:
                result.append(
                    {
                        "label": "Stop and Go",
                        "start_us": settled,
                        "end_us": timestamp,
                        "actor_ids": [],
                        "evidence": "Measured ego stop and restart",
                    }
                )
            settled, moving = None, True
    return sorted(result, key=lambda row: row["start_us"])


def match_lane(map_api, row):
    """Find the lane containing the ego center with a compatible heading and height."""
    x, y, z = row["ego"]["position"]
    yaw = np.deg2rad(-row["ego"]["yaw"])
    heading = np.array([np.cos(yaw), np.sin(yaw)])
    point = Point(x, -y)
    lanes = map_api.get_layer_objects_in_radius(Point2D(x=x, y=-y), 15.0, MapLayer.LANE)
    matches = []
    for lane in lanes:
        line = lane.centerline.linestring
        distance = line.project(point)
        midpoint = line.interpolate(distance)
        if midpoint.has_z and abs(midpoint.z - z) > 3:
            continue
        if not lane.shapely_polygon.buffer(0.25).covers(point):
            continue
        before = line.interpolate(max(0, distance - 0.5))
        after = line.interpolate(min(line.length, distance + 0.5))
        delta = np.array([after.x - before.x, after.y - before.y])
        norm = np.linalg.norm(delta)
        if norm and delta @ heading / norm >= 0.65:
            matches.append((line.distance(point), lane))
    return min(matches, key=lambda item: item[0])[1] if matches else None


def maneuver(rows, metadata, params, find_lane=None):
    if len(rows) < 3:
        return {
            "lateral": "Unknown / Ambiguous",
            "longitudinal": "Unknown / Ambiguous",
            "evidence": {},
        }
    position = np.array([row["ego"]["position"][:2] for row in rows])
    velocity = np.array([row["ego"]["velocity"][:2] for row in rows])
    angle = np.unwrap(np.deg2rad([row["ego"]["yaw"] for row in rows]))
    basis = np.array(
        [[np.cos(angle[0]), -np.sin(angle[0])], [np.sin(angle[0]), np.cos(angle[0])]]
    )
    local = (position - position[0]) @ basis
    speeds = np.linalg.norm(velocity, axis=1)
    forward = (velocity * np.column_stack([np.cos(angle), np.sin(angle)])).sum(axis=1)
    path_length = float(np.linalg.norm(np.diff(position, axis=0), axis=1).sum())
    yaw = float(np.rad2deg(angle[-1] - angle[0]))
    junction = any(meta.get("is_junction", False) for meta in metadata)
    lanes = [(meta.get("road_id"), meta.get("lane_id")) for meta in metadata]
    road_start, lane_start = lanes[0]
    road_end, lane_end = lanes[-1]
    width = metadata[0].get("ego_lane_width") or 0
    moved = abs(local[-1, 1])
    side = "Right" if local[-1, 1] > 0 else "Left"
    turning = path_length >= params["minimum_turn_distance_m"]
    delta = float(speeds[-1] - speeds[0])
    stop = params["stop_speed_mps"]
    speed_change = params["minimum_speed_change_mps"]
    topology = None
    lane_transition = (
        not junction
        and road_start == road_end
        and lane_start
        and lane_end
        and lane_start != lane_end
        and lane_start * lane_end > 0
        and width > 0
        and width * 0.65 <= moved <= width * 1.6
        and abs(yaw) < params["turn_degrees"]
        and lanes.count(lanes[-1]) >= 3
    )
    if lane_transition and find_lane:
        start, end = find_lane(rows[0]), find_lane(rows[-1])
        maintained = find_lane(rows[-3])
        if start is not None and end is not None and maintained is not None:
            adjacent = start.right_lane_id if side == "Right" else start.left_lane_id
            topology = {
                "start": start.object_id,
                "end": end.object_id,
                "side": side,
                "adjacent": adjacent == end.object_id != start.object_id,
                "maintained": end.object_id == maintained.object_id,
            }
    if np.median(forward) < -stop:
        lateral, longitudinal = "Reverse", "Reverse"
    else:
        if speeds.max() <= stop:
            lateral = "Stationary"
        elif junction and turning and abs(yaw) >= params["turn_degrees"]:
            lateral = "Right Turn" if yaw > 0 else "Left Turn"
        elif lane_transition:
            lateral = (
                f"Lane Change {side}"
                if topology and topology["adjacent"] and topology["maintained"]
                else "Unknown / Ambiguous"
            )
        elif turning and abs(yaw) >= params["curve_degrees"]:
            lateral = "Curve Following"
        elif (
            (road_start == road_end or junction)
            and abs(yaw) < params["curve_degrees"]
            and moved < 0.8
        ):
            lateral = "Straight"
        else:
            lateral = "Unknown / Ambiguous"
        if speeds.max() <= stop:
            longitudinal = "Stopped"
        elif speeds[0] <= stop and delta > speed_change:
            longitudinal = "Restarting"
        elif delta > speed_change:
            longitudinal = "Accelerating"
        elif delta < -speed_change:
            longitudinal = "Decelerating"
        else:
            longitudinal = "Cruising"
    return {
        "lateral": lateral,
        "longitudinal": longitudinal,
        "evidence": {
            "heading_degrees_carla": yaw,
            "length_m": path_length,
            "lateral_right_m": float(local[-1, 1]),
            "speed_change_mps": delta,
            "lanes": [list(lanes[0]), list(lanes[-1])],
            "junction": junction,
            "map_topology": topology,
        },
        "trajectory_forward_right_m": local.tolist(),
    }


def finite(value):
    return (
        float(value)
        if isinstance(value, (float, int, np.generic)) and np.isfinite(value)
        else None
    )


def classify(anchor, view, ticks, metadata, scenario, policy, find_lane=None):
    params = policy["maneuver"]
    if anchor not in ticks or anchor not in metadata:
        return {"version": policy["taxonomy_version"], "status": "NOT TESTED"}
    times = sorted(ticks)
    row, meta = ticks[anchor], metadata[anchor]

    def window(start, end):
        selected = [t for t in times if start <= t <= end]
        return maneuver(
            [ticks[t] for t in selected],
            [metadata.get(t, {}) for t in selected],
            params,
            find_lane,
        )

    surrounding = window(anchor - params["window_us"], anchor + params["window_us"])
    future = window(anchor, anchor + 2_000_000)
    if meta.get("changed_route") is False and surrounding["lateral"] in {
        "Lane Change Left",
        "Lane Change Right",
    }:
        previous = metadata.get(anchor - params["window_us"], {})
        if previous.get("changed_route") is True:
            surrounding["lateral"] = "Lane Return"
    interaction = []
    if meta.get("walker_affecting_id") not in (None, -1):
        interaction.append(
            {"label": "Pedestrian Interaction", "actor_id": meta["walker_affecting_id"]}
        )
    if meta.get("vehicle_affecting_id") not in (None, -1):
        interaction.append(
            {"label": "Vehicle Following", "actor_id": meta["vehicle_affecting_id"]}
        )
    if meta.get("light_hazard"):
        interaction.append({"label": "Traffic Light Interaction"})
    if meta.get("changed_route"):
        for actor_id in meta.get("scenario_obstacles_ids", []):
            interaction.append(
                {"label": "Static Obstacle Interaction", "actor_id": actor_id}
            )
    for entry in interaction:
        entry["time_us"] = anchor
    ego_speed = float(np.linalg.norm(row["ego"]["velocity"][:2]))
    physical = {
        "speed_mps": ego_speed,
        "target_speed_mps": finite(meta.get("target_speed")),
        "tracking_error_m": finite(meta.get("distance_ego_to_route")),
        "steer": finite(meta.get("steer")),
        "ttc_s": None,
        "clearance_m": None,
        "headway_s": None,
        "accel_mps2": None,
        "jerk_mps3": None,
        "lateral_accel_mps2": None,
        "curvature_per_m": None,
    }
    if all(t in ticks for t in (anchor - 50_000, anchor + 50_000)):
        previous = np.asarray(ticks[anchor - 50_000]["ego"]["velocity"][:2])
        following = np.asarray(ticks[anchor + 50_000]["ego"]["velocity"][:2])
        physical["accel_mps2"] = float(
            (np.linalg.norm(following) - np.linalg.norm(previous)) / 0.1
        )
        physical["jerk_mps3"] = float(
            (np.linalg.norm(following) - 2 * ego_speed + np.linalg.norm(previous))
            / 0.0025
        )
        angle = np.deg2rad(row["ego"]["yaw"])
        lateral_accel = float(
            ((following - previous) / 0.1) @ np.array([-np.sin(angle), np.cos(angle)])
        )
        physical["lateral_accel_mps2"] = lateral_accel
        if ego_speed > 1:
            physical["curvature_per_m"] = lateral_accel / ego_speed**2
    heading = np.deg2rad(row["ego"]["yaw"])
    forward_axis = np.array([np.cos(heading), np.sin(heading)])
    for lead in row.get("stopped_leads", []):
        if (lead["road_id"], lead["lane_id"]) != (
            row["ego"]["road_id"],
            row["ego"]["lane_id"],
        ):
            continue
        distance = float(
            (np.asarray(lead["position"][:2]) - row["ego"]["position"][:2])
            @ forward_axis
        )
        if distance > 0 and ego_speed > 0.5:
            closing = ego_speed - np.asarray(lead["velocity"][:2]) @ forward_axis
            physical["headway_s"] = distance / ego_speed
            physical["ttc_s"] = distance / closing if closing > 0.5 else None
    actual = scenario.get("observed", [])
    configured = scenario.get("configured", [])
    return {
        "version": policy["taxonomy_version"],
        "configured_scenario": configured,
        "observed_scenario": actual,
        "scenario_family": [
            policy["scenario_families"].get(name, "Unknown") for name in actual
        ]
        or ["Normal Driving" if not configured else "Unknown"],
        "surrounding": surrounding,
        "future": future,
        "interaction": interaction,
        "control": {
            "brake": bool(meta.get("brake")),
            "throttle": finite(meta.get("throttle")),
            "changed_route": bool(meta.get("changed_route")),
        },
        "environment": {
            "town": row["town"],
            "weather": row["weather"],
            "lighting": "Day" if row["weather"]["sun_altitude_angle"] >= 0 else "Night",
            "view": view,
            "road_id": meta.get("road_id"),
            "lane_id": meta.get("lane_id"),
            "junction_id": meta.get("junction_id"),
            "visibility": meta.get("visual_visibility"),
        },
        "position_carla_m": row["ego"]["position"],
        "physical": physical,
    }
