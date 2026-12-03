"""Evidence-limited §55 rules for the Phase 6 CPU contract."""

from dataclasses import dataclass
import hashlib
import json
import math

from phase6_diagnostic_geometry import Box, PlanPose, number, xy
from phase6_diagnostic_inputs import (
    CONTROLS,
    OBSERVATIONS,
    PREDICTIONS,
    source_clock,
)
from phase6_export_validation import integer


VERSION = "1.0.0"
STEP_US, WAYPOINTS = 250_000, 8
CONTROLLER = (
    "TransfuserAgent.compute_control prediction argument and selected modalities"
)
SUPPORTED = "SUPPORTED"
NOT_SUPPORTED = "NOT_SUPPORTED"
UNKNOWN = "INSUFFICIENT_EVIDENCE"
NA = "NOT_APPLICABLE"
EVIDENCE_LEVELS = {
    "DIRECT_OBSERVATION",
    "RULE_SUPPORTED",
    "HUMAN_CONFIRMED",
    "AMBIGUOUS",
    "UNKNOWN",
}


def metric(name, value, unit, frame, *sources):
    return {
        "quantity": name,
        "value": value,
        "unit": unit,
        "coordinate_frame": frame,
        "sources": list(sources),
    }


@dataclass(frozen=True)
class Finding:
    status: str
    explanation: str
    sources: tuple


@dataclass
class DiagnosticFrame:
    attempt: object
    event: dict
    selected: dict
    case: object
    request: int
    prediction: dict | None
    plan_observation: dict | None

    @classmethod
    def build(cls, attempt, event, selected, case, request):
        pred = selected.get("prediction")
        if pred is None:
            return cls(attempt, event, selected, case, request, None, None)
        time = source_clock(pred, "generated_")
        time["world_frame"] = pred["world_frame"]
        observed = next(
            (
                row
                for row in attempt.journal(OBSERVATIONS)
                if row["observation_id"] == pred["observation_id"]
            ),
            None,
        )
        return cls(
            attempt,
            event,
            selected,
            case,
            request,
            {
                **pred,
                "clock": time,
            },
            observed,
        )

    @property
    def subject(self):
        return self.event["row"].get("criterion_subject_id")

    @property
    def other(self):
        return self.event["row"].get("actor_id")

    @property
    def observed(self):
        return self.selected.get("observation")

    @property
    def control(self):
        return self.selected.get("control")

    @property
    def reference(self):
        return (self.control or {}).get("reference") or {}

    def sources(self, stream):
        if stream == PREDICTIONS:
            pred = self.prediction
            return self.attempt.reference(
                stream,
                time=pred["clock"],
                actor_id=self.subject,
                prediction_id=pred["prediction_id"],
                observation_id=pred["observation_id"],
            )
        if stream == CONTROLS:
            row = self.control
            return self.attempt.reference(
                stream,
                time=source_clock(row),
                actor_id=self.subject,
                control_id=row["control_id"],
                prediction_id=row["prediction_id"],
                generated_simulation_time_us=row["generated_simulation_time_us"],
                generated_route_time_us=row["generated_route_time_us"],
                generated_monotonic_time_ns=row["generated_monotonic_time_ns"],
                applied_monotonic_time_ns=row["applied_monotonic_time_ns"],
            )
        row = self.observed
        return self.attempt.reference(
            stream,
            time=source_clock(row),
            actor_id=self.subject,
            observation_id=row["observation_id"],
        )

    def facts(self, kind, *, application=False, subject=False):
        if self.case is None or self.prediction is None:
            return []
        pred = self.prediction
        time = source_clock(self.observed) if application else pred["clock"]
        observation = (
            self.observed["observation_id"] if application else pred["observation_id"]
        )
        return [
            (row, source)
            for row, source, bound in self.case.observations(
                kind,
                "APPLICATION" if application else "PREDICTION",
                actor=self.subject if subject else self.other,
                time=time,
                observation=observation,
                prediction=pred["prediction_id"],
            )
            if bound
        ]

    def transform(self):
        facts = self.facts("plan_transform", subject=True)
        if not facts:
            return None, None
        transforms = [(PlanPose.read(row), source) for row, source in facts]
        pose, source = transforms[0]
        return (
            (pose, source)
            if pose and all(pose == other for other, _ in transforms)
            else (None, None)
        )


