"""Classify route setup, ScenarioRunner activation and observed interaction independently."""

from xml.etree import ElementTree

import numpy as np
from shapely.geometry import LineString


def event_at(state, row, **evidence):
    return {
        "state": state,
        "frame": row["frame"],
        "time_us": row["expert_step"] * 50_000,
        **evidence,
    }


def movement(ticks):
    positions = np.asarray([row["ego"]["position"][:2] for row in ticks])
    heading = np.rad2deg(np.unwrap(np.deg2rad([row["ego"]["yaw"] for row in ticks])))
    return positions, heading


def interaction(scenario, ticks, active, actors, meta):
    vehicle_xy, heading = movement(ticks)
    if scenario.startswith(("SignalizedJunction", "NonSignalizedJunction")):
        junction = [i for i, row in enumerate(ticks) if row["ego"].get("junction")]
        if not junction:
            return None, None, "No junction entry in measured ego topology"
        after = next(
            (
                i
                for i in range(junction[-1] + 1, len(ticks))
                if not ticks[i]["ego"].get("junction")
            ),
            None,
        )
        direction = -1 if "LeftTurn" in scenario else 1
        if (
            after is None
            or direction * (heading[after] - heading[max(junction[0] - 3, 0)]) < 20
        ):
            return (
                (ticks[junction[0]], {}),
                None,
                "Junction exit and intended turn angle not established",
            )
        return (
            (ticks[junction[0]], {}),
            ticks[after],
            "Observed junction entry and exit with signed heading change",
        )
    if scenario in {"ConstructionObstacle", "ParkedObstacle", "Accident"}:
        for i in active:
            row = ticks[i]
            data = meta.get(row["expert_step"] * 50_000, {})
            blocker = set(data.get("scenario_obstacles_ids", [])) & set(actors)
            if not blocker or not data.get("changed_route"):
                continue
            for j in range(i + 1, len(ticks)):
                later = meta.get(ticks[j]["expert_step"] * 50_000, {})
                if (
                    not later.get("changed_route", True)
                    and np.linalg.norm(vehicle_xy[j] - vehicle_xy[i]) >= 5
                ):
                    return (
                        (row, {"actor_ids": sorted(blocker)}),
                        ticks[j],
                        "Scenario actor displaced original routing and ego returned to the route",
                    )
            return (
                (row, {"actor_ids": sorted(blocker)}),
                None,
                "Expert rerouted around observed obstacle, route return unconfirmed",
            )
        return None, None, "No shared ScenarioRunner and Expert reroute evidence"
    if scenario in {"PedestrianCrossing", "DynamicObjectCrossing"}:
        ego_path = LineString(vehicle_xy)
        for actor_id, history in actors.items():
            walker = [
                (i, value)
                for i, value in history
                if value["type"].startswith("walker.")
                and abs(value["position"][2] - ticks[i]["ego"]["position"][2]) < 2
            ]
            if len(walker) < 2:
                continue
            path = LineString(value["position"][:2] for _, value in walker)
            if not path.crosses(ego_path):
                continue
            crossing = np.array(
                ego_path.intersection(path).representative_point().coords[0]
            )
            conflict = int(np.argmin(np.linalg.norm(vehicle_xy - crossing, axis=1)))
            for i, value in walker:
                data = meta.get(ticks[i]["expert_step"] * 50_000, {})
                if i > conflict or actor_id not in (
                    data.get("walker_affecting_id"),
                    data.get("speed_reduced_by_obj_id"),
                ):
                    continue
                if data.get("target_speed", np.inf) >= data.get(
                    "target_speed_limit", 0
                ):
                    continue
                after = next(
                    (
                        j
                        for j in range(max(conflict, walker[-1][0]) + 1, len(ticks))
                        if np.linalg.norm(vehicle_xy[j] - crossing) > 3
                    ),
                    None,
                )
                return (
                    (
                        ticks[i],
                        {
                            "actor_ids": [actor_id],
                            "crossing_xy_m": crossing.tolist(),
                            "target_speed_mps": data["target_speed"],
                        },
                    ),
                    ticks[after] if after is not None else None,
                    "Measured ground-level paths intersect, Expert slowed for the same actor, and Ego progressed past the intersection",
                )
        return (
            None,
            None,
            "Ground-level path crossing and ego response not jointly established",
        )
    if scenario == "HardBreakRoute":
        leads = {}
        for row in ticks:
            ego = row["ego"]
            angle = np.deg2rad(ego["yaw"])
            forward = np.array([np.cos(angle), np.sin(angle)])
            for lead in row.get("stopped_leads", []):
                separation = float(
                    (np.asarray(lead["position"][:2]) - ego["position"][:2]) @ forward
                )
                if (lead["road_id"], lead["lane_id"]) != (
                    ego["road_id"],
                    ego["lane_id"],
                ) or separation <= 0:
                    continue
                speed = float(np.linalg.norm(lead["velocity"][:2]))
                leads.setdefault(lead["id"], []).append((row, separation, speed))
        for actor_id, observations in sorted(
            leads.items(), key=lambda entry: entry[1][0][1]
        ):
            peak = 0.0
            stopped_at = None
            lowest_ego_speed = np.inf
            evidence = None
            for row, separation, speed in observations:
                ego_speed = float(np.linalg.norm(row["ego"]["velocity"][:2]))
                peak = max(peak, speed)
                if stopped_at is None and speed <= 0.5 and peak - speed >= 2:
                    stopped_at = row
                    evidence = {
                        "actor_ids": [actor_id],
                        "approach_speed_mps": peak,
                        "lead_speed_mps": speed,
                        "longitudinal_separation_m": separation,
                    }
                if stopped_at is not None:
                    lowest_ego_speed = min(lowest_ego_speed, ego_speed)
                    if (
                        row["expert_step"] - stopped_at["expert_step"] >= 10
                        and lowest_ego_speed <= 1
                        and speed > 2
                        and ego_speed > 1
                    ):
                        return (
                            (stopped_at, evidence),
                            row,
                            "Affected same-lane lead decelerated to a stop, ego slowed with positive separation, and both resumed",
                        )
            if stopped_at is not None:
                return (
                    (stopped_at, evidence),
                    None,
                    "Same-lane lead stopped, coupled resumption unconfirmed",
                )
        return None, None, "No measured deceleration from an affected same-lane lead"
    return None, None, "No verification policy for this official scenario"


