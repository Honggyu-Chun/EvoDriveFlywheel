"""Trigger validation on explicitly synthetic, fully seal-checked CPU Attempts."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_phase6_export import build_fixture, export, runner
from test_phase6_stop_provenance import PROJECT as RUNS
from phase6_diagnostic_inputs import OBSERVATIONS, SealedAttempt
from phase6_export_media import CLIPS
from phase6_trigger_metrics import evaluate_batch, write_report
from phase6_trigger_review import POLICY, REFERENCE, load_review, score_warning_reviews


POLICY_TIME = "2026-12-01T10:00:00+00:00"
STARTED = "2026-12-01T10:10:00+00:00"
RECORDED = "2026-12-01T10:20:00+00:00"
REVIEWED = "2026-12-01T10:21:00+00:00"
POSITIVE = {
    "human_event_id": "ttc",
    "event_type": "longitudinal_ttc",
    "actor_id": 9,
    "start_us": 2_250_000,
    "end_us_exclusive": 2_370_000,
}


class TriggerMetricsTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(RUNS, RUNS.resolve())
        area = TemporaryDirectory(dir=RUNS)
        self.addCleanup(area.cleanup)
        self.project = Path(area.name)

    def source(
        self,
        label="fixture",
        *,
        mode="full",
        settings=None,
        started=STARTED,
        recorded=RECORDED,
        **options,
    ):
        root = self.project / label
        root.mkdir()
        run, attempt = build_fixture(
            root,
            mode=mode,
            metric_inputs=settings if settings is not None else {},
            **options,
        )
        for name, field, value in (
            ("attempt.json", "started_at", started),
            ("outcome.json", "recorded_at", recorded),
        ):
            path = attempt / name
            body = runner.read_json(path)
            if value is None:
                body.pop(field, None)
            else:
                body[field] = value
            runner.write_json(path, body)
        return root, run, attempt

    def seal(self, built):
        root, run, attempt = built
        result = export.export_attempt(
            self.project, run, attempt, root / "export", fixture=True
        )
        return result["path"], result["manifest_sha256"]

    def score(self, *specs, **kwargs):
        return evaluate_batch(self.project, specs, allow_fixture=True, **kwargs)

    def sidecar(self, name, obj):
        path = self.project / name
        data = json.dumps(obj).encode()
        path.write_bytes(data)
        return path, hashlib.sha256(data).hexdigest()

    def review(
        self,
        report,
        row,
        *,
        positive=(),
        windows=None,
        duration=None,
        reviewed_at=REVIEWED,
    ):
        common = {
            "evaluation_batch_id": report["evaluation_batch_id"],
            "data_role": "evaluation_only",
            "source_kind": "cpu_contract_fixture",
        }
        policy, sha = self.sidecar(
            "policy.json",
            {
                **common,
                "schema": POLICY,
                "policy_id": "synthetic-exact-interval",
                "registered_at": POLICY_TIME,
                "warning_kind": "longitudinal_ttc",
                "time_clock": "route_time_us",
                "matching": "same_actor_unique_reference_then_first_detection",
                "before_us": 0,
                "after_us": 0,
            },
        )
        reviewed, reference_sha = self.sidecar(
            "reference.json",
            {
                **common,
                "schema": REFERENCE,
                "policy_sha256": sha,
                "independent_annotation": True,
                "review_revision": "synthetic-v2",
                "reviewed_at": reviewed_at,
                "attempts": [
                    {
                        **{
                            field: row[field]
                            for field in (
                                "evaluation_run_id",
                                "attempt_id",
                                "route_id",
                                "input_manifest_sha256",
                            )
                        },
                        "review_windows": windows
                        if windows is not None
                        else [
                            {
                                "state": "COMPLETE",
                                "start_us": 2_000_000,
                                "end_us_exclusive": 2_550_001,
                            }
                        ],
                        "positive_events": list(positive),
                        "review_duration_us": duration,
                    }
                ],
            },
        )
        return {"policy_spec": (policy, sha), "review_spec": (reviewed, reference_sha)}

    def test_official_recall_dedups_revisions_keeps_latency_and_distinct_evidence_clocks(
        self,
    ):
        spec = self.seal(
            self.source(settings={"revision": True, "occurred_offset": 2}, six=True)
        )
        report = self.score(spec, spec)
        self.assertEqual(len(report["duplicate_input_rows"]), 1)
        self.assertEqual(report["summary"]["physical_attempts"], 1)
        self.assertEqual(
            report["summary"]["official_attempt_completion_rate"]["denominator"], 1
        )
        self.assertEqual(report["summary"]["official_hard_failure_recall"]["value"], 1)
        self.assertEqual(
            report["summary"]["review_load"]["native_event_revision_rows"], 1
        )
        self.assertEqual(
            report["summary"]["review_load"]["sealed_duplicate_detection_rows"], 0
        )
        self.assertEqual(
            report["summary"]["official_hard_failure_any_evidence_coverage"]["value"], 1
        )
        attempt = report["attempts"][0]
        (event,) = attempt["hard_failures"]["events"]
        self.assertEqual(event["detected"]["world_frame"], 205)
        self.assertEqual(event["first_seen"]["world_frame"], 205)
        self.assertEqual(event["occurred"]["world_frame"], 203)
        self.assertEqual(
            event["occurrence_to_detection"]["delta"]["simulation_time_us"], 100_000
        )
        self.assertEqual(event["first_seen_to_detection"]["delta"]["route_time_us"], 0)
        self.assertEqual(len(attempt["warning_episodes"]), 1)
        self.assertEqual(
            attempt["warning_episodes"][0]["onset_to_detection"]["delta"][
                "route_time_us"
            ],
            300_000,
        )
        retained = {
            item["kind"]: item
            for item in attempt["retained_evidence"]
            if item["level"] == "A"
        }
        self.assertEqual(len(retained), 3)
        raw = retained["front_source_jpeg"]
        encoded = retained["front_encoded_video"]
        self.assertEqual(raw["state"], "PARTIAL")
        self.assertTrue(raw["exact_detection_frame_retained"])
        self.assertFalse(raw["exact_official_occurrence_frame_retained"])
        self.assertIn("pre_window_incomplete", raw["partial_reasons"])
        self.assertEqual(raw["requested_route_window_us"], [-7_750_000, 7_250_000])
        self.assertEqual(
            raw["retained_pre_frames"]
            + raw["retained_at_detection_frames"]
            + raw["retained_post_frames"],
            3,
        )
        self.assertEqual(
            [item[:3] for item in encoded["retained_frame_keys"]],
            raw["retained_frame_keys"],
        )
        self.assertIsNone(raw["exact_requested_frame_retention"]["denominator"])
        self.assertEqual(encoded["encoded_retention_of_sealed_jpeg_frames"]["value"], 1)
        human = report["general_warning_evaluation"]
        self.assertIsNone(human["precision"]["value"])
        self.assertIsNone(human["review_duration_us"]["value"])

    def test_missing_native_event_and_missing_level_a_signal_have_distinct_counts(self):
        spec = self.seal(
            self.source(
                settings={
                    "official_messages": [
                        "synthetic collision signal",
                        "independently missing event",
                    ],
                    "emit_official": False,
                }
            )
        )
        report = self.score(spec)
        counts = report["summary"]["hard_failure_counts"]
        self.assertEqual(counts["official_events"], 2)
        self.assertEqual(counts["missing_detection"], 1)
        self.assertEqual(counts["missing_native_event"], 1)
        self.assertEqual(report["summary"]["official_hard_failure_recall"]["value"], 0)
        self.assertEqual(
            report["summary"]["official_hard_failure_any_evidence_coverage"]["value"], 0
        )
        self.assertEqual(
            report["summary"]["official_attempt_completion_rate"]["denominator"], 1
        )

    def test_candidate_same_actor_followed_by_official_does_not_count_as_warning_detection(
        self,
    ):
        spec = self.seal(
            self.source(settings={"risk_intervals": [(0, 4)], "event_actor": 9})
        )
        report = self.score(spec)
        attempt = report["attempts"][0]
        (episode,) = attempt["warning_episodes"]
        self.assertEqual(
            episode["actor_id"], attempt["hard_failures"]["events"][0]["actor_id"]
        )
        self.assertEqual(episode["state"], "CANDIDATE_ONLY")
        self.assertEqual(episode["resolution"], "UNRESOLVED")
        self.assertEqual(report["summary"]["review_load"]["retained_warning_alerts"], 0)
        self.assertEqual(report["summary"]["official_hard_failure_recall"]["value"], 1)

    def test_instrumentation_not_requested_is_uninspected_not_known_missing(self):
        spec = self.seal(self.source(mode="light"))
        report = self.score(spec)
        self.assertEqual(report["attempts"][0]["trigger_scope"], "NOT_REQUESTED")
        self.assertEqual(report["summary"]["hard_failure_counts"]["uninspected"], 1)
        self.assertIsNone(report["summary"]["official_hard_failure_recall"]["value"])

    def test_ambiguous_checkpoint_message_group_does_not_claim_detected_or_missing(
        self,
    ):
        spec = self.seal(self.source(settings={"conflicting_group": True}))
        report = self.score(spec)
        self.assertEqual(report["summary"]["hard_failure_counts"]["unresolved"], 1)
        self.assertIsNone(report["summary"]["official_hard_failure_recall"]["value"])

    def test_normal_yield_with_independent_complete_negative_reference_has_zero_denominators(
        self,
    ):
        spec = self.seal(
            self.source(
                settings={
                    "official_messages": [],
                    "native_event": False,
                    "normal_yield": True,
                }
            )
        )
        initial = self.score(spec)
        reference = self.review(initial, initial["attempts"][0])
        report = self.score(spec, **reference)
        self.assertEqual(
            report["summary"]["official_hard_failure_recall"]["reason"],
            "zero_denominator",
        )
        human = report["general_warning_evaluation"]
        for field in ("precision", "recall"):
            self.assertEqual(human[field]["denominator"], 0)
            self.assertIsNone(human[field]["value"])
        self.assertEqual(human["counts"]["false_positive"], 0)
        self.assertEqual(human["counts"]["false_negative"], 0)
        self.assertEqual(report["summary"]["review_load"]["retained_candidate_only"], 0)

    def test_human_matching_counts_duplicate_extra_alert_and_missed_other_actor(self):
        spec = self.seal(
            self.source(
                settings={
                    "ticks": 24,
                    "risk_intervals": [(0, 9), (11, 21)],
                }
            )
        )
        initial = self.score(spec)
        reference = self.review(
            initial,
            initial["attempts"][0],
            positive=[
                {
                    "human_event_id": "near-miss",
                    "event_type": "longitudinal_ttc",
                    "actor_id": 9,
                    "start_us": 2_200_000,
                    "end_us_exclusive": 2_950_000,
                },
                {
                    "human_event_id": "missed",
                    "event_type": "longitudinal_ttc",
                    "actor_id": 71,
                    "start_us": 2_600_000,
                    "end_us_exclusive": 2_900_000,
                },
            ],
            windows=[
                {
                    "state": "COMPLETE",
                    "start_us": 2_000_000,
                    "end_us_exclusive": 3_150_001,
                }
            ],
            duration=91,
        )
        review = self.score(spec, **reference)["general_warning_evaluation"]
        self.assertEqual(review["counts"]["true_positive"], 1)
        self.assertEqual(review["counts"]["duplicate_false_positive"], 1)
        self.assertEqual(review["counts"]["false_negative"], 1)
        self.assertEqual(review["precision"]["value"], 0.5)
        self.assertEqual(review["recall"]["value"], 0.5)
        self.assertEqual(review["review_duration_us"]["value"], 91)

    def test_overlapping_human_references_are_unresolved_not_false_positives(self):
        spec = self.seal(self.source())
        initial = self.score(spec)
        template = POSITIVE
        reference = self.review(
            initial,
            initial["attempts"][0],
            positive=[
                {**template, "human_event_id": "candidate-1"},
                {**template, "human_event_id": "candidate-2"},
            ],
        )
        review = self.score(spec, **reference)["general_warning_evaluation"]
        self.assertEqual(review["counts"]["unresolved_alerts"], 1)
        self.assertEqual(review["counts"]["unresolved_human_events"], 2)
        self.assertIsNone(review["precision"]["value"])
        self.assertEqual(review["counts"]["false_negative"], 0)

    def test_human_scoring_requires_both_hashes_and_preregistered_policy(self):
        spec = self.seal(self.source())
        initial = self.score(spec)
        refs = self.review(initial, initial["attempts"][0])
        missing = self.score(spec, review_spec=refs["review_spec"])[
            "general_warning_evaluation"
        ]
        self.assertIsNone(missing["precision"]["value"])
        self.assertIn(
            "preregistered_matching_policy_not_supplied", missing["precision"]["reason"]
        )
        with self.assertRaisesRegex(ValueError, "Human Reference SHA-256 mismatch"):
            self.score(
                spec,
                policy_spec=refs["policy_spec"],
                review_spec=(refs["review_spec"][0], "0" * 64),
            )
        with self.assertRaisesRegex(
            ValueError, "matching policy or Human Reference SHA-256 mismatch"
        ):
            self.score(
                spec,
                policy_spec=(refs["policy_spec"][0], "0" * 64),
                review_spec=refs["review_spec"],
            )
        policy = json.loads(refs["policy_spec"][0].read_bytes())
        reference = json.loads(refs["review_spec"][0].read_bytes())
        policy["registered_at"] = "2026-12-01T10:11:00+00:00"
        changed_policy = self.sidecar("too-late-policy.json", policy)
        with self.assertRaisesRegex(ValueError, "exact registered policy"):
            self.score(
                spec, policy_spec=changed_policy, review_spec=refs["review_spec"]
            )
        reference["policy_sha256"] = changed_policy[1]
        changed_reference = self.sidecar("too-late-policy-reference.json", reference)
        with self.assertRaisesRegex(
            ValueError, "registered before the reviewed Attempt start"
        ):
            self.score(spec, policy_spec=changed_policy, review_spec=changed_reference)
        policy["registered_at"] = reference["reviewed_at"]
        changed_policy = self.sidecar("late-policy.json", policy)
        reference["policy_sha256"] = changed_policy[1]
        changed_reference = self.sidecar("late-policy-reference.json", reference)
        with self.assertRaisesRegex(ValueError, "predate the independent review"):
            self.score(spec, policy_spec=changed_policy, review_spec=changed_reference)

    def test_review_must_follow_sealed_outcome_in_offset_aware_order(self):
        spec = self.seal(self.source())
        initial = self.score(spec)
        for reviewed_at in (
            "2026-12-01T10:05:00+00:00",
            "2026-12-01T10:15:00+00:00",
            RECORDED,
            "2026-12-01T19:19:00+09:00",
        ):
            with self.subTest(reviewed_at=reviewed_at):
                refs = self.review(
                    initial,
                    initial["attempts"][0],
                    positive=[POSITIVE],
                    reviewed_at=reviewed_at,
                )
                with self.assertRaisesRegex(
                    ValueError, "postdate the sealed Attempt outcome"
                ):
                    self.score(spec, **refs)
        for reviewed_at in (None, "2026-12-01T10:21:00", "impossible"):
            with self.subTest(reviewed_at=reviewed_at):
                refs = self.review(
                    initial, initial["attempts"][0], reviewed_at=reviewed_at
                )
                with self.assertRaises(ValueError):
                    self.score(spec, **refs)
        refs = self.review(
            initial,
            initial["attempts"][0],
            positive=[POSITIVE],
            reviewed_at="2026-12-01T19:21:00+09:00",
        )
        review = self.score(spec, **refs)["general_warning_evaluation"]
        self.assertEqual(review["human_reference"]["state"], "VERIFIED")
        self.assertEqual(review["human_reference"]["schema"], REFERENCE)
        self.assertEqual(review["counts"]["true_positive"], 1)

    def test_missing_invalid_or_reversed_sealed_clock_unfit_for_review(self):
        cases = (
            (None, RECORDED, r"attempt.json.started_at"),
            ("no-clock", RECORDED, r"attempt.json.started_at"),
            (STARTED, None, r"outcome.json.recorded_at"),
            (STARTED, "2026-12-01T10:20:00", r"outcome.json.recorded_at"),
            (STARTED, "2026-12-01T10:09:00+00:00", "start must precede its outcome"),
            (STARTED, STARTED, "start must precede its outcome"),
        )
        for index, (started, recorded, expected) in enumerate(cases):
            with self.subTest(started=started, recorded=recorded):
                spec = self.seal(
                    self.source(str(index), started=started, recorded=recorded)
                )
                initial = self.score(spec)
                refs = self.review(initial, initial["attempts"][0], positive=[POSITIVE])
                with self.assertRaisesRegex(ValueError, expected):
                    self.score(spec, **refs)

    def test_review_checks_every_targeted_attempt_outcome(self):
        setup = [
            self.source("earlier", route=27529),
            self.source("later", route=25975, recorded="2026-12-01T10:30:00+00:00"),
        ]
        routes = runner.read_json(runner.MANIFEST)["sets"]["set_a"]
        for _, run, _ in setup:
            plan = runner.read_json(run / "run.json")
            runner.write_json(
                run / "run.json", plan | {"route_ids": [27529, 25975], "routes": routes}
            )
        specs = [self.seal(built) for built in setup]
        report = self.score(*specs)
        refs = self.review(report, report["attempts"][0])
        self.assertEqual(
            self.score(*specs, **refs)["general_warning_evaluation"]["human_reference"][
                "state"
            ],
            "VERIFIED",
        )
        value = runner.read_json(refs["review_spec"][0])
        (first,) = value["attempts"]
        value["attempts"].append(
            {
                **first,
                **{
                    field: report["attempts"][1][field]
                    for field in (
                        "evaluation_run_id",
                        "attempt_id",
                        "route_id",
                        "input_manifest_sha256",
                    )
                },
            }
        )
        refs["review_spec"] = self.sidecar("two-attempts.json", value)
        with self.assertRaisesRegex(ValueError, "postdate the sealed Attempt outcome"):
            self.score(*specs, **refs)

    def test_legacy_missing_and_mixed_positive_types_are_rejected(self):
        spec = self.seal(self.source())
        initial = self.score(spec)
        wrong = {**POSITIVE, "event_type": "COLLISION_VEHICLE"}
        absent = {key: value for key, value in POSITIVE.items() if key != "event_type"}
        for positives in (
            [wrong],
            [absent],
            [POSITIVE, {**wrong, "human_event_id": "other"}],
        ):
            with self.subTest(positives=positives):
                refs = self.review(initial, initial["attempts"][0], positive=positives)
                with self.assertRaisesRegex(
                    ValueError, "event_type must match policy warning_kind"
                ):
                    self.score(spec, **refs)
        refs = self.review(initial, initial["attempts"][0], positive=[POSITIVE])
        self.assertEqual(
            self.score(spec, **refs)["general_warning_evaluation"]["counts"][
                "true_positive"
            ],
            1,
        )
        value = runner.read_json(refs["review_spec"][0])
        refs["review_spec"] = self.sidecar(
            "legacy.json", value | {"schema": "phase6-trigger-human-reference/v1"}
        )
        with self.assertRaisesRegex(ValueError, "confirmatory scoring requires"):
            self.score(spec, **refs)

    def test_other_or_missing_detector_type_can_never_supply_a_true_positive(self):
        path, sha = self.seal(self.source())
        initial = self.score((path, sha))
        row = initial["attempts"][0]
        refs = self.review(initial, row, positive=[POSITIVE])
        attempt = SealedAttempt.open(self.project, Path(path), sha, allow_fixture=True)
        policy, reference = load_review(self.project, [attempt], **refs)
        (warning,) = row["warning_episodes"]
        for event_type in ("COLLISION_VEHICLE", None):
            with self.subTest(event_type=event_type):
                episode = dict(warning)
                if event_type is None:
                    episode.pop("warning_kind")
                else:
                    episode["warning_kind"] = event_type
                report = score_warning_reviews(
                    [row | {"warning_episodes": [episode]}], policy, reference
                )
                self.assertEqual(report["counts"]["true_positive"], 0)
                self.assertEqual(report["counts"]["false_negative"], 1)
                self.assertFalse(report["attempts"][0]["alerts"])

    def test_review_rechecks_clock_sources_against_seal_as_they_are_used(self):
        for name in ("attempt.json", "outcome.json"):
            with self.subTest(name=name):
                path, sha = self.seal(self.source(name))
                initial = self.score((path, sha))
                refs = self.review(initial, initial["attempts"][0])
                attempt = SealedAttempt.open(
                    self.project, Path(path), sha, allow_fixture=True
                )
                file = attempt.path / name
                file.write_bytes(file.read_bytes().replace(b"T10:", b"T09:"))
                with self.assertRaisesRegex(
                    ValueError, f"clock source changed: {name}"
                ):
                    load_review(self.project, [attempt], **refs)

        path, sha = self.seal(self.source("changed-during-review"))
        initial = self.score((path, sha))
        refs = self.review(initial, initial["attempts"][0])
        attempt = SealedAttempt.open(self.project, Path(path), sha, allow_fixture=True)
        journal = SealedAttempt.journal

        def change_after_clock_read(source, name):
            if name == OBSERVATIONS:
                file = source.path / "outcome.json"
                file.write_bytes(file.read_bytes().replace(b"T10:", b"T09:"))
            return journal(source, name)

        with patch.object(SealedAttempt, "journal", change_after_clock_read):
            with self.assertRaisesRegex(
                ValueError, "sealed diagnostic source changed: outcome.json"
            ):
                load_review(self.project, [attempt], **refs)

    def test_broken_pts_or_world_clock_is_rejected_by_original_seal_verifier(self):
        built = self.source()
        stream = built[2] / CLIPS
        rows = [json.loads(line) for line in stream.read_text().splitlines()]
        rows[0]["pts"][0]["simulation_time_us"] += 1000
        stream.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with self.assertRaisesRegex(ValueError, "clock disagrees"):
            self.seal(built)

    def test_same_batch_terminal_and_error_never_share_official_denominators(self):
        left, right = self.source(), self.source("failure", route=25975, failed=True)
        catalog = runner.read_json(runner.MANIFEST)["sets"]["set_a"]
        for _, run, _ in (left, right):
            plan = runner.read_json(run / "run.json")
            plan.update(route_ids=[27529, 25975], routes=catalog)
            runner.write_json(run / "run.json", plan)
        verified = [self.seal(item) for item in (left, right)]
        result = self.score(*verified)
        self.assertEqual(result["summary"]["execution_errors"], 1)
        self.assertEqual(
            result["summary"]["official_attempt_completion_rate"]["denominator"], 1
        )
        self.assertEqual(
            result["summary"]["official_hard_failure_recall"]["denominator"], 1
        )
        self.assertEqual(result["attempts"][1]["disposition"], "EXECUTION_ERROR")
        self.assertNotIn("retained_evidence", result["attempts"][1])
        artifact = write_report(
            self.project, self.project / "CARLA/runs/trigger-metrics", result
        )
        self.assertEqual(json.loads(Path(artifact["path"]).read_text()), result)
        for path, sha in verified:
            self.assertTrue(export.inspect(Path(path), sha, allow_fixture=True)[0])