def rule(
    ctx,
    identifier,
    cause,
    missing,
    *,
    findings=(),
    metrics=(),
    thresholds=(),
    limits=(),
):
    # A matching native time alone does not corroborate an official event.
    if not ctx.event["official_corroborated"]:
        findings, metrics = (), ()
        missing = "official_native_event_corroboration_missing"
    elif ctx.observed is None:
        findings, metrics = (), ()
        missing = ctx.selected["reason"]
    verdicts = {finding.status for finding in findings}
    positive = [
        source for obs in findings if obs.status == SUPPORTED for source in obs.sources
    ]
    opposition = [
        {"observation": obs.explanation, "sources": list(obs.sources)}
        for obs in findings
        if obs.status in (NOT_SUPPORTED, NA)
    ]
    if len(verdicts) > 1:
        status, level, applicable, candidate = UNKNOWN, "AMBIGUOUS", None, "UNKNOWN"
    elif not verdicts:
        status, level, applicable, candidate = (
            UNKNOWN,
            "UNKNOWN",
            None,
            "INSUFFICIENT_EVIDENCE",
        )
    else:
        status = next(iter(verdicts))
        level = "RULE_SUPPORTED" if status == SUPPORTED else "DIRECT_OBSERVATION"
        applicable = status != NA
        candidate = cause if status == SUPPORTED else None
    key = [
        ctx.attempt.sha256,
        ctx.event["row"]["event_id"],
        ctx.request,
        ctx.case.sha256 if ctx.case else None,
        identifier,
        VERSION,
    ]
    sources = [
        *(source for point in metrics for source in point["sources"]),
        *(source for obs in findings for source in obs.sources),
    ]
    times = [source_clock(source) for source in sources]
    times.sort(key=lambda time: time["world_frame"])
    return {
        "diagnostic_id": hashlib.sha256(json.dumps(key).encode()).hexdigest(),
        "rule_id": identifier,
        "rule_version": VERSION,
        "applicable": applicable,
        "evidence_status": status,
        "observed_metrics": list(metrics),
        "thresholds": list(thresholds),
        "relevant_actor_ids": sorted(
            {
                actor
                for actor in (
                    ctx.subject,
                    ctx.other,
                    *(source.get("authority_actor_id") for source in sources),
                )
                if integer(actor)
            }
        ),
        "relevant_time_range": {
            "start": times[0] if times else None,
            "end": times[-1] if times else None,
            "clock_scope": "pre_occurrence_world_frame",
        },
        "supporting_artifacts": positive,
        "candidate_cause": candidate,
        "contradictory_evidence": opposition,
        "explanation": {
            "reason": (
                "conflicting_frame_bound_evidence"
                if len(verdicts) > 1
                else findings[0].explanation
                if findings
                else missing
            ),
            "observations": list(dict.fromkeys(fact.explanation for fact in findings)),
            "unavailable_or_outside_rule": list(limits),
        },
        "confidence_or_evidence_level": level,
    }


