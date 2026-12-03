"""Build a read-only Dashboard planning trace from a verified Phase 6 seal."""

import argparse
from collections import deque
import hashlib
import json
import math
from pathlib import Path
import struct
from xml.etree import ElementTree

from phase6_diagnostic_geometry import number, xy
from phase6_diagnostic_inputs import (
    CONTROLS,
    CPU_SOURCE,
    NATIVE_SOURCE,
    OBSERVATIONS,
    PREDICTIONS,
    SealedAttempt,
    diagnostic_bytes,
    source_clock,
)
from phase6_diagnostic_native import SNAPSHOT_SOURCE, vector3
from phase6_eval import ROUTES
from phase6_export import (
    SMALL_JSON,
    coordinate_contract,
    project_source,
    read_file,
    read_json,
)
from phase6_export_tiers import CLIPS
from phase6_export_validation import digest, integer, require
from phase6_stop_provenance import lane_fact, same_frame_context, velocity_fact


SCHEMA_VERSIONS = (1, 2)
CAPTURE = "phase6/manifest.json"
VIEWS = ("observation", "frame-replay", "retrospective-ego")
SAMPLE_LIMIT = 256
PLAN_FRAME = "tfv6_plan_ego"
WORLD_FRAME = "carla_world"
CONTROLLER = (
    "TransfuserAgent.compute_control prediction argument and selected modalities"
)
FORWARD = "PolicyRunner.forward actual arguments before inference"
NAV_TARGETS = ("previous_target_point", "target_point", "next_target_point")


def unavailable(reason):
    return {"state": "UNAVAILABLE", "value": None, "reason": reason, "source": None}


def available(value, source):
    return {"state": "AVAILABLE", "value": value, "reason": None, "source": source}


def route_keypoints(project, attempt, plan, route_xml):
    if route_xml is None:
        return unavailable("pinned_route_xml_not_supplied")
    path = project_source(project, route_xml)
    route = next(
        row for row in plan["routes"] if row["route"] == attempt.identity["route_id"]
    )
    with read_file(path, SMALL_JSON) as (handle, size):
        raw = handle.read(size + 1)
    sha = hashlib.sha256(raw).hexdigest()
    require(
        sha == route["xml_sha256"], "route XML SHA-256 does not match sealed Run plan"
    )
    root = ElementTree.fromstring(raw)
    nodes = root.findall("route")
    require(
        root.tag == "routes"
        and len(nodes) == 1
        and nodes[0].get("id") == str(route["route"])
        and nodes[0].get("town") == route["town"],
        "route XML does not identify this sealed Route and Town",
    )
    points = [
        [float(node.attrib[axis]) for axis in "xyz"]
        for node in nodes[0].findall("./waypoints/position")
    ]
    require(
        bool(points) and all(vector3(point) for point in points),
        "invalid official world route keypoints",
    )
    return available(
        {
            "kind": "static_official_xml_keypoints",
            "frame": WORLD_FRAME,
            "points": points,
            "time_basis": "static_route_definition",
            "availability_phase": "static_pre_run",
            "interpolated": False,
        },
        {
            "file": (Path("TFv6/lead") / ROUTES / f"{route['route']}.xml").as_posix(),
            "file_sha256": sha,
            "scope": "pinned_route_asset",
            "run_plan": attempt.reference("run.json", route_id=route["route"]),
        },
    )


def observation_rows(attempt, frame, observation_id, samples, future):
    anchor = None
    any_row = False
    picked = deque(maxlen=samples)
    for row in attempt.journal(OBSERVATIONS):
        any_row = True
        if row["world_frame"] == frame:
            anchor = row
        if future:
            if row["world_frame"] > frame and anchor is not None:
                picked.append(row)
                if len(picked) == samples:
                    break
        elif row["world_frame"] <= frame:
            picked.append(row)
        else:
            break
    require(
        anchor is not None or not any_row,
        "requested World Frame is not recorded in this Attempt",
    )
    if observation_id is not None:
        require(
            anchor is not None and anchor["observation_id"] == observation_id,
            "requested Observation ID does not bind to the World Frame",
        )
    return anchor, picked


def observation_source(attempt, row):
    return attempt.reference(
        OBSERVATIONS,
        time=source_clock(row),
        observation_id=row["observation_id"],
        monotonic_time_ns=row["monotonic_time_ns"],
    )


