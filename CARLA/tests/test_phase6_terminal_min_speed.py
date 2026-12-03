"""A terminal MinSpeedTest row is distinct from a consumed observation."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from test_phase6_diagnostic_inputs import ROOT
from test_phase6_export import build_fixture, export, runner
from test_phase6_stop_provenance import fixture_context
from phase6_records import Clock, Identity, JsonlBundle, Recorder


MESSAGE = "Average speed is 87.50% of the surrounding traffic's one"


class TerminalMinSpeedTests(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory(dir=ROOT)
        self.addCleanup(area.cleanup)
        self.project = Path(area.name)

    def attempt(self, label, **changes):
        project = self.project / label
        run, attempt = build_fixture(project, mode="baseline")
        plan = runner.read_json(run / "run.json")
        plan["phase6_observer"] = {
            "schema": "phase6/v0.1",
            "hooks_sha256": "a" * 64,
            "records_sha256": "d" * 64,
        }
        runner.write_json(run / "run.json", plan)
        (checkpoint,) = attempt.glob("*/evaluation/checkpoint_endpoint.json")
        original = runner.read_json(checkpoint)
        original["_checkpoint"]["records"][0]["infractions"][
            "min_speed_infractions"
        ] = [MESSAGE]
        runner.write_json(checkpoint, original)
        runner.write_json(attempt / "outcome.json", runner.outcome(attempt, 27529, 0))
        identity = Identity.for_attempt(plan["run_id"], 27529, attempt.name)
        journal = JsonlBundle(attempt / "phase6", identity, "cpu_contract_fixture")
        recorder = Recorder(identity, journal)
        for now in (Clock(40, 2_000_000, 50_000, 1), Clock(41, 2_050_000, 100_000, 2)):
            pose, lane = fixture_context(now)
            recorder.observe(
                now,
                {"rgb_2": (now.world_frame, now.simulation_time_us)},
                pose=pose,
                lane=lane,
            )
            prediction = recorder.predict(now, {"frame": "tfv6_plan_ego"})
            control = recorder.generate_control(now, {}, {"prediction_id": prediction})
            recorder.apply_control(now, control, {})
        options = {
            "clock": Clock(42, 2_100_000, 100_000, 3),
            "criterion": "MinSpeedTest",
            "event_type": "MIN_SPEED_INFRACTION",
            "occurred_frame": 41,
            "criterion_subject_id": 1,
            "actor_id": None,
            "payload": {"message": MESSAGE},
            "finished": True,
            **changes,
        }
        clock, finished = options.pop("clock"), options.pop("finished")
        recorder.official_event(clock, "min-speed-terminal", **options)
        journal.finish(finished)
        return project, run, attempt

    def test_accepts_corrobated_bookkeeping_without_creating_an_observation(self):
        project, run, attempt = self.attempt("confirmed")
        receipt = export.export_attempt(
            project, run, attempt, project / "exports", fixture=True
        )
        bundle = Path(receipt["path"])
        result, _ = export.inspect(
            bundle, receipt["manifest_sha256"], allow_fixture=True
        )
        telemetry = result["telemetry"]
        self.assertEqual(telemetry["records"]["observations"], 2)
        terminal = telemetry["terminal_event_without_observation"]
        self.assertEqual(
            (terminal["occurred_world_frame"], terminal["first_seen_world_frame"]),
            (41, 42),
        )
        self.assertEqual(terminal["event_id"], "off:min-speed-terminal")
        paths = ("phase6/observations.jsonl", "phase6/official_events.jsonl")
        for path in paths:
            self.assertEqual(
                (attempt / path).read_bytes(), (bundle / path).read_bytes()
            )
            self.assertEqual(
                hashlib.sha256((attempt / path).read_bytes()).hexdigest(),
                result["files"][path]["sha256"],
            )

    def test_rejects_missing_clock_or_mismatched_official_content(self):
        for label, changes in (
            ("wrong-event", {"event_type": "COLLISION_VEHICLE"}),
            ("wrong-criterion", {"criterion": "other"}),
            ("wrong-ego", {"criterion_subject_id": 2}),
            ("wrong-actor", {"actor_id": 99}),
            ("wrong-origin", {"occurred_frame": 40}),
            ("wrong-text", {"payload": {"message": "other"}}),
            ("wrong-clock", {"clock": Clock(42, 2_110_000, 100_000, 3)}),
            ("wrong-route-clock", {"clock": Clock(42, 2_100_000, 150_000, 3)}),
            ("missing-frame", {"clock": Clock(43, 2_100_000, 100_000, 3)}),
            ("partial", {"finished": False}),
        ):
            with self.subTest(label=label):
                project, run, attempt = self.attempt(label, **changes)
                with self.assertRaisesRegex(ValueError, "unrecorded world frame"):
                    export.export_attempt(
                        project, run, attempt, project / "exports", fixture=True
                    )
