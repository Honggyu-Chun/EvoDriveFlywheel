"""Read-only planning overlays from explicitly CPU-generated sealed artifacts."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from test_phase6_diagnostic_inputs import ROOT, diagnostic_fixture
from phase6_diagnostic_inputs import CONTROLS, OBSERVATIONS, PREDICTIONS, SealedAttempt
from phase6_planning_trace import build_trace, inline_xy, prediction_output


CLI = Path(__file__).resolve().parents[1] / "tools" / "phase6_planning_trace.py"
EGO_XYZ_M = {
    100: [35.0, -47.0, 3.0],
    101: [35.25, -46.5, 3.0],
    102: [35.75, -45.75, 3.25],
    103: [36.5, -44.5, 3.25],
    104: [37.5, -43.0, 3.5],
    105: [38.75, -41.25, 3.5],
}
ASYMMETRIC_PLANS = {
    101: {
        "route_xy_m": [[1.5, -0.75], [3.25, -1.5], [5.0, 0.625]],
        "waypoints_xy_m": [
            [0.25, -0.125],
            [0.5, -0.25],
            [0.875, -0.125],
            [1.25, 0.125],
            [1.625, 0.375],
            [2.0, 0.75],
            [2.5, 0.875],
            [3.0, 1.25],
        ],
    },
    102: {
        "route_xy_m": [[0.875, 1.375], [2.5, 2.75], [4.75, -2.125]],
        "waypoints_xy_m": [
            [0.375, 0.25],
            [0.75, 0.5],
            [1.125, 0.875],
            [1.5, 1.125],
            [1.875, 1.0],
            [2.25, 0.75],
            [2.625, 0.25],
            [3.125, -0.375],
        ],
    },
}


def asymmetric_fixture(project):
    return diagnostic_fixture(
        project,
        fixture_index=6102,
        rule_inputs={},
        frame_inputs={
            frame: {
                "ego_xyz_m": xyz,
                "planning": {
                    "axes": ["forward", "right"],
                    "unit": "m",
                    "world_transform": None,
                    **ASYMMETRIC_PLANS[frame],
                }
                if frame in ASYMMETRIC_PLANS
                else {},
            }
            for frame, xyz in EGO_XYZ_M.items()
        },
    )


class PlanningTraceTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(ROOT, ROOT.resolve())
        area = TemporaryDirectory(dir=ROOT)
        self.addCleanup(area.cleanup)
        self.project = Path(area.name)

    def source(self, *, reference=None, **options):
        receipt = diagnostic_fixture(
            self.project,
            rule_inputs={"ego_xy_yaw": [9.8, 11.5, 85], "reference": reference or {}},
            **options,
        )
        return SealedAttempt.open(
            self.project,
            Path(receipt["path"]),
            receipt["manifest_sha256"],
            allow_fixture=True,
        )

    def asymmetric_source(self):
        receipt = asymmetric_fixture(self.project)
        return SealedAttempt.open(
            self.project,
            Path(receipt["path"]),
            receipt["manifest_sha256"],
            allow_fixture=True,
        )

    def trace(self, attempt, **options):
        args = {
            "run_id": attempt.identity["evaluation_run_id"],
            "attempt_id": attempt.identity["attempt_id"],
            "frame": 102,
            "observation_id": "obs:102",
            "view": "frame-replay",
            "samples": 8,
            **options,
        }
        return build_trace(self.project, attempt, **args)

    def command(self, attempt):
        return [
            sys.executable,
            "-B",
            str(CLI),
            "--project",
            str(self.project),
            "--bundle",
            str(attempt.path),
            "--manifest-sha256",
            attempt.sha256,
            "--evaluation-run-id",
            attempt.identity["evaluation_run_id"],
            "--attempt-id",
            attempt.identity["attempt_id"],
            "--world-frame",
            "102",
            "--observation-id",
            "obs:102",
            "--allow-fixture",
        ]

    def test_two_frames_keep_actual_applied_and_new_predictions_and_native_xy(self):
        attempt = self.source()
        first = self.trace(attempt, frame=101, observation_id="obs:101")
        second = self.trace(attempt)
        old, new = first["frame_replay"], second["frame_replay"]
        self.assertEqual(first["anchor"]["simulation_time_us"], 5_050_000)
        self.assertEqual(second["anchor"]["simulation_time_us"], 5_100_000)
        self.assertEqual(
            first["at_observation"]["ego_world_pose"]["value"]["actor_origin_xyz_m"],
            [1, 2, 3],
        )
        self.assertEqual(
            second["at_observation"]["ego_world_pose"]["value"]["actor_origin_xyz_m"],
            [9.8, 11.5, 3],
        )
        self.assertEqual(
            old["applied_plan"]["value"]["prediction"]["prediction_id"], "pred:3"
        )
        applied = new["applied_plan"]["value"]
        (generated,) = new["newly_generated_predictions"]["value"]
        self.assertEqual(applied["prediction"]["prediction_id"], "pred:3")
        self.assertEqual(generated["prediction_id"], "pred:5")
        self.assertFalse(generated["matches_applied_prediction"])
        self.assertEqual(applied["input_observation"]["world_frame"], 101)
        self.assertEqual(applied["prediction_age_us"], 50_000)
        self.assertTrue(applied["prediction_existed_at_observation"])
        self.assertFalse(
            old["applied_plan"]["value"]["prediction_existed_at_observation"]
        )
        self.assertEqual(
            applied["prediction"]["route_xy_m"]["value"]["points"],
            [[1.0, 0.0], [2.0, 0.0]],
        )
        self.assertEqual(
            generated["waypoints_xy_m"]["value"]["time_offsets_us"],
            list(range(250_000, 2_000_001, 250_000)),
        )
        self.assertEqual(
            applied["controller_use_by_output"],
            {"route_xy_m": "USED", "waypoints_xy_m": "NOT_USED"},
        )
        axes = second["coordinate_frames"]["value"]
        self.assertEqual(axes["tfv6_plan_ego"]["axes"], ["forward", "right"])
        self.assertIsNone(axes["tfv6_plan_ego"]["world_transform"])
        for link in (
            second["anchor"]["source"],
            applied["prediction"]["route_xy_m"]["source"],
        ):
            self.assertEqual(
                link["file_sha256"], attempt.manifest["files"][link["file"]]["sha256"]
            )

    def test_observation_view_omits_later_outputs_and_retrospective_is_separate(self):
        attempt = self.source()
        current = self.trace(attempt, view="observation")
        future = self.trace(attempt, view="retrospective-ego", samples=2)
        self.assertNotIn("frame_replay", current)
        self.assertNotIn("retrospective_ego_track", current)
        self.assertNotIn("at_observation", future)
        self.assertNotIn("frame_replay", future)
        history = current["at_observation"]["ego_observed_track"]["value"]["samples"]
        realized = future["retrospective_ego_track"]["value"]
        self.assertEqual([row["world_frame"] for row in history], [100, 101, 102])
        self.assertEqual(
            [row["world_frame"] for row in realized["samples"]], [103, 104]
        )
        self.assertEqual(realized["availability_phase"], "retrospective_only")
        self.assertFalse(realized["interpolated"])
        self.assertEqual(
            current["at_observation"]["expert_reference"]["state"], "UNAVAILABLE"
        )

    def test_asymmetric_seal_distinguishes_reused_and_generated_geometry(self):
        attempt = self.asymmetric_source()
        first = self.trace(attempt, frame=101, observation_id="obs:101")
        second = self.trace(attempt)
        self.assertEqual(second["source_kind"], "cpu_contract_fixture")
        self.assertEqual(second["data_role"], "evaluation_only")
        self.assertFalse(second["final_statistics_eligible"])
        self.assertFalse(second["expert_eligible"])
        self.assertEqual(second["input_manifest_sha256"], attempt.sha256)
        raw_predictions = {
            row["world_frame"]: row for row in attempt.journal(PREDICTIONS)
        }
        (raw_control,) = (
            row
            for row in attempt.journal(CONTROLS)
            if row["record_kind"] == "applied" and row["world_frame"] == 102
        )
        replay = second["frame_replay"]
        applied = replay["applied_plan"]["value"]
        controller = replay["controller_reference"]["value"]
        (generated,) = replay["newly_generated_predictions"]["value"]
        self.assertEqual(
            (raw_control["control_id"], raw_control["reference"]["prediction_id"]),
            ("ctl:4", "pred:3"),
        )
        self.assertEqual(
            (controller["control_id"], controller["prediction_id"]), ("ctl:4", "pred:3")
        )
        self.assertEqual(applied["prediction_age_us"], 50_000)
        self.assertFalse(applied["prediction_fresh"])
        self.assertEqual(generated["prediction_id"], "pred:5")
        self.assertFalse(generated["matches_applied_prediction"])
        local = second["coordinate_frames"]["value"]["tfv6_plan_ego"]
        self.assertEqual((local["axes"], local["unit"]), (["forward", "right"], "m"))
        self.assertIsNone(local["world_transform"])
        self.assertTrue(local["world_transform_missing_reason"])
        steer = controller["channels"]["steer"]
        self.assertEqual(
            steer["value"]["geometry_pointer"],
            "/frame_replay/applied_plan/value/prediction/route_xy_m",
        )
        self.assertEqual(steer["source"], applied["prediction"]["route_xy_m"]["source"])
        self.assertEqual(
            applied["prediction"],
            first["frame_replay"]["applied_plan"]["value"]["prediction"],
        )

        for field in ("route_xy_m", "waypoints_xy_m"):
            with self.subTest(field=field):
                self.assertNotEqual(
                    ASYMMETRIC_PLANS[101][field], ASYMMETRIC_PLANS[102][field]
                )
                for frame, plan in ((101, applied["prediction"]), (102, generated)):
                    raw = raw_predictions[frame]
                    layer = plan[field]
                    self.assertEqual(raw["planning"]["axes"], local["axes"])
                    self.assertIsNone(raw["planning"]["world_transform"])
                    self.assertEqual(plan["prediction_id"], raw["prediction_id"])
                    self.assertEqual(layer["value"]["frame"], "tfv6_plan_ego")
                    self.assertEqual(
                        layer["value"]["points"], ASYMMETRIC_PLANS[frame][field]
                    )
                    self.assertEqual(layer["value"]["points"], raw["planning"][field])
                    self.assertEqual(layer["source"]["observation_id"], f"obs:{frame}")
                    self.assertEqual(layer["source"]["world_frame"], frame)
                    self.assertEqual(
                        layer["source"]["simulation_time_us"],
                        raw["generated_simulation_time_us"],
                    )
                    self.assertEqual(
                        layer["source"]["file_sha256"],
                        attempt.manifest["files"][PREDICTIONS]["sha256"],
                    )

    def test_asymmetric_seal_keeps_moving_ego_history_and_later_samples_separate(self):
        attempt = self.asymmetric_source()
        observed = self.trace(attempt, view="observation")
        later = self.trace(attempt, view="retrospective-ego")
        self.assertEqual(observed["anchor"], later["anchor"])
        self.assertNotIn("frame_replay", observed)
        self.assertNotIn("retrospective_ego_track", observed)
        self.assertNotIn("at_observation", later)
        self.assertNotIn("frame_replay", later)
        history = observed["at_observation"]["ego_observed_track"]["value"]
        future = later["retrospective_ego_track"]["value"]
        self.assertEqual(history["availability_phase"], "at_observation")
        self.assertEqual(future["availability_phase"], "retrospective_only")
        raw_obs = {row["world_frame"]: row for row in attempt.journal(OBSERVATIONS)}
        for track, frames in ((history, [100, 101, 102]), (future, [103, 104, 105])):
            self.assertEqual(track["frame"], "carla_world")
            self.assertFalse(track["interpolated"])
            self.assertEqual([row["world_frame"] for row in track["samples"]], frames)
            for row in track["samples"]:
                frame = row["world_frame"]
                self.assertEqual(row["observation_id"], f"obs:{frame}")
                for clock in ("simulation_time_us", "route_time_us"):
                    self.assertEqual(row[clock], raw_obs[frame][clock])
                xyz = row["pose"]["actor_origin_xyz_m"]
                self.assertEqual(xyz, raw_obs[frame]["ego_pose"]["actor_origin_xyz_m"])
                self.assertEqual(xyz, EGO_XYZ_M[frame])
        self.assertEqual(
            [row["pose"]["actor_origin_xyz_m"] for row in future["samples"]],
            [[36.5, -44.5, 3.25], [37.5, -43.0, 3.5], [38.75, -41.25, 3.5]],
        )

    def test_controller_reference_follows_actual_reused_control_and_source_fields(self):
        attempt = self.source(reference={"target_speed_mps": 7.25})
        for frame, generated in ((101, "pred:3"), (102, "pred:5")):
            result = self.trace(attempt, frame=frame, observation_id=f"obs:{frame}")
            self.assertEqual(result["schema"], "phase6-planning-trace/v2")
            replay = result["frame_replay"]
            layer = replay["controller_reference"]
            value = layer["value"]
            self.assertEqual(value["availability_phase"], "after_control_application")
            self.assertEqual(
                value["control_id"], replay["applied_plan"]["value"]["control_id"]
            )
            self.assertEqual(value["prediction_id"], "pred:3")
            self.assertEqual(value["prediction_input_observation"]["world_frame"], 101)
            self.assertEqual(
                replay["newly_generated_predictions"]["value"][0]["prediction_id"],
                generated,
            )
            self.assertEqual(layer["source"]["world_frame"], frame)
            self.assertEqual(layer["source"]["observation_id"], f"obs:{frame}")
            self.assertEqual(layer["source"]["field"], "reference")
            self.assertEqual(
                layer["source"]["file_sha256"],
                attempt.manifest["files"][layer["source"]["file"]]["sha256"],
            )
            steer = value["channels"]["steer"]
            geometry = result
            for key in steer["value"]["geometry_pointer"].split("/")[1:]:
                geometry = geometry[key]
            self.assertEqual(steer["value"]["modality"], "route")
            self.assertEqual(steer["source"], geometry["source"])
            self.assertEqual(steer["source"]["world_frame"], 101)
            self.assertEqual(geometry["value"]["points"], [[1.0, 0.0], [2.0, 0.0]])
            for channel in ("throttle", "brake"):
                speed = value["channels"][channel]
                self.assertEqual(
                    speed["value"],
                    {
                        "modality": "target_speed",
                        "target_speed_mps": 7.25,
                        "unit": "m/s",
                    },
                )
                self.assertEqual(speed["source"]["field"], "reference.target_speed_mps")
                self.assertEqual(speed["source"]["world_frame"], frame)
            self.assertEqual(value["internal_tracker_target"]["state"], "UNAVAILABLE")

    def test_controller_reference_preserves_missing_speed_and_waypoint_modalities(self):
        attempt = self.source(
            reference={
                "steer_modality": "waypoint",
                "brake_modality": "waypoint",
                "target_speed_mps": None,
                "target_speed_missing_reason": "postprocessed target speed absent",
            }
        )
        channels = self.trace(attempt)["frame_replay"]["controller_reference"]["value"][
            "channels"
        ]
        for name in ("steer", "brake"):
            self.assertEqual(
                channels[name]["value"],
                {
                    "modality": "waypoint",
                    "geometry_pointer": "/frame_replay/applied_plan/value/prediction/waypoints_xy_m",
                },
            )
        self.assertIsNone(channels["throttle"]["value"])
        self.assertEqual(
            channels["throttle"]["reason"], "postprocessed target speed absent"
        )

    def test_untraced_controller_reference_and_legacy_report(self):
        attempt = self.source(reference={"provenance": "unverified_fixture"})
        newer = self.trace(attempt)
        reference = newer["frame_replay"].pop("controller_reference")
        self.assertEqual(reference["state"], "UNAVAILABLE")
        self.assertEqual(
            reference["reason"],
            "controller_reference_provenance_or_modalities_unverified",
        )
        self.assertEqual(newer["frame_replay"]["applied_plan"]["state"], "AVAILABLE")
        older = self.trace(attempt, schema_version=1)
        self.assertEqual(older["schema"], "phase6-planning-trace/v1")
        self.assertEqual(older, {**newer, "schema": older["schema"]})

    def test_wrong_run_attempt_seal_world_frame_and_observation_rejected(self):
        attempt = self.source()
        options = (
            {"run_id": "a" * 32},
            {"attempt_id": "000005-" + "a" * 32},
            {"frame": 900},
            {"observation_id": "obs:101"},
        )
        for override in options:
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.trace(attempt, **override)
        with self.assertRaisesRegex(ValueError, "manifest SHA-256 mismatch"):
            SealedAttempt.open(self.project, attempt.path, "9" * 64, allow_fixture=True)

    def test_two_applied_commands_leave_no_selected_plan(self):
        attempt = self.source(ambiguous=True)
        result = self.trace(attempt)["frame_replay"]
        self.assertEqual(
            result["applied_plan"]["reason"],
            "no_unique_control_application_at_world_frame",
        )
        self.assertEqual(result["controller_reference"], result["applied_plan"])
        self.assertIsNone(
            result["newly_generated_predictions"]["value"][0][
                "matches_applied_prediction"
            ]
        )

    def test_wrong_numeric_frame_units_axes_or_unverified_transform_rejected(self):
        attempt = self.source()
        original = next(attempt.journal(PREDICTIONS))
        variants = (
            {"route_xy_m": [[True, 0]]},
            {"route_xy_m": [[0, 8, 2]]},
            {"route_xy_m": [[0, float("nan")]]},
            {"axes": ["forward", "left"]},
            {"unit": "cm"},
            {"frame": "carla_world"},
            {"world_transform": {"origin": [0, 0, 0]}},
        )
        for change in variants:
            row = deepcopy(original)
            row["planning"].update(change)
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(ValueError, "coordinate"),
            ):
                prediction_output(attempt, row, None)

    def test_forward_navigation_decoding_requires_unchanged_float_tensor(self):
        raw = struct.pack("<ff", 1.25, -3.5)
        candidate = {
            "state": "exact_inline",
            "shape": [1, 2],
            "numpy_dtype": "<f4",
            "hex": raw.hex(),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        self.assertEqual(inline_xy(candidate), [1.25, -3.5])
        self.assertIsNone(inline_xy({"state": "metadata_only"}))
        with self.assertRaisesRegex(ValueError, "target bytes"):
            inline_xy({**candidate, "sha256": "a" * 64})
        with self.assertRaisesRegex(ValueError, "shape or dtype"):
            inline_xy({**candidate, "numpy_dtype": "<i4"})

    def test_data_replay_verifies_bytes_but_rejects_rehashed_changed_layer(self):
        attempt = self.asymmetric_source()
        command = self.command(attempt)
        trace = subprocess.check_output(command)
        report = self.project / "trace.json"
        report.write_bytes(trace)
        check = [*command, "--verify-report", str(report), "--report-sha256"]
        receipt = json.loads(
            subprocess.check_output([*check, hashlib.sha256(trace).hexdigest()])
        )
        self.assertEqual(receipt["status"], "VERIFIED")
        for field in (
            "coordinate_unit",
            "controller_prediction",
            "geometry_echo",
            "xy_swap",
            "lateral_sign",
            "fabricated_world_transform",
        ):
            with self.subTest(field=field):
                spoof = json.loads(trace)
                replay = spoof["frame_replay"]
                applied = replay["applied_plan"]["value"]["prediction"]
                (generated,) = replay["newly_generated_predictions"]["value"]
                local = spoof["coordinate_frames"]["value"]["tfv6_plan_ego"]
                match field:
                    case "coordinate_unit":
                        local["unit"] = "cm"
                    case "controller_prediction":
                        replay["controller_reference"]["value"]["prediction_id"] = (
                            "pred:5"
                        )
                    case "geometry_echo":
                        for name in ("route_xy_m", "waypoints_xy_m"):
                            applied[name]["value"]["points"] = generated[name]["value"][
                                "points"
                            ]
                    case "xy_swap":
                        route = applied["route_xy_m"]["value"]
                        route["points"] = [[y, x] for x, y in route["points"]]
                    case "lateral_sign":
                        waypoints = generated["waypoints_xy_m"]["value"]
                        waypoints["points"] = [[x, -y] for x, y in waypoints["points"]]
                    case "fabricated_world_transform":
                        local["world_transform"] = {
                            "origin_world_xy_m": [35.75, -45.75],
                            "yaw_deg": 0,
                        }
                bad = json.dumps(spoof).encode()
                report.write_bytes(bad)
                fail = subprocess.run(
                    [*check, hashlib.sha256(bad).hexdigest()],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(fail.returncode, 2)
                self.assertIn("coordinates or source time", fail.stderr)
        self.assertEqual(
            attempt.manifest["files"][OBSERVATIONS]["sha256"],
            hashlib.sha256((attempt.path / OBSERVATIONS).read_bytes()).hexdigest(),
        )