def world_pose(row):
    pose = row["ego_pose"]
    if pose is None:
        return None
    require(
        pose["frame"] == WORLD_FRAME
        and pose["actor_frame"] == "carla_ego_actor"
        and vector3(pose["actor_origin_xyz_m"])
        and vector3(pose["pitch_yaw_roll_deg"])
        and (pose["bbox_center_xyz_m"] is None or vector3(pose["bbox_center_xyz_m"]))
        and pose.get("unit", "m") == "m"
        and pose.get("axes", ["map_x", "map_y", "up"]) == ["map_x", "map_y", "up"],
        "Ego World pose coordinates, axes or unit are invalid",
    )
    return {
        "frame": WORLD_FRAME,
        "actor_origin_xyz_m": pose["actor_origin_xyz_m"],
        "bbox_center_xyz_m": pose["bbox_center_xyz_m"],
        "bbox_center_missing_reason": pose.get("bbox_center_missing_reason"),
        "pitch_yaw_roll_deg": pose["pitch_yaw_roll_deg"],
        "provenance": pose["provenance"],
    }


def ego_track(attempt, samples, *, future):
    material = []
    for row in samples:
        pose = world_pose(row)
        material.append(
            {
                **source_clock(row),
                "observation_id": row["observation_id"],
                "pose": pose,
                "reason": row.get("ego_pose_missing_reason") if pose is None else None,
            }
        )
    if not any(item["pose"] is not None for item in material):
        return unavailable("no_ego_pose_in_requested_observation_samples")
    return available(
        {
            "frame": WORLD_FRAME,
            "samples": material,
            "interpolated": False,
            "availability_phase": "retrospective_only" if future else "at_observation",
            "line_rule": "break_on_nonconsecutive_world_frame_or_missing_pose",
        },
        attempt.reference(OBSERVATIONS),
    )


def prediction_clock(row):
    return {**source_clock(row, "generated_"), "world_frame": row["world_frame"]}


def prediction_output(attempt, row, applied_id):
    plan = row["planning"]
    require(
        plan["frame"] == PLAN_FRAME
        and plan.get("unit", "m") == "m"
        and plan.get("axes", ["forward", "right"]) == ["forward", "right"]
        and plan.get("world_transform") is None,
        "prediction coordinates, axes, unit or world transform are invalid",
    )
    outputs = {}
    for name in ("route_xy_m", "waypoints_xy_m"):
        points = plan.get(name)
        if points is not None:
            require(
                isinstance(points, list) and all(xy(point) for point in points),
                f"invalid numeric coordinates in {name}",
            )
        if not points:
            outputs[name] = unavailable(
                (plan.get("missing_reasons") or {}).get(name)
                or "prediction_geometry_unavailable"
            )
            continue
        value = {"frame": PLAN_FRAME, "points": points}
        if name == "waypoints_xy_m":
            value["time_offsets_us"] = (
                [250_000 * offset for offset in range(1, 9)]
                if len(points) == 8
                else None
            )
            value["time_grid_missing_reason"] = (
                None
                if len(points) == 8
                else "full_pinned_eight_waypoint_horizon_not_retained"
            )
            value["time_origin"] = "prediction_input_observation"
        outputs[name] = available(
            value,
            attempt.reference(
                PREDICTIONS,
                time=prediction_clock(row),
                observation_id=row["observation_id"],
                prediction_id=row["prediction_id"],
                generated_monotonic_time_ns=row["generated_monotonic_time_ns"],
                field=f"planning.{name}",
            ),
        )
    return {
        "prediction_id": row["prediction_id"],
        "input_observation_id": row["observation_id"],
        "generated_clock": prediction_clock(row),
        "generated_monotonic_time_ns": row["generated_monotonic_time_ns"],
        "matches_applied_prediction": None
        if applied_id is None
        else row["prediction_id"] == applied_id,
        **outputs,
    }


def control_use(reference):
    if reference.get("provenance") != CONTROLLER:
        return {"route_xy_m": "UNVERIFIED", "waypoints_xy_m": "UNVERIFIED"}
    steer, throttle, brake = (
        reference.get(f"{field}_modality") for field in ("steer", "throttle", "brake")
    )
    valid = (
        steer in ("route", "waypoint")
        and throttle in ("target_speed", "waypoint")
        and brake in ("target_speed", "waypoint")
    )
    if not valid:
        return {"route_xy_m": "UNVERIFIED", "waypoints_xy_m": "UNVERIFIED"}
    return {
        "route_xy_m": "USED" if steer == "route" else "NOT_USED",
        "waypoints_xy_m": "USED"
        if "waypoint" in (steer, throttle, brake)
        else "NOT_USED",
    }


