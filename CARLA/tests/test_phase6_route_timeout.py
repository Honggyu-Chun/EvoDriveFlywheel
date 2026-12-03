"""CPU checks for official root timeout, archived clocks and original checkpoint parity."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_phase6_export import EvidenceAdapter, TOOLS, build_fixture, export, runner
from phase6_diagnostic_inputs import SealedAttempt, official_event  # noqa: E402
from test_phase6_eval import official  # noqa: E402
from phase6_trigger_metrics import CLOCK_KEYS, evaluate_batch  # noqa: E402


class RouteTimeoutContractTests(unittest.TestCase):
    def setUp(self):
        scratch = TOOLS.parents[1] / "CARLA/runs"
        scratch.mkdir(exist_ok=True)
        area = TemporaryDirectory(dir=scratch)
        self.addCleanup(area.cleanup)
        self.project = Path(area.name)

    def build(
        self,
        label,
        *,
        status="Failed - Agent timed out",
        flags=None,
        mode="full",
        native=None,
        ticks=12,
    ):
        root = self.project / label
        checkpoint = official(root / "checkpoint-source", 27529, status=status)
        original = runner.read_json(checkpoint)
        original["_checkpoint"]["records"][0]["infractions"] = (
            {"route_timeout": ["Route timeout."]} if flags is None else flags
        )
        runner.write_json(checkpoint, original)
        run, attempt = build_fixture(
            root,
            original=checkpoint,
            mode=mode,
            route_timeout_case=native,
            metric_inputs={"native_event": False, "normal_yield": True, "ticks": ticks},
        )
        return root, run, attempt, checkpoint

    def receive(self, built):
        root, run, attempt, checkpoint = built
        receipt = export.export_attempt(
            self.project, run, attempt, root / "export", fixture=True
        )
        bundle = Path(receipt["path"])
        sha = receipt["manifest_sha256"]
        manifest, _ = export.inspect(bundle, sha, allow_fixture=True)
        self.assertEqual(
            (bundle / "official/checkpoint_endpoint.json").read_bytes(),
            checkpoint.read_bytes(),
        )
        if (
            manifest["telemetry"]["official_event_audit"]
            .get("counts", {})
            .get("route_timeout")
        ):
            source = SealedAttempt.open(self.project, bundle, sha, allow_fixture=True)
            linked = official_event(source, "off:route_timeout_node")
            self.assertTrue(linked["official_corroborated"])
            self.assertEqual(linked["official_file"]["infraction"], "route_timeout")
        report = evaluate_batch(self.project, [(bundle, sha)], allow_fixture=True)
        return manifest, report["attempts"][0]

    def test_only_checkpoint_unknown_clocks_and_no_clip(self):
        for mode, state in (("full", "MISSING_NATIVE_EVENT"), ("light", "UNINSPECTED")):
            with self.subTest(mode=mode):
                manifest, attempt = self.receive(self.build(mode, mode=mode))
                audit = manifest["telemetry"]["official_event_audit"]
                self.assertEqual(audit["route_timeout"], 1)
                self.assertNotIn(
                    "route_timeout", audit["counts"]
                )  # Archived manifest shape.
                failure = attempt["hard_failures"]
                self.assertEqual(failure["counts"]["official_events"], 1)
                self.assertFalse(failure["events"])
                (group,) = failure["groups"]
                self.assertEqual(group["state"], state)
                self.assertEqual(group["type"], "ROUTE_TIMEOUT")
                for key in ("occurred", "first_seen", "detected"):
                    self.assertEqual(group[key], dict.fromkeys(CLOCK_KEYS))
                self.assertEqual(
                    group["occurrence_missing_reason"],
                    "route_timeout_node_clock_not_observed",
                )
                self.assertFalse(attempt["retained_evidence"])

    def test_terminal_observed_is_immediate_bounded_deduplicated_and_keeps_raw_scores(
        self,
    ):
        for case in ("transition", "stop_only"):
            with self.subTest(case=case):
                manifest, attempt = self.receive(
                    self.build(case, native=case, ticks=11)
                )
                self.assertEqual(
                    manifest["telemetry"]["official_event_audit"]["counts"][
                        "route_timeout"
                    ],
                    {"official": 1, "observed": 1, "messages_match": True},
                )
                (event,) = attempt["hard_failures"]["events"]
                self.assertEqual(
                    (event["event_type"], event["state"]), ("ROUTE_TIMEOUT", "DETECTED")
                )
                self.assertEqual(event["revision_count"], 1)
                self.assertEqual(event["criterion_subject_id"], 1)
                self.assertEqual(event["first_seen"], event["detected"])
                self.assertEqual(
                    event["first_seen"],
                    {
                        "world_frame": 210,
                        "simulation_time_us": 12_500_000,
                        "route_time_us": 2_500_000,
                    },
                )
                if case == "transition":
                    self.assertEqual(event["first_seen"], event["occurred"])
                else:
                    self.assertEqual(event["occurred"], dict.fromkeys(CLOCK_KEYS))
                    self.assertIn("not observed", event["occurrence_missing_reason"])
                evidence = [
                    r
                    for r in attempt["retained_evidence"]
                    if r["kind"] == "front_source_jpeg"
                ]
                (clip,) = evidence
                self.assertEqual(clip["state"], "PARTIAL")
                self.assertTrue(clip["exact_detection_frame_retained"])
                self.assertEqual(clip["retained_post_frames"], 0)
                self.assertTrue(
                    {"pre_window_incomplete", "post_window_incomplete"}
                    <= set(clip["partial_reasons"])
                )

    def test_observed_light_keeps_source_without_claiming_detection(self):
        _, attempt = self.receive(
            self.build("observe-only", mode="light", native="transition")
        )
        (event,) = attempt["hard_failures"]["events"]
        self.assertEqual(event["state"], "UNINSPECTED")
        self.assertEqual(event["first_seen"]["world_frame"], 211)
        self.assertEqual(event["detected"], dict.fromkeys(CLOCK_KEYS))
        self.assertFalse(attempt["retained_evidence"])

    def test_wrong_signal_provenance_cannot_claim_native_timeout_detection(self):
        official_capture = EvidenceAdapter.official

        def wrong_kind(adapter, clock, event, actor, kind, source):
            return official_capture(
                adapter,
                clock,
                event,
                actor,
                kind,
                {**source, "kind": "bench2drive_traffic_event"},
            )

        with patch.object(EvidenceAdapter, "official", wrong_kind):
            built = self.build("wrong-source", native="transition")
        with self.assertRaisesRegex(
            ValueError, "official trigger lacks matching source event"
        ):
            self.receive(built)

    def test_scenario_timeout_blocked_and_tickruntime_cannot_authorize_native_route_flag(
        self,
    ):
        for status, flags in (
            (
                "Failed - Scenario timeout",
                {"scenario_timeouts": ["Scenario timed out."]},
            ),
            ("Failed - Agent got blocked", {"vehicle_blocked": ["Agent got blocked."]}),
            ("Failed - TickRuntime", {}),
        ):
            with self.subTest(status=status):
                built = self.build(
                    status, status=status, flags=flags, native="transition"
                )
                with self.assertRaisesRegex(
                    ValueError, "lacks authoritative checkpoint"
                ):
                    self.receive(built)
