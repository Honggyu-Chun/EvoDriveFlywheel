"""Synthetic-only evidence selection tests against real seal verification."""

from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest

from test_phase6_export import build_fixture, export, runner
from test_phase6_stop_provenance import fixture_context
from phase6_diagnostic_inputs import (
    CONTROLS,
    EVENTS,
    OFFICIAL,
    SealedAttempt,
    causal_frame,
    input_trace,
    official_event,
    publish_trace,
)
from phase6_records import Clock, Identity, JsonlBundle, Recorder


ROOT = Path(__file__).resolve().parents[1] / "runs"
EVENT_ID = "off:cpu-collision"
MESSAGE = "Synthetic fixture collision for causal replay"


def diagnostic_fixture(
    project,
    *,
    occurred=103,
    ambiguous=False,
    corroborated=True,
    subject=1,
    rule_inputs=None,
    fixture_index=1,
    frame_inputs=None,
):
    run, attempt = build_fixture(project, mode="baseline", index=fixture_index)
    plan = runner.read_json(run / "run.json")
    plan["phase6_observer"] = {
        "schema": "phase6/v0.1",
        "hooks_sha256": "a" * 64,
        "records_sha256": "d" * 64,
    }
    runner.write_json(run / "run.json", plan)
    outcome = runner.read_json(attempt / "outcome.json")
    original = attempt / outcome["official_artifact"]["path"]
    checkpoint = runner.read_json(original)
    checkpoint["_checkpoint"]["records"][0]["infractions"]["collisions_vehicle"] = [
        MESSAGE if corroborated else "unrelated original fixture text"
    ]
    runner.write_json(original, checkpoint)
    runner.write_json(attempt / "outcome.json", runner.outcome(attempt, 27529, 0))
    identity = Identity.for_attempt(plan["run_id"], 27529, attempt.name)
    bundle = JsonlBundle(attempt / "phase6", identity, "cpu_contract_fixture")
    recorder = Recorder(identity, bundle)
    settings = rule_inputs or {}
    frame_inputs = frame_inputs or {}
    previous_control = None
    for index, frame in enumerate(range(100, 106)):
        sample = frame_inputs.get(frame, {})
        elapsed = index * settings.get("tick_us", 50_000)
        stamp = Clock(frame, 5_000_000 + elapsed, elapsed, 500 + index)
        pre_contact_speed = 6.0 if frame < 103 else 0.5
        pose, lane = fixture_context(stamp, xyz_mps=[pre_contact_speed, 0, 0])
        if frame == 102 and "ego_xy_yaw" in settings:
            x, y, yaw = settings["ego_xy_yaw"]
            pose["actor_origin_xyz_m"][:2] = [x, y]
            pose["pitch_yaw_roll_deg"][1] = yaw
        if "ego_xyz_m" in sample:
            x, y, z = sample["ego_xyz_m"]
            pose["actor_origin_xyz_m"] = [x, y, z]
            pose["bbox_center_xyz_m"] = [x, y, z + 1]
        recorder.observe(
            stamp,
            {
                "rgb_2": (
                    frame,
                    stamp.simulation_time_us
                    + (2_000 if frame == settings.get("bad_camera_at") else 0),
                )
            },
            pose=pose,
            lane=lane,
        )
        planning = {"frame": "tfv6_plan_ego", "raw_target_speed_mps": float(index)}
        if rule_inputs is not None:
            planning.update(
                route_xy_m=[[1.0, 0.0], [2.0, 0.0]],
                waypoints_xy_m=[[0.25 * j, 0.0] for j in range(1, 9)],
            )
        planning.update(sample.get("planning", {}))
        prediction = recorder.predict(
            stamp,
            planning,
        )
        command = {"brake": 1.0 if frame > 103 else 0.0}
        reference = {"prediction_id": prediction, "target_speed_mps": float(index)}
        if rule_inputs is not None:
            command.update(
                {"steer": 0.0, "throttle": 0.0, **settings.get("command", {})}
            )
            reference.update(
                {
                    "steer_modality": "route",
                    "throttle_modality": "target_speed",
                    "brake_modality": "target_speed",
                    "provenance": "TransfuserAgent.compute_control prediction argument and selected modalities",
                    **settings.get("reference", {}),
                }
            )
        control = recorder.generate_control(
            stamp,
            command,
            reference,
        )
        recorder.apply_control(
            stamp,
            previous_control if frame == 102 else control,
            command,
        )
        if frame == 102 and ambiguous:
            recorder.apply_control(stamp, control, {"brake": 0.0})
        previous_control = control
        if frame == 105:
            recorder.official_event(
                stamp,
                "cpu-collision",
                event_type="COLLISION_VEHICLE",
                criterion="CollisionTest",
                occurred_frame=occurred,
                actor_id=42,
                criterion_subject_id=subject,
                payload={"message": MESSAGE},
            )
    bundle.finish(True)
    return export.export_attempt(
        project, run, attempt, project / "export", fixture=True
    )


class DiagnosticInputTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(ROOT, ROOT.resolve())
        temporary = TemporaryDirectory(dir=ROOT)
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)

    def read(self, **options):
        descriptor = diagnostic_fixture(self.project, **options)
        return SealedAttempt.open(
            self.project,
            Path(descriptor["path"]),
            descriptor["manifest_sha256"],
            allow_fixture=True,
        )

    def test_native_occurrence_stays_distinct_from_first_seen_and_keeps_actors(self):
        attempt = self.read()
        event = official_event(attempt, EVENT_ID)
        self.assertTrue(event["official_corroborated"])
        self.assertEqual(event["occurred"]["world_frame"], 103)
        self.assertEqual(event["occurred"]["simulation_time_us"], 5_150_000)
        self.assertEqual(event["first_seen"]["world_frame"], 105)
        self.assertEqual(event["native_event"]["actor_id"], 42)
        self.assertEqual(event["row"]["criterion_subject_id"], 1)
        for name, source in (
            (EVENTS, event["native_event"]),
            (OFFICIAL, event["official_file"]),
        ):
            self.assertEqual(
                source["file_sha256"], attempt.manifest["files"][name]["sha256"]
            )
        self.assertEqual(attempt.research_exclusion(), "cpu_contract_fixture")

    def test_reuses_actual_prediction_when_newer_one_exists_at_applied_frame(self):
        attempt = self.read()
        event = official_event(attempt, EVENT_ID)
        result = causal_frame(attempt, event, 102)
        self.assertIsNone(result["reason"])
        self.assertEqual(result["prediction"]["world_frame"], 101)
        self.assertEqual(result["prediction"]["planning"]["raw_target_speed_mps"], 1.0)
        self.assertEqual(
            result["prediction"]["prediction_id"], result["control"]["prediction_id"]
        )
        self.assertEqual(result["control"]["prediction_age_us"], 50_000)
        self.assertEqual(result["control"]["reference"]["target_speed_mps"], 1.0)
        self.assertEqual(result["control"]["world_frame"], 102)
        self.assertIn(CONTROLS, attempt.manifest["files"])

    def test_no_causal_inputs_at_contact_or_after_before_notification(self):
        attempt = self.read()
        event = official_event(attempt, EVENT_ID)
        for frame in (103, 104, 105):
            self.assertEqual(
                causal_frame(attempt, event, frame),
                {"reason": "evaluation_frame_not_strictly_before_occurrence"},
            )

    def test_unknown_native_occurrence_does_not_fall_back_to_first_seen(self):
        attempt = self.read(occurred=None)
        event = official_event(attempt, EVENT_ID)
        self.assertIsNone(event["occurred"])
        self.assertEqual(event["first_seen"]["world_frame"], 105)
        self.assertEqual(
            causal_frame(attempt, event, 102),
            {"reason": "native_occurrence_clock_unavailable"},
        )

    def test_mismatched_native_message_and_ambiguous_application_stay_unresolved(self):
        attempt = self.read(ambiguous=True, corroborated=False)
        event = official_event(attempt, EVENT_ID)
        self.assertFalse(event["official_corroborated"])
        result = causal_frame(attempt, event, 102)
        self.assertEqual(
            result["reason"], "no_unique_applied_control_at_evaluation_frame"
        )
        self.assertIsNone(result["prediction"])

    def test_infrastructure_attempt_cannot_enter_diagnosis(self):
        run, attempt = build_fixture(self.project, failed=True)
        descriptor = export.export_attempt(
            self.project, run, attempt, self.project / "errors", fixture=True
        )
        source = SealedAttempt.open(
            self.project,
            Path(descriptor["path"]),
            descriptor["manifest_sha256"],
            allow_fixture=True,
        )
        self.assertEqual(source.research_exclusion(), "evaluator_incomplete")
        self.assertFalse(
            source.manifest["statistics"]["official_route_result_eligible"]
        )
        with self.assertRaisesRegex(ValueError, "excluded from diagnosis"):
            official_event(source, EVENT_ID)

    def test_trace_has_original_quantities_units_and_applied_source_references(self):
        attempt = self.read()
        trace = input_trace(attempt, EVENT_ID, 102)
        by_name = {point["quantity"]: point for point in trace["measurements"]}
        speed = by_name["ego_snapshot_speed"]
        raw_prediction = by_name["applied_prediction_raw_target_speed"]
        self.assertEqual((speed["value"], speed["unit"]), (6.0, "m/s"))
        self.assertEqual(
            (raw_prediction["value"], raw_prediction["unit"]), (1.0, "m/s")
        )
        self.assertEqual(raw_prediction["source"]["world_frame"], 101)
        self.assertEqual(by_name["applied_brake"]["source"]["world_frame"], 102)
        for measurement in by_name.values():
            source = measurement["source"]
            self.assertEqual(source["actor_id"], 1)
            self.assertLess(source["simulation_time_us"], 5_150_000)
            self.assertEqual(
                source["file_sha256"],
                attempt.manifest["files"][source["file"]]["sha256"],
            )
        (witness,) = trace["counterevidence"]
        self.assertEqual(witness["unused_prediction"]["world_frame"], 102)
        self.assertEqual(witness["unused_prediction"]["actor_id"], 1)
        self.assertNotEqual(
            witness["unused_prediction"]["prediction_id"],
            witness["applied_control"]["prediction_id"],
        )
        self.assertEqual(
            witness["applied_control"]["prediction_id"],
            raw_prediction["source"]["prediction_id"],
        )
        self.assertEqual(input_trace(attempt, EVENT_ID, 104)["measurements"], [])
        self.assertEqual(trace["statistics_exclusion"], "cpu_contract_fixture")

    def test_trace_publish_keeps_every_sealed_file_and_never_overwrites(self):
        attempt = self.read()
        item = input_trace(attempt, EVENT_ID, 102)
        target = self.project / "stage" / "diagnostics"
        path = publish_trace(self.project, attempt, target, item)
        self.assertEqual(json.loads(path.read_bytes()), item)
        with self.assertRaises(FileExistsError):
            publish_trace(self.project, attempt, target, item)
        with self.assertRaisesRegex(ValueError, "separate from the sealed Attempt"):
            publish_trace(self.project, attempt, attempt.path / "diagnostics", item)
        alias = self.project / "diagnostics"
        alias.symlink_to(attempt.path, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink or ambiguous path"):
            publish_trace(self.project, attempt, alias, item)
        self.assertEqual(set(target.iterdir()), {path})
        inspect, _ = export.inspect(attempt.path, attempt.sha256, allow_fixture=True)
        self.assertEqual(attempt.manifest, inspect)

    def test_ego_subject_mismatch_prevents_measurement_attribution(self):
        attempt = self.read(subject=2)
        trace = input_trace(attempt, EVENT_ID, 102)
        self.assertEqual(
            trace["causal_input_reason"],
            "observation_ego_and_native_criterion_subject_differ",
        )
        self.assertEqual(trace["measurements"], [])