def inspect(spec, ticks, meta, result):
    if not ticks:
        return "NOT TESTED", {"reason": "No world observation", "events": []}
    if {row["town"].removesuffix("_Opt") for row in ticks} != {
        spec["town"].removesuffix("_Opt")
    }:
        return "FAIL", {
            "reason": "Observed CARLA town disagrees with official route",
            "events": [],
        }
    observed = ticks[0]["weather"]
    expected = (
        spec["weather"][0]
        if spec["weather"]
        else {"cloudiness": 50, "sun_altitude_angle": 70}
    )
    if any(
        abs(observed[key] - float(expected[key])) > 0.05
        for key in observed.keys() & expected.keys()
    ):
        return "FAIL", {
            "reason": "Observed startup weather disagrees with the official parser",
            "events": [],
        }
    if (spec.get("variation") or {}).get("precipitation") is not None:
        rain = float(spec["variation"]["precipitation"])
        if any(abs(row["weather"]["precipitation"] - rain) > 0.05 for row in ticks):
            return "FAIL", {
                "reason": "Observed precipitation deviates from the controlled route override",
                "events": [],
            }
    configured = [ElementTree.fromstring(xml) for xml in spec["scenarios"]]
    events = []
    if not configured:
        xy, _ = movement(ticks)
        distance = np.linalg.norm(xy[-1] - xy[0])
        if not result or result["scores"]["score_route"] < 100 or distance < 2:
            return "FAIL", {
                "reason": "Normal-driving route failed to progress and finish",
                "events": events,
            }
        events.append(event_at("COMPLETED", ticks[-1], displacement_m=float(distance)))
        return "PASS", {
            "configured": [],
            "observed_weather": observed,
            "observed": [],
            "events": events,
        }
    observed_types = []
    status = "PASS"
    reasons = []
    for declared in configured:
        scenario = declared.attrib["type"]
        name = declared.attrib.get("name")
        events.append(event_at("DEFINED", ticks[0], name=name, scenario=scenario))
        found = [
            (i, data)
            for i, row in enumerate(ticks)
            for data in row["scenarios"]
            if data["type"] == scenario and data["name"] == name
        ]
        history = {}
        for i, data in found:
            for actor in data["actors"]:
                if actor["present"]:
                    history.setdefault(actor["id"], []).append((i, actor))
        if history:
            earliest = min(observations[0][0] for observations in history.values())
            events.append(
                event_at(
                    "SPAWNED", ticks[earliest], name=name, actor_ids=sorted(history)
                )
            )
        active = [i for i, data in found if data["active"] is True]
        if not active:
            status = "FAIL"
            reasons.append(f"{name}: no ScenarioRunner trigger observed")
            continue
        observed_types.append(scenario)
        events.append(
            event_at(
                "TRIGGERED", ticks[active[0]], name=name, blackboard=found[0][1]["key"]
            )
        )
        evidence, resolution, reason = interaction(
            scenario, ticks, active, history, meta
        )
        reasons.append(f"{name}: {reason}")
        if evidence is not None:
            row, extra = evidence
            events.append(event_at("INTERACTION_OBSERVED", row, name=name, **extra))
        if resolution is not None:
            events.append(event_at("RESOLVED", resolution, name=name))
        elif status != "FAIL":
            status = "NOT TESTED"
    if result and result["scores"]["score_route"] == 100:
        events.append(event_at("COMPLETED", ticks[-1]))
    return status, {
        "configured": [node.get("type") for node in configured],
        "observed": observed_types,
        "observed_weather": observed,
        "events": events,
        "reason": "; ".join(reasons),
    }