def applied_plan(attempt, anchor, control, prediction):
    if control is None:
        return unavailable("no_unique_control_application_at_world_frame")
    if prediction is None:
        return unavailable("applied_control_prediction_reference_missing")
    reference = control["reference"]
    original_obs = next(
        (
            row
            for row in attempt.journal(OBSERVATIONS)
            if row["observation_id"] == prediction["observation_id"]
        ),
        None,
    )
    generated = next(
        (
            row
            for row in attempt.journal(CONTROLS)
            if row["record_kind"] == "generated"
            and row["control_id"] == control["control_id"]
        ),
        None,
    )
    require(
        original_obs is not None
        and generated is not None
        and prediction_clock(prediction) == source_clock(original_obs)
        and control["applied_provenance"] == "CARLA apply_control returned successfully"
        and reference["prediction_id"] == prediction["prediction_id"]
        and original_obs["monotonic_time_ns"]
        <= prediction["generated_monotonic_time_ns"]
        <= generated["generated_monotonic_time_ns"]
        <= control["applied_monotonic_time_ns"]
        and anchor["monotonic_time_ns"] <= control["applied_monotonic_time_ns"],
        "applied Prediction, Observation and Control order or provenance is unverified",
    )
    fresh = control["prediction_fresh"]
    existed = (
        not fresh
        and prediction["generated_monotonic_time_ns"] <= anchor["monotonic_time_ns"]
    )
    if not fresh:
        require(
            existed,
            "reused Prediction generation follows the application-frame Observation",
        )
    return available(
        {
            "application_phase": "after_observation_and_control_application",
            "prediction_existed_at_observation": existed,
            "prediction_age_us": control["prediction_age_us"],
            "prediction_fresh": fresh,
            "control_id": control["control_id"],
            "applied_command": control["applied"],
            "reference": {
                key: reference[key]
                for key in (
                    "prediction_id",
                    "steer_modality",
                    "throttle_modality",
                    "brake_modality",
                    "provenance",
                )
                if key in reference
            },
            "input_observation": observation_source(attempt, original_obs),
            "prediction": prediction_output(
                attempt, prediction, prediction["prediction_id"]
            ),
            "controller_use_by_output": control_use(reference),
        },
        attempt.reference(
            CONTROLS,
            time=source_clock(control),
            observation_id=anchor["observation_id"],
            control_id=control["control_id"],
            prediction_id=prediction["prediction_id"],
            applied_monotonic_time_ns=control["applied_monotonic_time_ns"],
            generated_monotonic_time_ns=generated["generated_monotonic_time_ns"],
        ),
    )


def controller_reference(applied_plan_record, control):
    if applied_plan_record["state"] != "AVAILABLE":
        return unavailable(applied_plan_record["reason"])
    applied = applied_plan_record["value"]
    if "UNVERIFIED" in applied["controller_use_by_output"].values():
        return unavailable("controller_reference_provenance_or_modalities_unverified")

    source = applied_plan_record["source"]
    reference = control["reference"]
    prediction = applied["prediction"]
    channels = {}
    for name in ("steer", "throttle", "brake"):
        modality = reference[f"{name}_modality"]
        if modality == "target_speed":
            target = reference.get("target_speed_mps")
            if not number(target):
                channels[name] = unavailable(
                    reference.get("target_speed_missing_reason")
                    or "postprocessed_controller_target_speed_unavailable"
                )
                continue
            channels[name] = available(
                {"modality": modality, "target_speed_mps": target, "unit": "m/s"},
                {**source, "field": "reference.target_speed_mps"},
            )
            continue
        field = "route_xy_m" if modality == "route" else "waypoints_xy_m"
        geometry = prediction[field]
        channels[name] = (
            available(
                {
                    "modality": modality,
                    "geometry_pointer": (
                        f"/frame_replay/applied_plan/value/prediction/{field}"
                    ),
                },
                geometry["source"],
            )
            if geometry["state"] == "AVAILABLE"
            else unavailable(geometry["reason"])
        )
    return available(
        {
            "availability_phase": "after_control_application",
            "control_id": applied["control_id"],
            "prediction_id": prediction["prediction_id"],
            "prediction_input_observation": applied["input_observation"],
            "channels": channels,
            "internal_tracker_target": unavailable(
                "controller_internal_target_not_recorded"
            ),
        },
        {**source, "field": "reference"},
    )


