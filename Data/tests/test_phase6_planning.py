"""Check planning projections against the independently sealed SIM v2 handoff."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_ingest import TRANSFER_ROOT
from phase6_planning import prediction_precedes_control

REFERENCE = TRANSFER_ROOT / "reference"
ASYMMETRIC = "sim-planning-asymmetric-09961cf4"
BASELINE = "sim-planning-controller-a667eaa0"
HANDOFFS = {
    ASYMMETRIC: "cb2b001fb87e0fc0e284c84a1a62caafd83c26262769e016341340e049046f52",
    BASELINE: "17d7fb4d7c73a356c6e5dec394db839de53b2f28e681e15a7b828cfe063e7da9",
}
ORIGIN = "https://planning-fixture.test"
ENV = ("EVO_UI_PLANNING", "EVO_UI_PLANNING_BASELINE", "EVO_UI_INFRA")


def checked(path, digest, size=None):
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest or size is not None and len(data) != size:
        raise AssertionError("handed-off report SHA/length mismatch")
    return json.loads(data)


class PlanningClockTests(unittest.TestCase):
    def test_reuse_allows_distinct_prediction_controller_and_application_clocks(self):
        prediction = {"world_frame": 101, "generated_monotonic_time_ns": 501, "generated_simulation_time_us": 5_050_000}
        anchor = {"world_frame": 102, "simulation_time_us": 5_100_000}
        control = {"generated_monotonic_time_ns": 512, "applied_monotonic_time_ns": 515,
                   "generated_simulation_time_us": 5_100_000, "prediction_age_us": 50000, "prediction_fresh": False}
        self.assertTrue(prediction_precedes_control(prediction, control, anchor))
        self.assertFalse(prediction_precedes_control(prediction, dict(control, generated_monotonic_time_ns=500), anchor))
        self.assertFalse(prediction_precedes_control(prediction, dict(control, prediction_age_us=0), anchor))


@unittest.skipUnless(all(os.environ.get(key) for key in ENV), "requires the two isolated planning sources and existing infra receipts")
class PlanningProjectionTests(unittest.TestCase):
    def app(self, var):
        tmp = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="planning-review-")
        self.addCleanup(tmp.cleanup)
        app = create_app(Path(tmp.name), "fixture", {"username": "planning-fixture", "secret_key": "fixture-only",
                         "password_hash": generate_password_hash("fixture")}, "verification",
                         pilot_native_capture_root=Path(os.environ[var]), pilot_native_infra_root=Path(os.environ["EVO_UI_INFRA"]))
        client = app.test_client()
        self.assertEqual(client.post("/api/login", base_url=ORIGIN, json={"username": "planning-fixture", "password": "fixture"}).status_code, 200)
        return app, client

    @staticmethod
    def get(client, path):
        return client.get(path, base_url=ORIGIN)

    def json(self, client, path):
        response = self.get(client, path)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:500])
        return response.get_json()

    def reports(self, name):
        root = REFERENCE / name
        handoff = checked(root / "handoff.json", HANDOFFS[name])
        identity = handoff["identity"]
        digest = handoff["source_manifest_sha256"]
        return (f"/api/pilot/{identity['evaluation_run_id']}/{identity['attempt_id']}/{digest}",
                {item["file"]: checked(root / item["file"], item["sha256"], item["bytes"]) for item in handoff["artifacts"]})

    def compare_track(self, data, raw):
        self.assertEqual(data["state"], raw["state"])
        self.assertEqual(data["source"]["file_sha256"], raw["source"]["file_sha256"])
        self.assertEqual(data["value"]["frame"], raw["value"]["frame"])
        self.assertEqual(data["value"]["phase"], raw["value"]["availability_phase"])
        self.assertEqual(data["value"]["interpolated"], False)
        self.assertEqual(data["value"]["samples"], [
            {key: row[key] for key in ("world_frame", "simulation_time_us", "route_time_us", "observation_id")} |
            {"xyz_m": row["pose"]["actor_origin_xyz_m"] if row["pose"] else None,
             "monotonic_time_ns": sample["monotonic_time_ns"]}
            for row, sample in zip(raw["value"]["samples"], data["value"]["samples"])
        ])
        self.assertEqual(len(data["value"]["samples"]), len(raw["value"]["samples"]))

    def test_original_v2_values_sources_and_time_boundary_in_both_seals(self):
        for folder, env in ((ASYMMETRIC, ENV[0]), (BASELINE, ENV[1])):
            with self.subTest(source=folder):
                _, client = self.app(env)
                path, reports = self.reports(folder)
                context = self.json(client, path + "/planning")
                self.assertEqual(context["coordinate_frames"]["tfv6_plan_ego"]["axes"], ["forward", "right"])
                self.assertIsNone(context["coordinate_frames"]["tfv6_plan_ego"]["world_transform"])
                self.assertEqual(context["official_navigation_route"]["state"], "UNAVAILABLE")
                xml = context["official_route_keypoints"]
                self.assertEqual((xml["value"]["phase"], xml["source"]["file_sha256"]),
                                 ("static_pre_run", "9c709cf14fe9a0da13aa3a13ef6b3f2ab046d4116186f678cc5bc586477d95dc"))
                for frame in (101, 102):
                    report = reports[f"frame-replay-{frame}.json"]
                    datum = self.json(client, path + f"/frames/{frame}?planning=1")["planning"]
                    truth = report["frame_replay"]
                    self.assertEqual(datum["anchor"], {key: report["anchor"][key] for key in datum["anchor"]})
                    layers = datum["layers"]
                    applied = layers["applied_plan"]["value"]
                    predicted = layers["newly_generated_predictions"]["value"]
                    self.assertEqual(applied["control_id"], truth["applied_plan"]["value"]["control_id"])
                    self.assertEqual(applied["prediction_age_us"], truth["applied_plan"]["value"]["prediction_age_us"])
                    self.assertEqual(len(predicted), len(truth["newly_generated_predictions"]["value"]))
                    for actual, original in [(applied["prediction"], truth["applied_plan"]["value"]["prediction"]),
                                              *zip(predicted, truth["newly_generated_predictions"]["value"])]:
                        self.assertEqual(actual["prediction_id"], original["prediction_id"])
                        self.assertEqual(actual["input_observation"]["world_frame"], original["generated_clock"]["world_frame"])
                        for name in ("route_xy_m", "waypoints_xy_m"):
                            self.assertEqual(actual[name]["value"]["points"], original[name]["value"]["points"])
                            self.assertEqual(actual[name]["value"]["time_offsets_us"], original[name]["value"].get("time_offsets_us"))
                            self.assertEqual(actual[name]["source"]["file_sha256"], original[name]["source"]["file_sha256"])
                    channels = layers["controller_reference"]["value"]["channels"]
                    other = truth["controller_reference"]["value"]["channels"]
                    for key in channels:
                        expected_source = {name: value for name, value in other[key]["source"].items() if name != "actor_id"}
                        self.assertEqual({name: channels[key]["source"].get(name) for name in expected_source}, expected_source)
                        self.assertEqual(channels[key]["value"]["modality"], other[key]["value"]["modality"])
                        if key != "steer":
                            self.assertEqual(channels[key]["value"]["target_speed_mps"], other[key]["value"]["target_speed_mps"])
                    self.assertNotIn("retrospective_ego_track", layers)
                    self.assertTrue(all(layers[key]["state"] == "UNAVAILABLE" for key in
                                        ("expert_reference", "nearby_world_actors", "predicted_actor", "map_lane_geometry")))
                self.compare_track(layers["ego_observed_track"], reports["observation-102.json"]["at_observation"]["ego_observed_track"])
                projected = self.json(client, path + "/frames/102/retrospective-ego")
                self.assertEqual(projected["anchor"], datum["anchor"])
                self.compare_track(projected["retrospective_ego_track"], reports["retrospective-ego-102.json"]["retrospective_ego_track"])
                self.assertNotIn("layers", projected)

    def test_auth_exact_endpoints_and_infra_static_plan_separation(self):
        app, client = self.app(ENV[0])
        path, _ = self.reports(ASYMMETRIC)
        for endpoint in ("/planning", "/frames/102?planning=1", "/frames/102/retrospective-ego"):
            self.assertEqual(self.get(app.test_client(), path + endpoint).status_code, 401)
            self.assertEqual(self.get(client, path[:-64] + "f" * 64 + endpoint).status_code, 409)
        self.assertEqual(self.get(client, path + "/frames/106?planning=1").status_code, 404)
        self.assertEqual(self.get(client, path + "/frames/106/retrospective-ego").status_code, 404)
        self.assertEqual(self.get(client, path + "/frames/102?planning=1&planning=1").status_code, 400)
        self.assertEqual(self.get(client, path + "/frames/102/retrospective-ego?anchor=101").status_code, 400)
        scoped = self.json(client, path + "/frames/105/retrospective-ego")
        self.assertEqual(scoped["retrospective_ego_track"]["reason"], "future_ego_poses_not_recorded")
        batch = self.json(client, "/api/evaluation-catalog/overview")["batches"][0]
        entries = self.json(client, batch["routes_url"])["entries"]
        self.assertEqual((batch["counts"]["valid"], len(entries)), (0, 2))
        for item in entries:
            attempt = item["attempt"]
            fields = ("evaluation_run_id", "attempt_id", "manifest_sha256")
            base = "/api/pilot/" + "/".join(attempt[name] for name in fields)
            data = self.json(client, base + "/planning")
            self.assertEqual(data["reason"], "infrastructure_error")
            self.assertEqual(data["official_navigation_route"]["state"], "UNAVAILABLE")
            self.assertEqual(self.get(client, base + "/frames/102?planning=1").status_code, 404)
            self.assertEqual(self.get(client, base + "/frames/102/retrospective-ego").status_code, 404)
