"""Planning replay projections of a verified native evaluation seal."""

from hashlib import sha256
from math import isfinite
from xml.etree import ElementTree

from phase6_capture_index import bounded, decoded, read_frame
from phase6_evaluation_overview import sealed_json
from phase6_ingest import PROJECT_ROOT, directory, integer, read_file
from phase6_sim_export_check import STREAM_PATHS
from phase6_timeseries import same_clock, vector

OBS = STREAM_PATHS["observations"]
PRED = STREAM_PATHS["predictions"]
CTRL = STREAM_PATHS["controls"]
PACKS = "phase6-tiers/camera-clips.jsonl"
ROUTE_XML = "TFv6/lead/src/lead/routes/benchmark_routes/bench2drive"
TRACK_LIMIT = 96
XML_LIMIT = 256 * 1024
POINT_LIMIT = 4096
CLOCK = ("world_frame", "simulation_time_us", "route_time_us", "observation_id", "monotonic_time_ns")


def unavailable(reason, source=None):
    return {"state": "UNAVAILABLE", "value": None, "reason": reason, "source": source}


def available(value, source):
    return {"state": "AVAILABLE", "value": value, "reason": None, "source": source}


def source(seal, name, **facts):
    return {"file": name, "file_sha256": seal.meta["files"][name]["sha256"], **facts}


def clock(observation):
    return {key: observation.get(key) for key in CLOCK}


def xml_keypoints(route):
    expected = route.get("xml_sha256")
    if expected is None:
        return unavailable("route_xml_hash_not_recorded")
    name = f"{ROUTE_XML}/{route['route']}.xml"
    path = PROJECT_ROOT / name
    try:
        with directory(path.parent) as fd:
            raw = read_file(fd, path.name)
    except (OSError, ValueError):
        return unavailable("pinned_route_xml_unavailable")
    if len(raw) > XML_LIMIT or sha256(raw).hexdigest() != expected:
        return unavailable("pinned_route_xml_digest_mismatch")
    try:
        root = ElementTree.fromstring(raw)
        items = root.findall("./route")
        if root.tag != "routes" or len(items) != 1 or items[0].get("id") != str(route["route"]) or items[0].get("town") != route.get("town"):
            return unavailable("pinned_route_xml_identity_mismatch")
        points = [[float(row.attrib[axis]) for axis in "xyz"] for row in items[0].findall("./waypoints/position")]
    except (ElementTree.ParseError, KeyError, ValueError):
        return unavailable("pinned_route_xml_geometry_invalid")
    if not 1 <= len(points) <= POINT_LIMIT or not all(map(vector, points)):
        return unavailable("pinned_route_xml_geometry_invalid")
    return available({"frame": "carla_world", "points": points, "phase": "static_pre_run"},
                     {"file": name, "file_sha256": expected})


def coordinate_system(manifest, key, axes):
    data = manifest.get("coordinate_frames", {}).get(key, {})
    return data if data.get("axes") == axes and data.get("unit") == "m" else None


def planning_context(seal, receipt, folder):
    run = sealed_json(seal, receipt, folder, "run.json")
    route = next((item for item in run.get("routes", []) if item.get("route") == seal.scope["route_id"]), {})
    manifest_name = "phase6/manifest.json"
    manifest = sealed_json(seal, receipt, folder, manifest_name) if manifest_name in seal.meta["files"] else {}
    systems = {
        "carla_world": coordinate_system(manifest, "carla_world", ["map_x", "map_y", "up"]),
        "tfv6_plan_ego": coordinate_system(manifest, "tfv6_plan_ego", ["forward", "right"]),
    }
    return {**seal.scope, "manifest_sha256": seal.digest, "source_kind": seal.meta["source_kind"],
            "reason": "infrastructure_error" if receipt["execution_state"] == "infrastructure_error" else
            "observations_not_recorded" if "index_identity" not in receipt else None,
            "route": route, "route_source": source(seal, "run.json"), "coordinate_frames": systems,
            "coordinate_source": source(seal, manifest_name) if manifest else None,
            "official_route_keypoints": xml_keypoints(route),
            "official_navigation_route": unavailable("dense_runtime_route_not_recorded_in_producer")}


def point_set(value):
    return (isinstance(value, list) and 0 < len(value) <= POINT_LIMIT
            and all(isinstance(xy, list) and len(xy) == 2
                    and all(type(item) in (int, float) and isfinite(item) for item in xy) for xy in value))