def clip_rows(attempt, anchor):
    clips = []
    if anchor["observation_id"] is None:
        return clips
    target = source_clock(anchor)
    for clip in attempt.journal(CLIPS):
        matched = [
            row
            for row in clip["frames"]
            if source_clock(row) == target
            and row["capture"]["observation_id"] == anchor["observation_id"]
        ]
        if matched:
            clips.append({**clip, "frames": matched})
    return clips


def world_actors(attempt, anchor, clips):
    result = same_frame_context(clips, anchor, velocity_fact(anchor), lane_fact(anchor))
    if result["state"] != "OBSERVED":
        return unavailable(result["reason"])
    data = result["value"]
    if (
        data.get("source") != SNAPSHOT_SOURCE
        or data.get("coordinate_frame") != WORLD_FRAME
        or not integer(data.get("ego_actor_id"))
    ):
        return unavailable("same_frame_native_world_actor_provenance_unverified")
    for actor in data["actors"]:
        require(
            vector3(actor["origin_world_m"])
            and (
                actor.get("velocity_world_mps") is None
                or vector3(actor["velocity_world_mps"])
            ),
            "nearby Actor coordinates are malformed",
        )
    actors = [
        {
            key: row.get(key)
            for key in (
                "actor_id",
                "type_id",
                "type_missing_reason",
                "origin_world_m",
                "velocity_world_mps",
            )
        }
        for row in data["actors"]
    ]
    return available(
        {
            "coordinate_frame": WORLD_FRAME,
            "ego_actor_id": data.get("ego_actor_id"),
            "radius_m": data.get("radius_m"),
            "scan_truncated": data.get("scan_truncated"),
            "selection_truncated": data.get("selection_truncated"),
            "actors": actors,
        },
        attempt.reference(
            CLIPS,
            time=source_clock(anchor),
            observation_id=anchor["observation_id"],
            clip_ids=result["clip_ids"],
        ),
    )


def inline_xy(entry):
    if not isinstance(entry, dict) or entry.get("state") != "exact_inline":
        return None
    endianness = {"<f4": "<", ">f4": ">"}.get(entry.get("numpy_dtype"))
    require(
        entry.get("shape") == [1, 2] and endianness is not None,
        "invalid navigation target tensor shape or dtype",
    )
    raw = bytes.fromhex(entry["hex"])
    require(
        len(raw) == 8 and hashlib.sha256(raw).hexdigest() == entry["sha256"],
        "invalid navigation target bytes",
    )
    points = list(struct.unpack(endianness + "ff", raw))
    require(
        all(math.isfinite(value) for value in points),
        "nonfinite navigation target coordinate",
    )
    return points


def model_navigation(attempt, anchor, clips, generated_ids):
    collected = {}
    for clip in clips:
        capture = clip["frames"][0]["capture"]
        prediction = capture.get("generated_prediction_id")
        model = capture["model_input"]
        if (
            prediction not in generated_ids
            or model.get("source") != FORWARD
            or model.get("state") != "observed"
        ):
            continue
        targets = {name: inline_xy(model["fields"].get(name)) for name in NAV_TARGETS}
        if not all(value is not None for value in targets.values()):
            continue
        previous = collected.setdefault(prediction, (targets, []))
        if previous[0] != targets:
            return unavailable("conflicting_same_prediction_navigation_target_bytes")
        previous[1].append(clip["clip_id"])
    if not collected:
        return unavailable(
            "no_exact_forward_navigation_targets_bound_to_generated_prediction"
        )
    return available(
        [
            {
                "prediction_id": prediction,
                "frame": PLAN_FRAME,
                "targets": targets,
                "availability_phase": "before_prediction_forward_after_observation",
                "source": attempt.reference(
                    CLIPS,
                    time=source_clock(anchor),
                    clip_ids=ids,
                    observation_id=anchor["observation_id"],
                    prediction_id=prediction,
                ),
            }
            for prediction, (targets, ids) in collected.items()
        ],
        attempt.reference(
            CLIPS, time=source_clock(anchor), observation_id=anchor["observation_id"]
        ),
    )