def perception(ctx):
    findings, metrics = [], []
    for row, source in ctx.facts("object_visibility_and_class"):
        tag = row.get("camera_tag")
        if (
            not isinstance(tag, str)
            or not tag.startswith("rgb_")
            or ctx.plan_observation is None
        ):
            continue
        camera = ctx.plan_observation["sensors"].get(tag) or {}
        if (
            camera.get("status")
            not in (
                "aligned_frame",
                "reused_sensor_frame",
                "sensor_frame_differs_from_world_frame",
            )
            or type(camera.get("sensor_time_us")) is not int
            or camera["sensor_time_us"] != row.get("sensor_time_us")
            or camera.get("sensor_frame") != row.get("sensor_frame")
        ):
            continue
        camera_ref = ctx.attempt.reference(
            OBSERVATIONS,
            time=source_clock(ctx.plan_observation),
            actor_id=ctx.other,
            observation_id=ctx.prediction["observation_id"],
            camera_tag=tag,
            sensor_frame=camera["sensor_frame"],
            sensor_time_us=camera["sensor_time_us"],
        )
        refs = (source, camera_ref, ctx.sources(PREDICTIONS))
        visible = row.get("visibility")
        if visible not in ("VISIBLE", "NOT_VISIBLE"):
            continue
        metrics.append(
            metric("relevant_actor_camera_visibility", visible, "category", tag, *refs)
        )
        if visible == "NOT_VISIBLE":
            findings.append(Finding(NA, "actor_not_visible_in_consumed_camera", refs))
            continue
        actual, expected = row.get("model_class"), row.get("gt_class")
        if row.get("output_kind") != "CLOSED_LOOP_AUXILIARY" or not all(
            isinstance(value, str) and value for value in (actual, expected)
        ):
            continue
        match = actual == expected
        metrics.append(
            metric("visible_actor_class_match", match, "boolean", tag, *refs)
        )
        findings.append(
            Finding(
                NOT_SUPPORTED if match else SUPPORTED,
                "visible_actor_class_matches"
                if match
                else "visible_actor_closed_loop_class_mismatch",
                refs,
            )
        )
    return rule(
        ctx,
        "perception.visible_actor_class",
        "PERCEPTION_SUSPECTED",
        "matched_visibility_gt_and_closed_loop_auxiliary_output_required",
        findings=findings,
        metrics=metrics,
        limits=(
            "classification_only; matched box, velocity, depth and BEV labels required for further rules",
        ),
    )


def planning(ctx, *, temporal=False):
    key = "waypoints_xy_m" if temporal else "route_xy_m"
    pred = ctx.prediction
    findings, metrics = [], []
    points = pred["planning"].get(key) if pred is not None else None
    valid = (
        isinstance(points, list) and bool(points) and all(xy(point) for point in points)
    )
    valid = valid and (not temporal or len(points) == WAYPOINTS)
    source = ctx.sources(PREDICTIONS) if valid else None
    if valid and temporal:
        distances = [
            math.dist(prev, current) for prev, current in zip([(0, 0), *points], points)
        ]
        metrics.append(
            metric(
                "waypoint_step_displacement", distances, "m", "tfv6_plan_ego", source
            )
        )
        metrics.append(
            metric(
                "waypoint_step_average_speed",
                [dist / (STEP_US / 1e6) for dist in distances],
                "m/s",
                "tfv6_plan_ego",
                source,
            )
        )
    transform, pose_source = ctx.transform()
    modes = [
        ctx.reference.get(f"{part}_modality") for part in ("steer", "throttle", "brake")
    ]
    uses = "waypoint" in modes if temporal else modes[0] == "route"
    if valid and transform is not None:
        footprints = list(transform.footprints(points))
        for row, evidence in ctx.facts("actor_geometry"):
            refs = (evidence, pose_source, source, ctx.sources(CONTROLS))
            motion = row.get("motion")
            applicable_motion = "DYNAMIC" if temporal else "STATIC"
            if motion in ("STATIC", "DYNAMIC") and motion != applicable_motion:
                findings.append(Finding(NA, "actor_motion_outside_rule_scope", refs))
                continue
            if (
                motion != applicable_motion
                or row.get("coordinate_frame") != "carla_world"
            ):
                continue
            if not uses:
                if all(modes) if temporal else modes[0]:
                    findings.append(
                        Finding(NA, "candidate_plan_not_used_by_controller", refs)
                    )
                continue
            if temporal:
                schedule = row.get("as_of_forecast")
                if not isinstance(schedule, list) or len(schedule) != WAYPOINTS:
                    continue
                if not all(
                    isinstance(item, dict) and item.get("offset_us") == STEP_US * index
                    for index, item in enumerate(schedule, 1)
                ):
                    continue
                if row.get("forecast_source") != "PRE_EVENT_AS_OF_PREDICTION":
                    continue
                boxes = [Box.read(item) for item in schedule]
            else:
                boxes = [Box.read(row.get("static_box"))] * len(footprints)
            if any(box is None for box in boxes):
                continue
            samples = [
                (index, ego, actor)
                for index, (ego, actor) in enumerate(zip(footprints, boxes))
                if not temporal
                or ctx.control["applied_simulation_time_us"]
                < pred["clock"]["simulation_time_us"] + (index + 1) * STEP_US
                <= ctx.event["occurred"]["simulation_time_us"]
            ]
            if not samples:
                continue
            overlap = [
                (index + 1) * STEP_US if temporal else index
                for index, ego, actor in samples
                if ego.overlaps(actor)
            ]
            metrics.append(
                metric(
                    "forecast_overlap_offsets"
                    if temporal
                    else "static_overlap_plan_indices",
                    overlap,
                    "us_from_prediction" if temporal else "index_zero_based",
                    "carla_world",
                    *refs,
                )
            )
            findings.append(
                Finding(
                    SUPPORTED if overlap else NOT_SUPPORTED,
                    "oriented_footprints_overlap"
                    if overlap
                    else "no_overlap_at_evaluated_samples",
                    refs,
                )
            )
    return rule(
        ctx,
        "temporal.dynamic_footprint_forecast"
        if temporal
        else "spatial.static_footprint_intersection",
        "TEMPORAL_PLANNING_SUSPECTED" if temporal else "SPATIAL_PLANNING_SUSPECTED",
        "same_reference_pose_footprints_and_as_of_forecast_required"
        if temporal
        else "applied_route_pose_and_static_actor_geometry_required",
        findings=findings,
        metrics=metrics,
        thresholds=(
            {
                "parameter": "waypoint_count",
                "value": WAYPOINTS,
                "unit": "samples",
                "basis": "§51",
            },
            {
                "parameter": "waypoint_interval",
                "value": STEP_US,
                "unit": "us",
                "basis": "§51",
            },
        )
        if temporal
        else (),
        limits=(
            "sampled footprints only; dynamics bounds and continuous sweep require additional evidence"
            if temporal
            else "sampled footprints only; no map boundary or between-sample clearance inference",
        ),
    )