def make_prediction(seal, row, observation, anchor, applied=False):
    if not (observation and observation.get("observation_state") == "observed"
            and row.get("observation_id") and row["observation_id"] == observation.get("observation_id")
            and row["world_frame"] == observation["world_frame"]
            and all(row.get("generated_" + key) == observation[key] for key in ("simulation_time_us", "route_time_us"))
            and integer(row.get("generated_monotonic_time_ns"))
            and observation["monotonic_time_ns"] <= row["generated_monotonic_time_ns"]):
        return None
    plan = row.get("planning") or {}
    ref = source(seal, PRED, **clock(observation), prediction_id=row["prediction_id"],
                 generated_monotonic_time_ns=row["generated_monotonic_time_ns"])

    def geometry(field):
        points = plan.get(field)
        if plan.get("frame") != "tfv6_plan_ego" or not point_set(points):
            reason = (plan.get("missing_reasons") or {}).get(field) or "planning_geometry_not_recorded"
            return unavailable(reason, ref)
        times = list(range(250000, 2000001, 250000)) if field == "waypoints_xy_m" and len(points) == 8 else None
        return available({"frame": "tfv6_plan_ego", "points": points, "time_offsets_us": times},
                         {**ref, "field": "planning." + field})

    return {"prediction_id": row["prediction_id"], "input_observation": source(seal, OBS, **clock(observation)),
            "matches_applied_prediction": applied,
            "prediction_existed_at_observation": row["generated_monotonic_time_ns"] < anchor["monotonic_time_ns"],
            **{field: geometry(field) for field in ("route_xy_m", "waypoints_xy_m")}}


def observation_at(db, frame):
    row = db.execute("SELECT row FROM frames WHERE kind='observations' AND frame=?", (frame,)).fetchone()
    return decoded([row])[0] if row else None


def applied_plan(seal, db, replay, anchor):
    controls = [row for row in replay["controls"] if row["record_kind"] == "applied"]
    if len(controls) != 1:
        return unavailable("multiple_same_frame_applications" if controls else "no_applied_control_for_frame")
    row = controls[0]
    if not (same_clock(row, anchor) and all(row.get("applied_" + key) == anchor[key] for key in ("simulation_time_us", "route_time_us"))
            and integer(row.get("applied_monotonic_time_ns")) and row["applied_monotonic_time_ns"] >= anchor["monotonic_time_ns"]
            and row.get("applied_provenance") == "CARLA apply_control returned successfully"):
        return unavailable("applied_control_clock_mismatch")
    ref = source(seal, CTRL, **clock(anchor), control_id=row["control_id"], prediction_id=row.get("prediction_id"),
                 applied_monotonic_time_ns=row["applied_monotonic_time_ns"],
                 generated_monotonic_time_ns=row.get("generated_monotonic_time_ns"))
    match = next((pred for pred in replay["applied_prediction_references"] if pred["prediction_id"] == row.get("prediction_id")), None)
    prediction = None
    if match is not None and match["world_frame"] <= anchor["world_frame"]:
        prediction = make_prediction(seal, match, observation_at(db, match["world_frame"]), anchor, applied=True)
        if prediction and not prediction_precedes_control(match, row, anchor):
            prediction = None
    return available({"control_id": row["control_id"], "prediction_id": row.get("prediction_id"),
                      "prediction_age_us": row.get("prediction_age_us"), "prediction_fresh": row.get("prediction_fresh"),
                      "prediction": prediction, "command": row["applied"],
                      "reference": row.get("reference"), "phase": "after_control_application"}, ref)


def prediction_precedes_control(prediction, control, anchor):
    generated = control.get("generated_monotonic_time_ns")
    if not integer(generated):
        return False
    simulation = control.get("generated_simulation_time_us")
    return (integer(simulation)
            and prediction["generated_monotonic_time_ns"] <= generated <= control["applied_monotonic_time_ns"]
            and prediction["generated_simulation_time_us"] <= simulation <= anchor["simulation_time_us"]
            and control.get("prediction_age_us") == anchor["simulation_time_us"] - prediction["generated_simulation_time_us"]
            and control.get("prediction_fresh") is (prediction["world_frame"] == anchor["world_frame"]))


def controller_reference(applied):
    data, ref = applied["value"], applied["source"]
    if data is None:
        return unavailable(applied["reason"])
    reference = data["reference"]
    if not isinstance(reference, dict) or reference.get("prediction_id") != data["prediction_id"]:
        return unavailable("applied_controller_reference_not_recorded", ref)
    channels = {}
    for name in ("steer", "throttle", "brake"):
        modality = reference.get(f"{name}_modality")
        field = {"route": "route_xy_m", "waypoint": "waypoints_xy_m"}.get(modality)
        geometry = (data["prediction"] or {}).get(field)
        speed = reference.get("target_speed_mps")
        if geometry and geometry["state"] == "AVAILABLE":
            channels[name] = available({"modality": modality, "geometry": geometry["value"]}, geometry["source"])
        elif modality == "target_speed" and type(speed) in (int, float) and isfinite(speed):
            channels[name] = available({"modality": modality, "target_speed_mps": speed, "unit": "m/s"},
                                       {**ref, "field": "reference.target_speed_mps"})
        else:
            channels[name] = unavailable("controller_channel_evidence_not_recorded", ref)
    if not any(item["state"] == "AVAILABLE" for item in channels.values()):
        return unavailable("controller_channel_evidence_not_recorded", ref)
    return available({"channels": channels, "control_id": data["control_id"],
                      "prediction_id": data["prediction_id"], "phase": "after_control_application",
                      "internal_tracker_target": unavailable("controller_internal_target_not_recorded")}, {**ref, "field": "reference"})