def frame_replay(attempt, anchor, clips, schema_version):
    applications = [
        row
        for row in attempt.journal(CONTROLS)
        if row["record_kind"] == "applied"
        and row["world_frame"] == anchor["world_frame"]
    ]
    control = applications[0] if len(applications) == 1 else None
    applied_id = control["prediction_id"] if control else None
    applied, generated = None, []
    for row in attempt.journal(PREDICTIONS):
        if row["prediction_id"] == applied_id:
            applied = row
        if row["world_frame"] == anchor["world_frame"]:
            require(
                row["observation_id"] == anchor["observation_id"]
                and prediction_clock(row) == source_clock(anchor)
                and anchor["monotonic_time_ns"] <= row["generated_monotonic_time_ns"],
                "generated Prediction does not bind to the requested Observation and clock",
            )
            generated.append(row)
    result = applied_plan(attempt, anchor, control, applied)
    proven = applied_id if result["state"] == "AVAILABLE" else None
    outputs = [prediction_output(attempt, row, proven) for row in generated]
    replay = {
        "availability_phase": "after_observation",
        "applied_plan": result,
        "newly_generated_predictions": available(
            outputs,
            attempt.reference(
                PREDICTIONS,
                time=source_clock(anchor),
                observation_id=anchor["observation_id"],
            ),
        )
        if outputs
        else unavailable("no_prediction_generated_from_requested_observation"),
        "model_navigation_targets": model_navigation(
            attempt,
            anchor,
            clips,
            {row["prediction_id"] for row in generated},
        ),
        "predicted_actor": unavailable(
            "no_actor_forecast_with_bound_as_of_source_in_seal"
        ),
    }
    if schema_version >= 2:
        replay["controller_reference"] = controller_reference(result, control)
    return replay


def missing_replay(reason, schema_version):
    fields = [
        "applied_plan",
        "newly_generated_predictions",
        "model_navigation_targets",
        "predicted_actor",
    ]
    if schema_version >= 2:
        fields.append("controller_reference")
    return {
        "availability_phase": "after_observation",
        **{key: unavailable(reason) for key in fields},
    }


