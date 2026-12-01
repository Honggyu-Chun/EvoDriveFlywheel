"""Assertions for the §55 contract using explicitly synthetic sealed evidence."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_phase6_diagnostic_inputs import EVENT_ID, ROOT, diagnostic_fixture
from phase6_diagnostic_case import CASE_SCHEMA, COMPARISONS, SyntheticCase
from phase6_diagnostic_inputs import (
    SealedAttempt,
    causal_frame,
    official_event,
    publish_trace,
)
from phase6_diagnose import diagnose
from phase6_diagnostic_rules import EVIDENCE_LEVELS
from phase6_export import inspect


FIELDS = {
    "diagnostic_id",
    "rule_id",
    "rule_version",
    "applicable",
    "evidence_status",
    "observed_metrics",
    "thresholds",
    "relevant_actor_ids",
    "relevant_time_range",
    "supporting_artifacts",
    "candidate_cause",
    "contradictory_evidence",
    "explanation",
    "confidence_or_evidence_level",
}


def box(center, extent=(0.1, 0.1), heading=0):
    return {"center": list(center), "half_extent": list(extent), "yaw_deg": heading}


def anchor(kind, *, tick=50_000, application=False, actor=42, **data):
    elapsed = tick * (2 if application else 1)
    frame = 102 if application else 101
    return {
        "kind": kind,
        "anchor": "APPLICATION" if application else "PREDICTION",
        "actor_id": actor,
        "world_frame": frame,
        "simulation_time_us": 5_000_000 + elapsed,
        "route_time_us": elapsed,
        "observation_id": f"obs:{frame}",
        "prediction_id": "pred:3",
        **data,
    }


def transform(tick=50_000, **overrides):
    return anchor(
        "plan_transform",
        tick=tick,
        actor=1,
        **{
            "from_frame": "tfv6_plan_ego",
            "to_frame": "carla_world",
            "origin_world_xy_m": [10, 10],
            "yaw_deg": 90,
            "ego_half_extent_m": [0.30, 0.08],
            "ego_bbox_offset_m": [0, 0],
            **overrides,
        },
    )


def perception(**overrides):
    return anchor(
        "object_visibility_and_class",
        **{
            "camera_tag": "rgb_2",
            "sensor_frame": 101,
            "sensor_time_us": 5_050_000,
            "visibility": "VISIBLE",
            "output_kind": "CLOSED_LOOP_AUXILIARY",
            "model_class": "cyclist",
            "gt_class": "car",
            **overrides,
        },
    )


def hold(**overrides):
    return anchor(
        "right_of_way",
        application=True,
        **{
            "basis": "ACTIVE_PEDESTRIAN_YIELD",
            "decision": "HOLD",
            "zone_relation": "CONFLICTS_EGO_PATH",
            "authority_matches_route": True,
            "authority_actor_id": 77,
            "hold_phase": "AT_REQUIRED_STOP",
            **overrides,
        },
    )


def maneuvers(**overrides):
    return anchor(
        "navigation_context",
        actor=1,
        **{
            "legitimate_yield_or_detour": False,
            "coordinate_frame": "carla_world",
            "previous_target": [10, 9],
            "target": [10, 10],
            "next_target": [12, 10],
            "global_route_part": "synthetic-map-junction-1",
            "required_maneuver": "right",
            "branch_areas": {"straight": box((10, 12)), "right": box((12, 10))},
            **overrides,
        },
    )


def write_case(project, attempt, facts=(), comparisons=(), name="case.json"):
    path = project / name
    data = json.dumps(
        {
            "schema": CASE_SCHEMA,
            "source_kind": "cpu_contract_fixture",
            "input_manifest_sha256": attempt.sha256,
            "identity": attempt.identity,
            "event_id": EVENT_ID,
            "facts": list(facts),
            "comparisons": list(comparisons),
        },
        sort_keys=True,
    ).encode()
    path.write_bytes(data)
    return path, hashlib.sha256(data).hexdigest()


def get_rule(report, prefix):
    return next(
        rule
        for rule in report["diagnostics"]
        if rule["rule_id"].startswith(prefix + ".")
    )


class DiagnosticRuleTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(ROOT, ROOT.resolve())
        area = TemporaryDirectory(dir=ROOT)
        self.addCleanup(area.cleanup)
        self.project = Path(area.name)

    def fixture(self, *, settings=None, **options):
        item = diagnostic_fixture(self.project, rule_inputs=settings or {}, **options)
        return SealedAttempt.open(
            self.project,
            Path(item["path"]),
            item["manifest_sha256"],
            allow_fixture=True,
        )

    def case(self, attempt, facts=(), comparisons=(), name="case.json"):
        path, sha = write_case(self.project, attempt, facts, comparisons, name=name)
        return SyntheticCase.open(self.project, path, sha, attempt, EVENT_ID)

    def test_all_fourteen_source_fields_and_phase56_clocks(self):
        attempt = self.fixture()
        report = diagnose(attempt, EVENT_ID, 102)
        self.assertEqual(len(report["diagnostics"]), 7)
        self.assertEqual(len(FIELDS), 14)
        self.assertEqual(
            EVIDENCE_LEVELS,
            {
                "DIRECT_OBSERVATION",
                "RULE_SUPPORTED",
                "HUMAN_CONFIRMED",
                "AMBIGUOUS",
                "UNKNOWN",
            },
        )
        for result in report["diagnostics"]:
            self.assertEqual(set(result), FIELDS)
            self.assertEqual(len(result["diagnostic_id"]), 64)
            self.assertIn(result["confidence_or_evidence_level"], EVIDENCE_LEVELS)
        for prefix in ("perception", "spatial", "temporal", "speed", "navigation"):
            item = get_rule(report, prefix)
            self.assertEqual(item["evidence_status"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(item["confidence_or_evidence_level"], "UNKNOWN")
        self.assertEqual(report["observed_failure"]["category"], "Collision")
        chrono = report["diagnostic_evidence"]
        self.assertEqual(chrono["official_first_seen"]["world_frame"], 105)
        self.assertEqual(chrono["stages"][-1]["observation"]["world_frame"], 103)
        self.assertEqual(chrono["stages"][2]["observation"]["world_frame"], 101)
        self.assertEqual(chrono["stages"][3]["observation"]["world_frame"], 102)
        self.assertEqual(chrono["applied_prediction_age_us"], 50_000)
        self.assertIsNone(chrono["stages"][4]["observation"])
        self.assertEqual(report["root_cause_candidates"], [])

    def test_multiple_candidates_and_static_box_posed_in_world_with_sources(self):
        attempt = self.fixture()
        static = anchor(
            "actor_geometry",
            motion="STATIC",
            coordinate_frame="carla_world",
            static_box=box((10, 12.22)),
        )
        case = self.case(
            attempt,
            [
                transform(),
                static,
                perception(),
                hold(basis="CONTROLLING_RED"),
                maneuvers(),
            ],
        )
        report = diagnose(attempt, EVENT_ID, 102, case=case)
        self.assertSetEqual(
            set(report["root_cause_candidates"]),
            {
                "PERCEPTION_SUSPECTED",
                "SPATIAL_PLANNING_SUSPECTED",
                "SPEED_PLANNING_SUSPECTED",
                "NAVIGATION_INTENT_SUSPECTED",
            },
        )
        spatial = get_rule(report, "spatial")
        self.assertEqual(spatial["observed_metrics"][0]["value"], [1])
        self.assertEqual(spatial["confidence_or_evidence_level"], "RULE_SUPPORTED")
        self.assertEqual(spatial["relevant_actor_ids"], [1, 42])
        self.assertEqual(spatial["relevant_time_range"]["start"]["world_frame"], 101)
        for source in spatial["supporting_artifacts"]:
            self.assertTrue(source["file_sha256"])
            self.assertIn(source["actor_id"], (1, 42))
        self.assertEqual(
            get_rule(report, "temporal")["evidence_status"], "NOT_APPLICABLE"
        )

    def test_world_transform_and_actor_mismatch_stay_unknown(self):
        attempt = self.fixture()
        static = anchor(
            "actor_geometry",
            motion="STATIC",
            coordinate_frame="carla_world",
            static_box=box((10, 12)),
            actor=999,
        )
        case = self.case(
            attempt,
            [
                transform(to_frame="wrong_axes"),
                static,
                perception(sensor_frame=102),
                hold(actor=999),
            ],
        )
        report = diagnose(attempt, EVENT_ID, 102, case=case)
        for prefix in ("perception", "spatial", "speed"):
            self.assertEqual(
                get_rule(report, prefix)["evidence_status"], "INSUFFICIENT_EVIDENCE"
            )

    def test_dynamic_asof_waypoints_with_fixed_spacing_are_distinct_from_route(self):
        tick = 200_000
        attempt = self.fixture(
            settings={
                "tick_us": tick,
                "reference": {"throttle_modality": "waypoint"},
            }
        )
        schedule = [
            box((10, 10.25) if index == 1 else (80, 80))
            | {"offset_us": index * 250_000}
            for index in range(1, 9)
        ]
        dynamic = anchor(
            "actor_geometry",
            tick=tick,
            motion="DYNAMIC",
            coordinate_frame="carla_world",
            as_of_forecast=schedule,
            forecast_source="PRE_EVENT_AS_OF_PREDICTION",
        )
        case = self.case(attempt, [transform(tick), dynamic])
        report = diagnose(attempt, EVENT_ID, 102, case=case)
        temporal = get_rule(report, "temporal")
        self.assertEqual(temporal["evidence_status"], "SUPPORTED")
        values = {item["quantity"]: item for item in temporal["observed_metrics"]}
        self.assertEqual(values["waypoint_step_average_speed"]["value"], [1.0] * 8)
        self.assertEqual(values["forecast_overlap_offsets"]["value"], [250_000])
        self.assertEqual(
            get_rule(report, "spatial")["evidence_status"], "NOT_APPLICABLE"
        )
        retrospective = self.case(
            attempt,
            [transform(tick), {**dynamic, "forecast_source": "LEARNER_FUTURE_ACTUAL"}],
            name="retrospective.json",
        )
        result = get_rule(
            diagnose(attempt, EVENT_ID, 102, case=retrospective), "temporal"
        )
        self.assertEqual(result["evidence_status"], "INSUFFICIENT_EVIDENCE")

    def test_normal_pedestrian_yield_no_speed_or_navigation_blame(self):
        attempt = self.fixture(
            settings={
                "reference": {"target_speed_mps": 0.0},
                "command": {"brake": 0.4},
            }
        )
        case = self.case(attempt, [hold(), maneuvers(legitimate_yield_or_detour=True)])
        report = diagnose(attempt, EVENT_ID, 102, case=case)
        speed = get_rule(report, "speed")
        self.assertEqual(speed["evidence_status"], "NOT_SUPPORTED")
        self.assertEqual(speed["confidence_or_evidence_level"], "DIRECT_OBSERVATION")
        self.assertTrue(speed["contradictory_evidence"][0]["sources"])
        self.assertEqual(
            get_rule(report, "navigation")["evidence_status"], "NOT_APPLICABLE"
        )
        self.assertEqual(
            get_rule(report, "control")["evidence_status"], "NOT_SUPPORTED"
        )
        self.assertEqual(report["root_cause_candidates"], [])

    def test_contradictory_frame_bound_observations_are_retained(self):
        attempt = self.fixture()
        case = self.case(attempt, [perception(), perception(model_class="car")])
        item = get_rule(diagnose(attempt, EVENT_ID, 102, case=case), "perception")
        self.assertEqual(item["evidence_status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(item["confidence_or_evidence_level"], "AMBIGUOUS")
        self.assertEqual(item["candidate_cause"], "UNKNOWN")
        self.assertTrue(item["supporting_artifacts"])
        self.assertTrue(item["contradictory_evidence"])

    def test_perception_offline_or_invisible_cannot_support_closed_loop_candidate(self):
        attempt = self.fixture()
        for label, row, expected in (
            (
                "offline",
                perception(output_kind="OFFLINE_INFERENCE"),
                "INSUFFICIENT_EVIDENCE",
            ),
            ("invisible", perception(visibility="NOT_VISIBLE"), "NOT_APPLICABLE"),
        ):
            with self.subTest(label=label):
                case = self.case(attempt, [row], name=f"{label}.json")
                item = get_rule(
                    diagnose(attempt, EVENT_ID, 102, case=case), "perception"
                )
                self.assertEqual(item["evidence_status"], expected)

    def test_exact_control_interlock_and_actual_consumed_camera_fault(self):
        attempt = self.fixture(
            settings={
                "command": {"brake": 0.3, "throttle": 0.2},
                "bad_camera_at": 101,
            }
        )
        report = diagnose(attempt, EVENT_ID, 102)
        control = get_rule(report, "control")
        self.assertEqual(control["evidence_status"], "SUPPORTED")
        self.assertTrue(
            any(
                item.get("record_kind") == "generated"
                for item in control["supporting_artifacts"]
            )
        )
        self.assertEqual(
            get_rule(report, "observation")["evidence_status"], "SUPPORTED"
        )

    def test_tracking_error_uses_the_applied_path_and_validated_world_transform(self):
        attempt = self.fixture(settings={"ego_xy_yaw": [9.8, 11.5, 85]})
        rule = get_rule(
            diagnose(attempt, EVENT_ID, 102, case=self.case(attempt, [transform()])),
            "control",
        )
        measurements = {
            metric["quantity"]: metric for metric in rule["observed_metrics"]
        }
        self.assertAlmostEqual(measurements["cross_track_error"]["value"], 0.2)
        self.assertAlmostEqual(measurements["heading_error"]["value"], -5)
        self.assertEqual(
            measurements["cross_track_error"]["sources"][2]["world_frame"], 101
        )

    def test_same_frame_different_prediction_and_post_impact_are_excluded(self):
        attempt = self.fixture()
        report = diagnose(attempt, EVENT_ID, 102)
        chrono = report["diagnostic_evidence"]
        witnessed = chrono["unused_same_frame_prediction"]
        self.assertNotEqual(
            witnessed["unused_prediction"]["prediction_id"],
            witnessed["applied_control"]["prediction_id"],
        )
        for frame in (103, 104, 105):
            later = diagnose(attempt, EVENT_ID, frame)
            self.assertEqual(later["root_cause_candidates"], [])
            self.assertTrue(
                all(not rule["observed_metrics"] for rule in later["diagnostics"])
            )

    def test_four_expert_comparison_types_keep_identity_and_never_feed_rules(self):
        attempt = self.fixture()
        prior = causal_frame(attempt, official_event(attempt, EVENT_ID), 102)[
            "prediction"
        ]
        projection = {
            "world_frame": 101,
            "simulation_time_us": 5_050_000,
            "route_time_us": 50_000,
            "observation_id": prior["observation_id"],
            "identity": attempt.identity,
        }
        separate = {
            **projection,
            "identity": {**attempt.identity, "attempt_id": "different-cpu-attempt"},
        }
        future = {
            **projection,
            "world_frame": 104,
            "simulation_time_us": 5_200_000,
            "route_time_us": 200_000,
            "observation_id": "obs:104",
        }
        similar = {
            **separate,
            "map_id": "Town04",
            "similarity_basis": "synthetic matching junction geometry",
        }
        rows = [
            {**data, "kind": kind}
            for data, kind in zip((projection, separate, similar, future), COMPARISONS)
        ]
        case = self.case(attempt, comparisons=rows)
        report = diagnose(attempt, EVENT_ID, 102, case=case)
        self.assertEqual(
            {item["kind"] for item in report["comparisons"]}, set(COMPARISONS)
        )
        self.assertTrue(
            all(
                item["status"] == "BOUND_CPU_REFERENCE"
                for item in report["comparisons"]
            )
        )
        self.assertTrue(
            all(not item["used_for_causal_rules"] for item in report["comparisons"])
        )
        before = diagnose(attempt, EVENT_ID, 102)
        self.assertEqual(
            [r["evidence_status"] for r in report["diagnostics"]],
            [r["evidence_status"] for r in before["diagnostics"]],
        )
        rows[0]["observation_id"] = "obs:102"
        incorrect = self.case(attempt, comparisons=rows, name="incorrect.json")
        self.assertEqual(
            diagnose(attempt, EVENT_ID, 102, case=incorrect)["comparisons"][0][
                "status"
            ],
            "UNVERIFIED",
        )

    def test_source_tamper_and_independent_output_preserve_seal(self):
        attempt = self.fixture()
        path, sha = write_case(self.project, attempt, [hold()])
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            SyntheticCase.open(self.project, path, "f" * 64, attempt, EVENT_ID)
        case = SyntheticCase.open(self.project, path, sha, attempt, EVENT_ID)
        report = diagnose(attempt, EVENT_ID, 102, case=case)
        out = self.project / "diagnostics"
        artifact = publish_trace(self.project, attempt, out, report)
        self.assertTrue(artifact.name.startswith("diagnosis-"))
        self.assertEqual(json.loads(artifact.read_bytes()), report)
        with self.assertRaises(FileExistsError):
            publish_trace(self.project, attempt, out, report)
        with self.assertRaisesRegex(ValueError, "separate"):
            publish_trace(self.project, attempt, attempt.path / "diagnostics", report)
        self.assertEqual(
            inspect(attempt.path, attempt.sha256, allow_fixture=True)[0],
            attempt.manifest,
        )

    def test_unmatched_official_event_blocks_supported_classification(self):
        attempt = self.fixture(corroborated=False)
        report = diagnose(
            attempt, EVENT_ID, 102, case=self.case(attempt, [hold(), perception()])
        )
        self.assertFalse(report["observed_failure"]["official_corroborated"])
        self.assertTrue(
            all(
                item["evidence_status"] == "INSUFFICIENT_EVIDENCE"
                for item in report["diagnostics"]
            )
        )
        self.assertEqual(report["root_cause_candidates"], [])
