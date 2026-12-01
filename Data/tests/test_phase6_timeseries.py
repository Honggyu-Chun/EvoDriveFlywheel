"""Verify sealed native review timeseries and explicit missing measurements."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_frozen_sim import STOP_COMMIT
from phase6_ingest import TRANSFER_ROOT
from phase6_native_capture import CAPTURE_ROOT, NativeCaptureStore
from phase6_timeseries import MARKER_TYPES, METRICS, event_markers, sample_for
from test_phase6_sim_export_check import LIGHT, SEALS
from test_phase6_stop_producer import velocity_fixture

CANDIDATE = "candidate:9:2000000"
COLLISION = "off:criterion:1/event:1"
VELOCITIES = {200: [1, 0, 0], 205: [3, 4, 0], 210: None}


class TimeseriesMeasurementTests(unittest.TestCase):
    def test_source_clock_and_applied_reference_are_required(self):
        clock = {"world_frame": 10, "simulation_time_us": 1000, "route_time_us": 500}
        observation = {**clock, "observation_id": "obs:10", "ego_pose": {
            "snapshot_velocity": {**clock, "route_time_us": 499, "xyz_mps": [3, 4, 0],
                                  "coordinate_frame": "carla_world", "unit": "m/s",
                                  "source": "CARLA WorldSnapshot.find(ego_actor_id).get_velocity()"},
        }}
        applied = {"record_kind": "applied", "world_frame": 10, "applied_simulation_time_us": 1000, "applied_route_time_us": 500,
                   "control_id": "ctl:10", "prediction_id": "pred:9", "reference": {"target_speed_mps": 0},
                   "applied": {"steer": -0.3, "throttle": 0, "brake": 1}}
        generated = {**applied, "record_kind": "generated", "reference": {"target_speed_mps": 8}}
        late = {**applied, "applied_route_time_us": 501}
        pack = {**clock, "capture": {"observation_id": "obs:10", "world_context": {
            "state": "observed", "coordinate_frame": "carla_world",
            "actors": [{"actor_id": 15, "velocity_world_mps": [0, 0, 0]}, {"actor_id": 16, "velocity_world_mps": [12, 0, 0]}],
        }}}
        sample = sample_for(observation, [generated, applied, late], [], [pack], 15)
        self.assertIsNone(sample["values"]["ego_speed"]["value"])
        self.assertEqual(sample["values"]["target_speed"], {"value": 0, "source": "applied_target", "missing_reason": None})
        self.assertEqual(sample["values"]["throttle"]["value"], 0)
        self.assertEqual(sample["values"]["actor_speed"]["value"], 0)
        self.assertEqual(sample["applied_prediction_id"], "pred:9")
        sample = sample_for(observation, [applied, applied], [], [{**pack, "route_time_us": 499}], 15)
        self.assertEqual(sample["values"]["target_speed"]["missing_reason"], "multiple_same_frame_applications")
        self.assertIsNone(sample["values"]["actor_speed"]["value"])


    def test_recovery_candidate_confirmation_and_end_have_recorded_times(self):
        first = {"phase": "recovery_candidate", "route_time_us": 500, "source": {
            "world_frame": 10, "route_time_us": 500, "simulation_time_us": 1000,
        }}
        end = {"phase": "ended", "reason": "recovery_confirmed", "route_time_us": 550, "source": {
            "world_frame": 11, "route_time_us": 550, "simulation_time_us": 1050,
        }}
        markers = event_markers("risk", [first, end], None)
        self.assertEqual([(item["type"], item["basis"], item["world_frame"]) for item in markers],
                         [("recovery", "recovery_candidate", 10), ("event_end", "ended", 11), ("recovery", "recovery_confirmed", 11)])
        end["route_time_us"] = 551
        for item in event_markers("risk", [end], None):
            self.assertIsNone(item["world_frame"])
            self.assertEqual(item["missing_reason"], "marker_clock_not_recorded")


@unittest.skipUnless(os.environ.get("EVO_TEST_VIDEO_TIERS") and os.environ.get("EVO_TEST_SIM_NATIVE"),
                     "requires the approved CPU capture goldens")
class TimeseriesPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = CAPTURE_ROOT / "cpu"
        home.mkdir(parents=True, exist_ok=True)
        temp = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="timeseries-fixture-")
        storage = TemporaryDirectory(dir=home, prefix="timeseries-contract-")
        cls.addClassCleanup(temp.cleanup)
        cls.addClassCleanup(storage.cleanup)
        root = Path(temp.name)
        fixture, digest, _ = velocity_fixture(Path(os.environ["EVO_TEST_VIDEO_TIERS"]), root / "fixture", velocities=VELOCITIES)
        store = NativeCaptureStore(Path(storage.name))
        receipt, _ = store.ingest(fixture, digest, fixture_commit=STOP_COMMIT)
        old, _ = store.ingest(Path(os.environ["EVO_TEST_SIM_NATIVE"]) / LIGHT, SEALS[LIGHT])
        cls.path = cls.api_path(receipt)
        cls.old_path = cls.api_path(old)
        cls.infra = TRANSFER_ROOT / "live-pilot/native-infra/aa18f4a3572a484bbd5fa5b64c0a0de7"
        cls.app = create_app(root / "expert", "fixture", {
            "username": "timeseries-test", "password_hash": generate_password_hash("fixture"), "secret_key": "cpu-test-only",
        }, "verification", pilot_native_capture_root=store.root, pilot_native_infra_root=cls.infra if cls.infra.is_dir() else None)
        if not (fixture / "phase6/observations.jsonl").is_file() or receipt["statistics_eligible"] or receipt["expert_eligible"]:
            raise AssertionError("fixture must use CPU-only evaluation provenance")

    @staticmethod
    def api_path(receipt):
        return "/api/pilot/{evaluation_run_id}/{attempt_id}/{manifest_sha256}".format(**receipt)

    def setUp(self):
        self.origin = "https://localhost"
        self.client = self.app.test_client()
        response = self.client.post("/api/login", base_url=self.origin, json={"username": "timeseries-test", "password": "fixture"})
        self.assertEqual(response.status_code, 200)

    def series(self, path=None, **params):
        return self.client.get((path or self.path) + "/series", base_url=self.origin, query_string=params)

    def test_frame_page_scope_and_write_boundaries(self):
        self.assertEqual(self.app.test_client().get(self.path + "/series", base_url=self.origin).status_code, 401)
        self.assertEqual(self.series(self.path.rsplit("/", 1)[0] + "/" + "0" * 64).status_code, 409)
        self.assertEqual(self.series(event_id="another-event").status_code, 404)
        self.assertEqual(self.series(start_frame=200, end_frame=800).status_code, 400)
        self.assertEqual(self.series(start_frame=200).status_code, 400)
        self.assertEqual(self.series(limit=101).status_code, 400)
        self.assertEqual(self.series(offset=2**32).status_code, 400)
        first = self.series(start_frame=200, end_frame=210, limit=2).get_json()
        self.assertEqual(first["total"], 11)
        self.assertEqual([row["world_frame"] for row in first["samples"]], [200, 201])
        second = self.series(start_frame=200, end_frame=210, offset=2, limit=2).get_json()
        self.assertEqual([row["world_frame"] for row in second["samples"]], [202, 203])
        self.assertEqual(first["manifest_sha256"], self.path.split("/")[-1])
        self.assertGreaterEqual(self.client.post(self.path + "/series", base_url=self.origin, json={}).status_code, 400)

    def test_speed_control_and_event_clocks_join_without_filling_gaps(self):
        response = self.series(start_frame=200, end_frame=210, event_id=COLLISION)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()
        self.assertEqual(set(data["metrics"]), set(METRICS))
        self.assertEqual(data["marker_types"], list(MARKER_TYPES))
        samples = {row["world_frame"]: row for row in data["samples"]}
        at = samples[205]
        self.assertEqual((at["simulation_time_us"], at["route_time_us"]), (12250000, 2250000))
        self.assertEqual((at["applied_prediction_id"], at["applied_control_id"]), ("pred:11", "ctl:12"))
        self.assertEqual(at["values"]["ego_speed"], {"value": 5, "source": "ego_snapshot", "missing_reason": None})
        self.assertEqual(at["values"]["steering"]["value"], 0.1)
        self.assertEqual(at["ego_world_xy_m"], [1, 0])
        for key in ("headway", "acceleration", "jerk", "cross_track_error", "route_progress"):
            self.assertIsNone(at["values"][key]["value"])
            self.assertTrue(at["values"][key]["missing_reason"])
        self.assertIsNone(samples[204]["values"]["ego_speed"]["value"])
        self.assertEqual(samples[210]["values"]["ego_speed"]["missing_reason"], "CPU fixture marks velocity unavailable")
        self.assertEqual({(r["basis"], r["world_frame"]) for r in data["markers"] if r["type"] == "official_failure"},
                         {("occurred", 205), ("first_observed", 205)})
        self.assertEqual(data["marker_status"]["exposure_start"], "marker_evidence_not_recorded")

    def test_candidate_series_limits_ttc_to_recorded_applicable_rows(self):
        data = self.series(start_frame=200, end_frame=210, event_id=CANDIDATE).get_json()
        self.assertEqual(data["actor_id"], 9)
        samples = {row["world_frame"]: row for row in data["samples"]}
        self.assertEqual([(row, samples[row]["values"]["ttc"]["value"]) for row in (200, 205, 206, 209)],
                         [(200, 0.5), (205, None), (206, 0.5), (209, None)])
        self.assertEqual(samples[200]["values"]["clearance"]["value"], 5)
        self.assertEqual(samples[209]["values"]["clearance"]["missing_reason"], "active scenario actor or snapshot not observed")
        self.assertEqual({(row["type"], row["world_frame"]) for row in data["markers"]},
                         {("scenario_activation", 200), ("candidate", 200), ("failure_detection", 206), ("event_end", 209)})

    def test_legacy_and_actual_infrastructure_errors_have_explicit_missing_values(self):
        old = self.series(self.old_path).get_json()
        sample = old["samples"][0]
        self.assertEqual(sample["values"]["ego_speed"]["missing_reason"], "snapshot_velocity_not_recorded")
        self.assertEqual(sample["values"]["steering"]["value"], 0.1)
        if self.infra.is_dir():
            path = "/api/pilot/76a878d7373d5cf1811ef93df9015fa8/000001-024f397619604905b9927e894d7259c5/" \
                   "24ffe5cd4efa1df0fd5f51d749456dd8c1f073060c3e38b377408cfe3e117680"
            response = self.series(path)
            self.assertEqual(response.status_code, 200)
            data = response.get_json()
            self.assertEqual(data["reason"], "infrastructure_error")
            self.assertEqual(data["samples"], [])
            self.assertEqual(set(data["marker_status"].values()), {"infrastructure_error"})