def within_anchor(row, anchor, future):
    fields = ("world_frame", "simulation_time_us", "route_time_us", "monotonic_time_ns")
    return all(row[key] > anchor[key] for key in fields) if future else all(row[key] <= anchor[key] for key in fields)


def ego_track(seal, db, anchor, *, future=False):
    window = "frame > ? ORDER BY frame" if future else "frame <= ? ORDER BY frame DESC"
    rows = decoded(db.execute(f"SELECT row FROM frames WHERE kind='observations' AND {window} LIMIT ?",
                              (anchor["world_frame"], TRACK_LIMIT)))
    samples = []
    for row in rows if future else reversed(rows):
        if not within_anchor(row, anchor, future):
            continue
        pose = row.get("ego_pose") or {}
        xyz = pose.get("actor_origin_xyz_m")
        xyz = xyz if row.get("observation_state") == "observed" and pose.get("frame") == "carla_world" and vector(xyz) else None
        samples.append({**clock(row), "xyz_m": xyz})
    obs_source = source(seal, OBS)
    if not any(row["xyz_m"] is not None for row in samples):
        return unavailable("future_ego_poses_not_recorded" if future else "ego_world_poses_not_recorded", obs_source)
    return available({"frame": "carla_world", "samples": samples, "interpolated": False,
                      "phase": "retrospective_only" if future else "at_observation",
                      "window_limit": TRACK_LIMIT}, obs_source)


def gt_actors(seal, db, obs):
    if PACKS not in seal.meta["files"] or not obs.get("observation_id"):
        return unavailable("bounded_actor_snapshot_not_retained_for_frame")
    tracks = {}
    packs = decoded(db.execute("SELECT row FROM packs WHERE frame=? ORDER BY clip LIMIT 65", (obs["world_frame"],)))
    if len(packs) > 64:
        return unavailable("too_many_actor_snapshots_for_frame")
    contexts = []
    for pack in packs:
        capture = pack.get("capture", {})
        context = capture.get("world_context") or {}
        if (same_clock(pack, obs) and capture.get("observation_id") == obs["observation_id"]
                and context.get("state") == "observed" and context.get("coordinate_frame") == "carla_world"
                and context.get("source") == "same CARLA WorldSnapshot and selected native Actor metadata"):
            contexts.append(context)
    if not contexts or any(context != contexts[0] for context in contexts[1:]):
        return unavailable("conflicting_same_frame_actor_snapshots" if contexts else "bounded_actor_snapshot_not_retained_for_frame")
    context = contexts[0]
    for actor in context.get("actors", []):
        actor_id = actor.get("actor_id")
        if integer(actor_id) and vector(actor.get("origin_world_m")) and actor_id != context.get("ego_actor_id"):
            if actor_id in tracks and tracks[actor_id] != actor:
                return unavailable("conflicting_same_frame_actor_snapshots")
            tracks[actor_id] = actor
    return available({"frame": "carla_world", "actors": list(tracks.values()), "radius_m": context.get("radius_m"),
                      "truncated": bool(context.get("scan_truncated") or context.get("selection_truncated"))},
                     source(seal, PACKS, **clock(obs)))


def planning_frame(seal, db, world_frame):
    replay = read_frame(db, world_frame)
    if replay is None:
        return None
    obs = replay["observation"]
    applied = applied_plan(seal, db, replay, obs)
    applied_id = (applied["value"] or {}).get("prediction_id")
    generated = [item for row in replay["predictions"]
                 if (item := make_prediction(seal, row, obs, obs, row["prediction_id"] == applied_id)) is not None]
    layers = {
        "applied_plan": applied,
        "newly_generated_predictions": available(generated, source(seal, PRED, **clock(obs))) if generated
        else unavailable("no_prediction_generated_for_observation"),
        "controller_reference": controller_reference(applied),
        "ego_observed_track": ego_track(seal, db, obs),
        "lane_at_observation": available(obs["lane"], source(seal, OBS, **clock(obs))) if obs.get("lane")
        else unavailable("exact_lane_not_recorded"),
        "nearby_world_actors": gt_actors(seal, db, obs),
        "expert_reference": unavailable("no_independent_expert_reference_bound_to_this_observation"),
        "predicted_actor": unavailable("no_actor_forecast_with_bound_as_of_source_in_seal"),
        "map_lane_geometry": unavailable("no_verified_map_geometry_in_seal"),
        "risk_geometry": unavailable("no_verified_risk_region_geometry_in_seal"),
    }
    return bounded({**replay, "planning": {"anchor": clock(obs), "layers": layers}})


def retrospective_ego(seal, db, world_frame):
    obs = observation_at(db, world_frame)
    if obs is None:
        return None
    return bounded({"view": "retrospective-ego", "anchor": clock(obs),
                    "retrospective_ego_track": ego_track(seal, db, obs, future=True)})
