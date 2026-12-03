"""Read-only receipt checks and marked synthetic exposure / search regressions."""

from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest

from phase6_analysis import SearchBoundary, analyze_fixture, ego_xy_to_iso, eligible_candidates, normalize_encounters, rank_fixture
from phase6_feature_exchange import REVISION
from phase6_pool import (
    POOL_SHA, RECEIPT, WAVE5, csv_rows, load_locked_w3, read_receipt, reference_by_scenario, safe_relative,
    validate_coverage, validate_partitions, verify_pool,
)
from phase6_pool_fixture import fixture, metric


@unittest.skipUnless((RECEIPT / "manifest.json").is_file(), "TRAIN pool receipt is required")
class ReceivedPoolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report, cls.catalog, cls.checks, cls.files = verify_pool()

    def test_actual_denominators_exclude_unknown_eligibility_and_exposure(self):
        report = self.report
        self.assertEqual((report["receipt"]["files"], report["receipt"]["bytes"], report["receipt"]["manifest_sha256"]), (8, 804788, POOL_SHA))
        self.assertEqual((report["available"]["logical_logs"], report["available"]["view_specific_logs"], report["available"]["scenario_path_groups"]),
                         (8800, 17600, 43))
        self.assertEqual((report["inspected"]["logical_logs"], report["inspected"]["view_specific_logs"]), (9, 10))
        for unknown in (report["official_training_eligibility"]["scenes"], report["inspected"]["verified_exposures"],
                        report["w3_measurement"]["encounters"], report["official_release_split"]["train_log_count"]):
            self.assertIsNone(unknown)
        self.assertEqual(report["research_statistics"]["state"], "NOT_COMPUTED")

    def test_received_w3_coverage_and_local_observation_are_independent(self):
        actual = self.report["w3_measurement"]
        self.assertEqual((actual["valid_features"], actual["missing_features"], actual["feature_rows"]), (330, 120, 450))
        self.assertEqual((actual["valid_sensor_timestamps"], actual["missing_sensor_timestamps"], actual["sensor_timestamp_rows"]), (321, 69, 390))
        self.assertEqual(self.report["local_sync_anchor_states"], {"EXACT_ARROW_ROW": 30})
        self.assertEqual(self.report["local_evidence_file_states"], {"MATCH": 120})
        paired = reference_by_scenario(self.catalog, "SignalizedJunctionLeftTurn")
        self.assertEqual((paired["logical_logs"], paired["view_anchors"], paired["scenes"], paired["encounters"]), (1, 6, None, None))
        self.assertEqual(len({row["sync_uuid"] for row in paired["rows"]}), 6)
        self.assertTrue(all(row["eligible_for_learning"] is None and row["event_reference_time_us"] is None for row in self.catalog))
        self.assertEqual(reference_by_scenario(self.catalog, "Accident")["view_anchors"], 0)

    def test_scenario_csv_and_evidence_cannot_be_mislabeled(self):
        pool = json.loads(self.files["pool-provenance.json"])
        scenarios = csv_rows(self.files["scenario-pool.csv"])
        scenarios[0]["actual_exposure_count"] = "0"
        with self.assertRaisesRegex(ValueError, "scenario CSV"):
            validate_partitions(pool, scenarios)
        scenarios[0]["actual_exposure_count"] = ""
        scoped = validate_partitions(pool, scenarios)
        anchors, features = load_locked_w3(json.loads(self.files["source-lock.json"]))
        coverage = json.loads(self.files["w3-field-coverage.json"])
        coverage["scopes"][0]["fields"][0]["denominator"] += 1
        with self.assertRaisesRegex(ValueError, "coverage differs"):
            validate_coverage(pool, coverage, csv_rows(self.files["w3-field-coverage.csv"]), anchors, features, scoped)

    def test_receipt_rejects_mutation_and_wrong_manifest(self):
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            read_receipt(expected="0" * 64)
        if WAVE5.resolve() != WAVE5:
            raise ValueError("Expected a direct W5 directory")
        WAVE5.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(prefix="pool-test-", dir=WAVE5) as root:
            destination = Path(root) / "receipt"
            copytree(RECEIPT, destination)
            csv_path = destination / "scenario-pool.csv"
            data = csv_path.read_bytes()
            csv_path.write_bytes(data.replace(b"Accident,186", b"Accident,999", 1))
            with self.assertRaisesRegex(ValueError, "file hash mismatch"):
                read_receipt(destination)
            csv_path.unlink()
            csv_path.symlink_to(RECEIPT / csv_path.name)
            with self.assertRaises(OSError):
                read_receipt(destination)
        for path in ("logs/../sensor.arrow", "logs//file.arrow", "/absolute", "logs\\path"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "unsafe provenance path"):
                safe_relative(path)