def speed(ctx, measurements):
    metrics = [
        metric(row["quantity"], row["value"], row["unit"], "scalar", row["source"])
        for row in measurements
        if row["quantity"]
        in {
            "ego_snapshot_speed",
            "actual_controller_target_speed",
            "applied_prediction_raw_target_speed",
            "applied_brake",
            "related_actor_snapshot_speed",
            "related_actor_snapshot_distance",
        }
    ]
    findings = []
    target = ctx.reference.get("target_speed_mps")
    for row, source in ctx.facts("right_of_way", application=True):
        authority = row.get("authority_actor_id")
        if row.get("basis") not in ("ACTIVE_PEDESTRIAN_YIELD", "CONTROLLING_RED") or (
            row.get("authority_matches_route") is not True or not integer(authority)
        ):
            continue
        source = {**source, "authority_actor_id": authority}
        decision = row.get("decision")
        if decision == "PROCEED" and row.get("zone_relation") == "CLEARED_EGO_PATH":
            findings.append(Finding(NA, "stop_obligation_absent_at_frame", (source,)))
        elif (
            decision == "HOLD"
            and row.get("hold_phase") == "AT_REQUIRED_STOP"
            and row.get("zone_relation") == "CONFLICTS_EGO_PATH"
            and number(target)
            and target >= 0
            and all(
                ctx.reference.get(f"{part}_modality") == "target_speed"
                for part in ("throttle", "brake")
            )
        ):
            findings.append(
                Finding(
                    SUPPORTED if target > 0 else NOT_SUPPORTED,
                    "positive_applied_target_during_verified_hold"
                    if target > 0
                    else "zero_applied_target_consistent_with_verified_yield_or_signal",
                    (source, ctx.sources(CONTROLS), ctx.sources(PREDICTIONS)),
                )
            )
    return rule(
        ctx,
        "speed.target_during_required_hold",
        "SPEED_PLANNING_SUSPECTED",
        "actual_target_speed_and_independent_hold_requirement_needed",
        findings=findings,
        metrics=metrics,
        thresholds=(
            {
                "parameter": "hold_target",
                "value": 0,
                "unit": "m/s",
                "basis": "verified mandatory hold and pinned zero-speed target",
            },
        ),
        limits=(
            "speed logits, actor headway/TTC and a linked deceleration history need source evidence",
        ),
    )


