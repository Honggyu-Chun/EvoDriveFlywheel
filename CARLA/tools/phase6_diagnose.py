"""Write or verify a Phase 6 §55 derivative from a sealed evaluation Attempt."""

import argparse
import json
from pathlib import Path

from phase6_diagnostic_case import COMPARISONS, SyntheticCase
from phase6_diagnostic_inputs import (
    CONTROLS,
    CPU_RULES,
    CPU_SOURCE,
    EVENTS,
    NATIVE_RULES,
    NATIVE_SOURCE,
    OBSERVATIONS,
    OUTCOME,
    PREDICTIONS,
    SealedAttempt,
    causal_frame,
    causal_measurements,
    official_event,
    publish_trace,
    source_clock,
    unapplied_prediction_counterexample,
    verify_report,
)
from phase6_diagnostic_native import actor_measurements, sealed_actor_context
from phase6_diagnostic_rules import DiagnosticFrame, SUPPORTED, VERSION, evaluate_rules
from phase6_export import OFFICIAL, read_json
from phase6_export_tiers import CLIPS
from phase6_export_validation import require
from probe.phase6_records import ROUTE_TIMEOUT_TYPE


OBSERVED_TYPES = {
    "COLLISION_STATIC": "Collision",
    "COLLISION_VEHICLE": "Collision",
    "COLLISION_PEDESTRIAN": "Collision",
    "TRAFFIC_LIGHT_INFRACTION": "Traffic Violation",
    "STOP_INFRACTION": "Traffic Violation",
    "OUTSIDE_ROUTE_LANES_INFRACTION": "Traffic Violation",
    "ROUTE_DEVIATION": "Route Deviation",
    "SCENARIO_TIMEOUT": "Scenario Timeout",
    ROUTE_TIMEOUT_TYPE: "Route Timeout",
    "YIELD_TO_EMERGENCY_VEHICLE": "Failure to Yield",
    "VEHICLE_BLOCKED": "Failure to Progress",
}


def chronology(ctx, actor_context=None):
    observation = ctx.plan_observation
    observed = None
    if observation is not None:
        observed = ctx.attempt.reference(
            OBSERVATIONS,
            time=source_clock(observation),
            actor_id=ctx.subject,
            observation_id=observation["observation_id"],
        )
    external = [
        source
        for kind in ("actor_geometry", "object_visibility_and_class")
        for _, source in ctx.facts(kind)
    ] + [source for _, source in ctx.facts("right_of_way", application=True)]
    if actor_context is not None and actor_context["source"] is not None:
        external.append(actor_context["source"])
    phases = (
        ("external_situation", external, "native_external_onset_not_established"),
        (
            "learner_observation",
            observed,
            "actual_prediction_input_observation_unavailable",
        ),
        (
            "applied_prediction_generated",
            ctx.sources(PREDICTIONS) if ctx.prediction else None,
            "no_valid_applied_prediction_reference",
        ),
        (
            "controller_judgment_and_application",
            ctx.sources(CONTROLS) if ctx.control else None,
            "no_unique_control_application",
        ),
        (
            "actual_vehicle_response",
            None,
            "no_command_linked_pre_event_response_series",
        ),
        ("risk_formation", None, "actual_pre_event_risk_onset_not_established"),
        (
            "official_occurrence",
            ctx.event["occurred"],
            "native_occurrence_clock_unavailable",
        ),
    )
    return {
        "stages": [
            {
                "stage": name,
                "observation": value or None,
                "reason": (
                    "time_bound_samples_external_onset_unverified"
                    if name == "external_situation" and value
                    else None
                    if value
                    else absent
                ),
            }
            for name, value, absent in phases
        ],
        "official_first_seen": ctx.event["first_seen"],
        "causal_input_cutoff": "strictly_before_native_occurrence",
        "applied_prediction_age_us": ctx.control["prediction_age_us"]
        if ctx.prediction
        else None,
        "unused_same_frame_prediction": unapplied_prediction_counterexample(
            ctx.attempt, ctx.event, ctx.selected
        ),
    }