def build_trace(
    project,
    attempt,
    *,
    run_id,
    attempt_id,
    frame,
    observation_id,
    view,
    samples,
    route_xml=None,
    schema_version=SCHEMA_VERSIONS[-1],
):
    require(
        run_id == attempt.identity["evaluation_run_id"]
        and attempt_id == attempt.identity["attempt_id"],
        "requested Run or Attempt ID differs from the verified seal",
    )
    require(
        integer(schema_version) and schema_version in SCHEMA_VERSIONS,
        "unsupported planning trace schema version",
    )
    require(
        view in VIEWS
        and integer(frame)
        and integer(samples)
        and 1 <= samples <= SAMPLE_LIMIT,
        "invalid view, World Frame or sample limit",
    )
    future = view == "retrospective-ego"
    require(
        not future or route_xml is None,
        "static Route XML is outside the retrospective Ego view",
    )
    anchor, track = observation_rows(attempt, frame, observation_id, samples, future)
    files = attempt.manifest["files"]
    coordinates = None
    if CAPTURE in files:
        producer, _ = read_json(attempt.path / CAPTURE)
        coordinates = producer["coordinate_frames"]
        coordinate_contract(coordinates)
    usable = anchor is not None and coordinates is not None
    reason = (
        "observations_stream_unavailable"
        if anchor is None
        else "sealed_coordinate_contract_unavailable"
    )
    clock = (
        source_clock(anchor)
        if anchor is not None
        else {
            "world_frame": None,
            "simulation_time_us": None,
            "route_time_us": None,
        }
    )
    report = {
        "schema": f"phase6-planning-trace/v{schema_version}",
        "view": view,
        "source_kind": attempt.source_kind,
        "data_role": "evaluation_only",
        "final_statistics_eligible": False,
        "expert_eligible": False,
        **attempt.identity,
        "input_manifest_sha256": attempt.sha256,
        "source_bundle_schema": attempt.manifest["schema"],
        "attempt_state": attempt.outcome["state"],
        "requested_world_frame": frame,
        "sample_limit": samples,
        "anchor": {
            **clock,
            "monotonic_time_ns": anchor["monotonic_time_ns"] if anchor else None,
            "observation_id": anchor["observation_id"] if anchor else None,
            "state": anchor["observation_state"] if anchor else "unavailable",
            "reason": anchor.get("observation_missing_reason") if anchor else reason,
            "source": observation_source(attempt, anchor) if anchor else None,
        },
        "coordinate_frames": available(coordinates, attempt.reference(CAPTURE))
        if coordinates
        else unavailable(reason),
    }
    if future:
        report["retrospective_ego_track"] = (
            ego_track(attempt, track, future=True) if usable else unavailable(reason)
        )
        attempt.recheck_sources((CAPTURE, OBSERVATIONS))
        return report
    plan, _ = read_json(attempt.path / "run.json")
    route = next(
        row for row in plan["routes"] if row["route"] == attempt.identity["route_id"]
    )
    lane = lane_fact(anchor) if usable else None
    clips = clip_rows(attempt, anchor) if usable else []
    pose = world_pose(anchor) if usable else None
    report["at_observation"] = {
        "official_navigation_route": unavailable(
            "dense_runtime_route_not_recorded_in_producer"
        ),
        "official_route_keypoints": route_keypoints(project, attempt, plan, route_xml),
        "map_context": available(
            {"town": route["town"], "kind": "pinned_run_map"},
            attempt.reference("run.json"),
        ),
        "map_lane_geometry": unavailable("no_verified_map_geometry_in_seal"),
        "lane_at_observation": (
            available(lane["value"], observation_source(attempt, anchor))
            if lane and lane["state"] == "OBSERVED"
            else unavailable(lane["reason"] if lane else reason)
        ),
        "ego_world_pose": available(pose, observation_source(attempt, anchor))
        if pose
        else unavailable(anchor["ego_pose_missing_reason"] if usable else reason),
        "ego_observed_track": ego_track(attempt, track, future=False)
        if usable
        else unavailable(reason),
        "nearby_world_actors": world_actors(attempt, anchor, clips)
        if usable
        else unavailable(reason),
        "actor_model_input": unavailable("no_verified_actor_input_tensor_in_seal"),
        "sensor_alignment": available(
            anchor["sensors"], observation_source(attempt, anchor)
        )
        if anchor
        else unavailable(reason),
        "expert_reference": unavailable(
            "no_independent_expert_reference_bound_to_this_observation"
        ),
    }
    if view == "frame-replay":
        if not usable:
            report["frame_replay"] = missing_replay(reason, schema_version)
        elif anchor["observation_id"] is None:
            report["frame_replay"] = missing_replay(
                "consumed_observation_missing_at_world_frame", schema_version
            )
        else:
            report["frame_replay"] = frame_replay(
                attempt, anchor, clips, schema_version
            )
    attempt.recheck_sources(
        ("run.json", CAPTURE, OBSERVATIONS, PREDICTIONS, CONTROLS, CLIPS)
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--evaluation-run-id", required=True)
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--world-frame", type=int, required=True)
    parser.add_argument("--observation-id")
    parser.add_argument("--view", choices=VIEWS, default="frame-replay")
    parser.add_argument(
        "--schema-version",
        type=int,
        choices=SCHEMA_VERSIONS,
        default=SCHEMA_VERSIONS[-1],
    )
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument("--route-xml", type=Path)
    parser.add_argument("--allow-fixture", action="store_true")
    parser.add_argument("--verify-report", type=Path)
    parser.add_argument("--report-sha256")
    args = parser.parse_args()
    try:
        require(
            (args.verify_report is None) == (args.report_sha256 is None),
            "--verify-report and --report-sha256 must be supplied together",
        )
        attempt = SealedAttempt.open(
            args.project,
            args.bundle,
            args.manifest_sha256,
            allow_fixture=args.allow_fixture,
        )
        require(
            attempt.source_kind
            == (CPU_SOURCE if args.allow_fixture else NATIVE_SOURCE),
            "selected trace mode does not match the sealed source kind",
        )
        result = build_trace(
            args.project,
            attempt,
            run_id=args.evaluation_run_id,
            attempt_id=args.attempt_id,
            frame=args.world_frame,
            observation_id=args.observation_id,
            view=args.view,
            samples=args.samples,
            route_xml=args.route_xml,
            schema_version=args.schema_version,
        )
        raw = diagnostic_bytes(result)
        if args.verify_report is None:
            print(raw.decode(), end="")
            return
        path = project_source(args.project, args.verify_report)
        require(
            not path.is_relative_to(attempt.path),
            "planning trace must be outside the source seal",
        )
        with read_file(path, SMALL_JSON) as (handle, size):
            stored = handle.read(size + 1)
        require(
            hashlib.sha256(stored).hexdigest() == digest(args.report_sha256),
            "planning trace SHA-256 mismatch",
        )
        require(
            stored == raw,
            "planning trace differs from verified seal, view, frame, coordinates or source time",
        )
        print(
            json.dumps(
                {
                    "status": "VERIFIED",
                    "schema": result["schema"],
                    "view": args.view,
                    "input_manifest_sha256": attempt.sha256,
                    "report_sha256": args.report_sha256,
                    **attempt.identity,
                    "world_frame": args.world_frame,
                }
            )
        )
    except (
        ArithmeticError,
        ValueError,
        OSError,
        KeyError,
        ElementTree.ParseError,
    ) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