def control(ctx):
    findings, metrics = [], []
    if ctx.prediction is not None:
        row = ctx.control
        applied = row.get("applied") or {}
        reference = ctx.reference
        source = ctx.sources(CONTROLS)
        for field in ("steer", "throttle", "brake"):
            value = applied.get(field)
            if number(value):
                metrics.append(
                    metric(f"applied_{field}", value, "normalized", "actuator", source)
                )
        steer = applied.get("steer")
        if number(steer) and abs(steer) <= 1:
            metrics.append(
                metric(
                    "steer_at_normalized_limit",
                    abs(steer) == 1,
                    "boolean",
                    "actuator",
                    source,
                )
            )
        transform, pose_source = ctx.transform()
        mode = reference.get("steer_modality")
        path_key = (
            "route_xy_m"
            if mode == "route"
            else "waypoints_xy_m"
            if mode == "waypoint"
            else None
        )
        points = ctx.prediction["planning"].get(path_key)
        ego = ctx.observed.get("ego_pose") or {}
        if (
            transform
            and isinstance(points, list)
            and len(points) >= 2
            and all(xy(point) for point in points)
            and ego
        ):
            errors = transform.tracking_error(
                points, ego["actor_origin_xyz_m"][:2], ego["pitch_yaw_roll_deg"][1]
            )
            if errors is not None:
                refs = (
                    pose_source,
                    ctx.sources(OBSERVATIONS),
                    ctx.sources(PREDICTIONS),
                    source,
                )
                for name, value, unit in zip(
                    ("cross_track_error", "heading_error"), errors, ("m", "deg")
                ):
                    metrics.append(
                        metric(name, value, unit, "carla_world_tracking_path", *refs)
                    )
        speed = (ctx.observed.get("ego_pose") or {}).get("snapshot_velocity") or {}
        target = reference.get("target_speed_mps")
        vector = speed.get("xyz_mps")
        yaw_pitch = (ctx.observed.get("ego_pose") or {}).get("pitch_yaw_roll_deg")
        if (
            vector is not None
            and yaw_pitch is not None
            and number(target)
            and all(
                reference.get(f"{part}_modality") == "target_speed"
                for part in ("throttle", "brake")
            )
        ):
            pitch, yaw, _ = map(math.radians, yaw_pitch)
            forward = (
                math.cos(pitch) * math.cos(yaw),
                math.cos(pitch) * math.sin(yaw),
                math.sin(pitch),
            )
            signed_speed = math.fsum(x * y for x, y in zip(vector, forward))
            metrics.append(
                metric(
                    "longitudinal_speed_minus_applied_target",
                    signed_speed - target,
                    "m/s",
                    "carla_ego_actor_forward",
                    ctx.sources(OBSERVATIONS),
                    source,
                )
            )
        brake, throttle = (applied.get(key) for key in ("brake", "throttle"))
        generated = next(
            (
                item
                for item in ctx.attempt.journal(CONTROLS)
                if item["record_kind"] == "generated"
                and item["control_id"] == row["control_id"]
            ),
            None,
        )
        if (
            reference.get("provenance") == CONTROLLER
            and generated is not None
            and generated.get("generated") == applied
            and all(number(value) and 0 <= value <= 1 for value in (brake, throttle))
        ):
            expected = brake > 0
            generated_clock = source_clock(generated, "generated_")
            generated_clock["world_frame"] = generated["world_frame"]
            generated_ref = ctx.attempt.reference(
                CONTROLS,
                time=generated_clock,
                actor_id=ctx.subject,
                control_id=row["control_id"],
                prediction_id=row["prediction_id"],
                record_kind="generated",
            )
            findings.append(
                Finding(
                    SUPPORTED
                    if expected and throttle > 0
                    else NOT_SUPPORTED
                    if expected
                    else NA,
                    "brake_throttle_interlock_violated"
                    if expected and throttle > 0
                    else "brake_throttle_interlock_satisfied"
                    if expected
                    else "interlock_inactive_without_brake",
                    (source, generated_ref, ctx.sources(PREDICTIONS)),
                )
            )
    return rule(
        ctx,
        "control.brake_throttle_interlock",
        "CONTROL_SUSPECTED",
        "pinned_controller_reference_and_matching_generated_applied_command_required",
        findings=findings,
        metrics=metrics,
        thresholds=(
            {
                "parameter": "throttle_with_positive_brake",
                "value": 0,
                "unit": "normalized",
                "basis": "pinned LEAD TransfuserAgent._build_agent_prediction",
            },
        ),
        limits=("brake response delay requires a command-linked response series",),
    )