class ExposureAndSearchTests(unittest.TestCase):
    def test_denominator_is_resolved_valid_exposure_and_zero_is_na(self):
        result = analyze_fixture(fixture())
        totals = result["overall"]
        self.assertEqual(result["scope"], "synthetic_test")
        self.assertFalse(result["statistics_eligible"])
        self.assertEqual(result["duplicate_sample_rows_collapsed"], 3)
        self.assertEqual((totals["planned_exposures"], totals["observed_exposures"], totals["valid_observed_exposures"]), (8, 5, 4))
        self.assertEqual((totals["failure_rate"]["numerator"], totals["failure_rate"]["denominator"]), (1, 3))
        for family in (None, "cut_in", "blocked_intersection"):
            group = next(row for row in result["by_scenario_family"] if row["scenario_family"] == family)
            self.assertEqual((group["failure_rate"]["denominator"], group["failure_rate"]["value"], group["failure_rate"]["status"]), (0, None, "NA"))
        measure = result["resolved_exposure_measurements"]["ego_speed_xy_backward"]
        self.assertEqual((measure["denominator"], measure["n"], measure["missing"], measure["median"]), (3, 2, 1, 5.0))

    def test_aliases_and_conflicting_repeated_frames_are_rejected(self):
        data = fixture()
        data["exposures"][-1]["outcome_source"] = "a conflicting outcome trace"
        with self.assertRaisesRegex(ValueError, "conflicting encounter evidence"):
            analyze_fixture(data)
        data = fixture()
        data["exposures"][1]["encounter_id"] = data["exposures"][0]["encounter_id"]
        with self.assertRaisesRegex(ValueError, "conflicting exposure IDs"):
            analyze_fixture(data)
        data = fixture()
        data["exposures"][-1]["manifest_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "mixed manifests"):
            analyze_fixture(data)

    def test_validity_and_evaluation_namespace_fail_closed(self):
        data = fixture()
        data["exposures"][0]["valid_exposure"] = False
        with self.assertRaisesRegex(ValueError, "valid exposure evidence"):
            analyze_fixture(data)
        data = fixture()
        data["exposures"][0]["source_role"] = "official_lead_training"
        with self.assertRaisesRegex(ValueError, "non-evaluation record"):
            analyze_fixture(data)
        data = fixture()
        data["scope"] = "research"
        with self.assertRaisesRegex(ValueError, "non-research fixtures"):
            analyze_fixture(data)

    def test_temporal_unit_axis_and_missing_value_guards(self):
        data = fixture()
        first = data["exposures"][0]
        first["metrics"]["ego_speed_xy_backward"]["available_time_us"] = 1_000_001
        with self.assertRaisesRegex(ValueError, "future observations"):
            analyze_fixture(data)
        for key, invalid in (("unit", "km/h"), ("axis", "forward_x_right_y"), ("coordinate_frame", "carla_world_lh")):
            data = fixture()
            data["exposures"][0]["metrics"]["relative_position_xy"][key] = invalid
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "coordinate axes or definition"):
                analyze_fixture(data)
        data = fixture()
        data["exposures"][0]["metrics"]["post_encroachment_time"] = metric("footprint_ttc", 0.4)
        with self.assertRaisesRegex(ValueError, "unsupported pre-event metric"):
            analyze_fixture(data)
        data = fixture()
        data["exposures"][0]["metrics"]["ego_speed_xy_backward"] = metric("ego_speed_xy_backward", None)
        data["exposures"][0]["metrics"]["ego_speed_xy_backward"].pop("missing_reason")
        with self.assertRaisesRegex(ValueError, "null metric lacks reason"):
            analyze_fixture(data)
        self.assertEqual(ego_xy_to_iso((6, 1.5), frame="ego_carla_lh", axis="forward_x_right_y", unit="m"), (6, -1.5))

    def test_context_and_required_and_observed_are_separate(self):
        rows, _ = normalize_encounters(fixture()["exposures"], source_role="synthetic_evaluation")
        failure = rows[0]
        self.assertIsNone(failure["observed_behavior"]["value"])
        self.assertEqual(failure["required_behavior"]["value"], "yield")
        self.assertEqual(failure["context"]["scenario_family"]["value"], "pedestrian_crossing")

    def test_search_penalizes_missing_and_repeated_logs(self):
        data = fixture()
        result = rank_fixture(data["query"], data["candidates"])
        self.assertEqual([row["logical_log_key"] for row in result["matches"]], ["log-a", "log-c", "log-b"])
        self.assertEqual(result["matches"][-1]["missing_comparisons"], ["headway_gap"])
        self.assertEqual(result["excluded"], {"CATEGORY_NOT_CONFIRMED": 1, "PHYSICAL_FILTER_MISSING_OR_NOT_MET": 1, "REPEATED_LOG_FOR_DIVERSITY": 1})
        self.assertIsNone(result["independent_encounter_count"])

    def test_proven_split_admission_and_disjoint_indexes_are_all_required(self):
        trusted = {"dataset_revision": REVISION, "source_role": "official_lead_training", "evidence_scope": "official_release",
                   "is_synthetic": False, "logical_log_key": "fixture-log", "route_group": "route-1",
                   "sensor_view": "normal_view", "anchor_us": 50_000, "scene_id": "fixture-scene",
                   "source_sha256": sha256(b"synthetic admission proof").hexdigest(), "local_source_state": "EXACT_ARROW_ROW"}
        key = (REVISION, "fixture-log", "normal_view", 50_000)
        proof = {"official_split": "train", "scene_id": "fixture-scene", "source_sha256": trusted["source_sha256"],
                 "split_roster_sha256": "b" * 64, "admission_index_sha256": "c" * 64}
        blocked_view = {**trusted, "sensor_view": "perturbated_view"}
        for blocked_log, route, artifact in (({"fixture-log"}, set(), set()), (set(), {"route-1"}, set()), (set(), set(), {trusted["source_sha256"]})):
            boundary = SearchBoundary(REVISION, {key: proof}, frozenset(blocked_log), frozenset(route), frozenset(artifact), "d" * 64)
            self.assertEqual(eligible_candidates([trusted, blocked_view], boundary), ([], {"EVALUATION_OR_HOLDOUT_OVERLAP": 2}))
        for wrong_role in ("sim_evaluation", "lead_metadata_reference", "holdout", "stage_h_qa"):
            boundary = SearchBoundary(REVISION, {key: proof}, frozenset(), frozenset(), frozenset(), "d" * 64)
            self.assertEqual(eligible_candidates([{**trusted, "source_role": wrong_role}], boundary)[0], [])
        boundary = SearchBoundary(REVISION, {key: proof}, frozenset(), frozenset(), frozenset(), "d" * 64)
        self.assertEqual(eligible_candidates([trusted], boundary), ([trusted], {}))
        self.assertEqual(eligible_candidates([{**trusted, "scene_id": "wrong"}], boundary)[0], [])
        self.assertEqual(eligible_candidates([{**trusted, "is_synthetic": True}], boundary)[0], [])
        boundary = SearchBoundary(REVISION, {key: proof}, frozenset(), frozenset(), frozenset())
        self.assertEqual(eligible_candidates([trusted], boundary), ([], {"SPLIT_OR_OVERLAP_UNVERIFIED": 1}))