def diagnose(attempt, event_id, world_frame, *, case=None):
    if case is not None:
        attempt.check_fixture_diagnosis()
        require(
            isinstance(case, SyntheticCase)
            and case.input_sha256 == attempt.sha256
            and case.event_id == event_id,
            "CPU case cannot be reused across a sealed Attempt or Event",
        )
    event = official_event(attempt, event_id)
    selected = causal_frame(attempt, event, world_frame)
    ctx = DiagnosticFrame.build(attempt, event, selected, case, world_frame)
    measurements = causal_measurements(attempt, event, selected)
    native = attempt.source_kind == NATIVE_SOURCE
    actor_context = sealed_actor_context(ctx) if native else None
    if actor_context is not None:
        measurements += actor_measurements(actor_context)
    rules = evaluate_rules(ctx, measurements)
    observed_type = OBSERVED_TYPES.get(event["row"]["event_type"])
    comparisons = case.comparison_refs(attempt, event, ctx.prediction) if case else []
    available_types = {row["kind"] for row in comparisons}
    comparisons.extend(
        {
            "kind": kind,
            "status": "UNAVAILABLE",
            "reason": "comparison_source_not_supplied",
            "reference_identity": None,
            "reference": None,
            "bound_learner_observation": None,
            "used_for_causal_rules": False,
            "data_role": "evaluation_only",
        }
        for kind in COMPARISONS
        if kind not in available_types
    )
    candidates = sorted(
        {
            rule["candidate_cause"]
            for rule in rules
            if rule["evidence_status"] == SUPPORTED
        }
    )
    plan, _ = read_json(attempt.path / "run.json")
    route = next(
        row for row in plan["routes"] if row["route"] == attempt.identity["route_id"]
    )
    context = {
        "criterion_subject_id": ctx.subject,
        "relevant_other_actor_id": ctx.other,
        "planned_route": {
            "town": route["town"],
            "scenario": route["scenario"],
            "source": attempt.reference("run.json", route_id=route["route"]),
        },
        "lane": next(
            (
                metric
                for metric in measurements
                if metric["quantity"] == "ego_driving_waypoint"
            ),
            None,
        ),
        "weather": None,
        "observed_scenario_family": None,
        "required_behavior_samples": [
            {
                "basis": row.get("basis"),
                "decision": row.get("decision"),
                "authority_actor_id": row.get("authority_actor_id"),
                "source": source,
            }
            for row, source in ctx.facts("right_of_way", application=True)
            if row.get("authority_matches_route") is True
        ],
        "context_missing_reasons": {
            "weather": "no_time_aligned_weather_record",
            "observed_scenario_family": "event_does_not_establish_matching_active_scenario_family",
        },
    }
    report = {
        "schema": NATIVE_RULES if native else CPU_RULES,
        "data_role": "evaluation_only",
        "source_kind": attempt.source_kind,
        **attempt.identity,
        "input_manifest_sha256": attempt.sha256,
        "case_sha256": case.sha256 if case else None,
        "event_id": event_id,
        "requested_world_frame": world_frame,
        "rule_set_version": VERSION,
        "context": context,
        "observed_failure": {
            "category": observed_type if event["official_corroborated"] else None,
            "native_type": event["row"]["event_type"],
            "criterion": event["row"]["criterion"],
            "native_actor_id": ctx.other,
            "official_corroborated": event["official_corroborated"],
            "native_event": event["native_event"],
            "official_evaluator": event["official_file"],
        },
        "diagnostic_evidence": chronology(ctx, actor_context),
        "root_cause_candidates": candidates,
        "diagnostics": rules,
        "comparisons": comparisons,
        "statistics_exclusion": attempt.research_exclusion(),
    }
    if native:
        context["native_related_actor"] = actor_context
        report["observed_failure"].update(
            original_event_key=event["row"]["original_event_key"],
            native_event_id=event["row"].get("native_event_id"),
        )
        report["diagnostic_evidence"]["causal_input_reason"] = selected["reason"]
        report["derivation"] = {
            "kind": "evaluation_only_event_diagnosis",
            "input_bundle_type": attempt.manifest["bundle_type"],
            "input_bundle_schema": attempt.manifest["schema"],
            "final_statistics_eligible": False,
            "expert_eligible": False,
        }
        attempt.recheck_sources(
            (
                "run.json",
                "attempt.json",
                OUTCOME,
                OFFICIAL,
                EVENTS,
                OBSERVATIONS,
                PREDICTIONS,
                CONTROLS,
                CLIPS,
            )
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--world-frame", type=int, required=True)
    destination = parser.add_mutually_exclusive_group(required=True)
    destination.add_argument("--output-dir", type=Path)
    destination.add_argument("--verify-report", type=Path)
    parser.add_argument("--report-sha256")
    parser.add_argument("--allow-fixture", action="store_true")
    parser.add_argument("--cpu-case", type=Path)
    parser.add_argument("--cpu-case-sha256")
    args = parser.parse_args()
    if (args.cpu_case is None) != (args.cpu_case_sha256 is None):
        parser.error("--cpu-case and --cpu-case-sha256 must be supplied together")
    if args.cpu_case is not None and not args.allow_fixture:
        parser.error("--cpu-case is only available with --allow-fixture")
    if (args.verify_report is None) != (args.report_sha256 is None):
        parser.error("--verify-report and --report-sha256 must be supplied together")
    try:
        attempt = SealedAttempt.open(
            args.project,
            args.bundle,
            args.manifest_sha256,
            allow_fixture=args.allow_fixture,
        )
        require(
            attempt.source_kind
            == (CPU_SOURCE if args.allow_fixture else NATIVE_SOURCE),
            "selected diagnostic mode does not match the sealed source kind",
        )
        case = (
            SyntheticCase.open(
                args.project,
                args.cpu_case,
                args.cpu_case_sha256,
                attempt,
                args.event_id,
            )
            if args.cpu_case is not None
            else None
        )
        report = diagnose(attempt, args.event_id, args.world_frame, case=case)
        if args.verify_report:
            verify_report(
                args.project, attempt, args.verify_report, args.report_sha256, report
            )
            print(
                json.dumps(
                    {
                        "status": "VERIFIED",
                        "schema": report["schema"],
                        "source_kind": attempt.source_kind,
                        **attempt.identity,
                        "input_manifest_sha256": attempt.sha256,
                        "report_sha256": args.report_sha256,
                        "event_id": args.event_id,
                        "world_frame": args.world_frame,
                    }
                )
            )
        else:
            print(publish_trace(args.project, attempt, args.output_dir, report))
    except (ArithmeticError, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