def navigation(ctx):
    findings, metrics = [], []
    for row, evidence in ctx.facts("navigation_context", subject=True):
        if row.get("legitimate_yield_or_detour") is True:
            findings.append(
                Finding(NA, "verified_yield_or_detour_excludes_turn_check", (evidence,))
            )
            continue
        transform, pose_source = ctx.transform()
        points = ctx.prediction["planning"].get("route_xy_m")
        if (
            row.get("legitimate_yield_or_detour") is not False
            or row.get("coordinate_frame") != "carla_world"
            or not all(
                xy(row.get(name))
                for name in ("previous_target", "target", "next_target")
            )
            or not isinstance(row.get("global_route_part"), str)
            or not row["global_route_part"]
            or transform is None
            or not isinstance(points, list)
            or not points
            or not xy(points[-1])
            or ctx.reference.get("steer_modality") != "route"
        ):
            continue
        branches, required = row.get("branch_areas"), row.get("required_maneuver")
        if (
            not isinstance(branches, dict)
            or not isinstance(required, str)
            or required not in branches
        ):
            continue
        endpoint = transform.world(points[-1])
        categories = {
            direction
            for direction, raw in branches.items()
            if (box := Box.read(raw)) is not None
            and box.overlaps(Box(endpoint, (0.0, 0.0), 0.0))
        }
        if len(categories) != 1:
            continue
        observed = next(iter(categories))
        refs = (evidence, pose_source, ctx.sources(PREDICTIONS), ctx.sources(CONTROLS))
        metrics.append(
            metric(
                "global_maneuver_vs_applied_spatial_branch",
                {"required": required, "observed": observed},
                "category",
                "carla_world",
                *refs,
            )
        )
        findings.append(
            Finding(
                NOT_SUPPORTED if observed == required else SUPPORTED,
                "applied_spatial_branch_matches_maneuver"
                if observed == required
                else "applied_spatial_branch_conflicts_with_required_maneuver",
                refs,
            )
        )
    return rule(
        ctx,
        "navigation.applied_route_branch",
        "NAVIGATION_INTENT_SUSPECTED",
        "time_aligned_active_targets_global_route_and_unambiguous_applied_branch_required",
        findings=findings,
        metrics=metrics,
    )


def observation_integrity(ctx):
    measured = ctx.plan_observation
    findings, metrics = [], []
    if measured is not None:
        source = ctx.attempt.reference(
            OBSERVATIONS,
            time=source_clock(measured),
            actor_id=ctx.subject,
            observation_id=measured["observation_id"],
            prediction_id=ctx.prediction["prediction_id"],
        )
        cameras = {
            tag: {
                key: fact.get(key)
                for key in ("status", "sensor_frame", "sensor_time_us")
            }
            for tag, fact in measured["sensors"].items()
            if tag.startswith("rgb_") and fact["sensor_frame"] is not None
        }
        metrics.append(
            metric(
                "consumed_camera_clock_pairs", cameras, "frame_and_us", "camera", source
            )
        )
        if any(
            fact["status"] == "frame_timestamp_mismatch" for fact in cameras.values()
        ):
            findings.append(
                Finding(
                    SUPPORTED, "consumed_camera_frame_timestamp_mismatch", (source,)
                )
            )
        elif cameras and all(
            fact["status"] == "aligned_frame" and fact["sensor_time_us"] is not None
            for fact in cameras.values()
        ):
            findings.append(
                Finding(NOT_SUPPORTED, "consumed_camera_pairs_aligned", (source,))
            )
    return rule(
        ctx,
        "observation.applied_plan_camera_clock",
        "OBSERVATION_OR_SYSTEM_ERROR",
        "consumed_camera_frame_and_sensor_time_required",
        findings=findings,
        metrics=metrics,
    )


def evaluate_rules(ctx, measurements):
    return [
        perception(ctx),
        planning(ctx),
        planning(ctx, temporal=True),
        speed(ctx, measurements),
        control(ctx),
        navigation(ctx),
        observation_integrity(ctx),
    ]
