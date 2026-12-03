"""CPU negatives for the evaluation boundary and split-clock feature exchange."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_feature_exchange import DATA_W2, DATA_W2_SHA, REVISION, VERSION, compare_exchange, version_data_anchors
from phase6_ingest import Conflict, EvaluationStore, FRAMES, PROJECT_ROOT, STREAMS, load_bundle
from store import Repository
from train import parse_pinned


def wire(row):
    return (json.dumps(row, sort_keys=True) + "\n").encode()


class EvaluationIntakeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix=".w3-unit-", dir=PROJECT_ROOT / ".phase6-data-w3-transfer")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.incoming = self.root / "incoming"
        self.eval_root = self.root / "evaluation"
        self.expert = self.root / "expert"
        for path in (self.incoming, self.eval_root, self.expert):
            path.mkdir()
        self.store = EvaluationStore(self.eval_root)
        self.scope = {"schema": "phase6/v0.1", "evaluation_batch_id": "batch-001",
                      "evaluation_run_id": "eval-fixture", "attempt_id": "attempt-001", "route_id": 17569}
        coordinates = {name: {"axes": axes, "unit": "m", "origin": name, "source": "unit fixture"}
                       for name, (axes, _) in FRAMES.items()}
        for name, (_, handedness) in FRAMES.items():
            if handedness:
                coordinates[name]["handedness"] = handedness
        coordinates["tfv6_plan_ego"].update(world_transform=None, world_transform_missing_reason="not observed")
        self.manifest = {**self.scope, "coordinate_frames": coordinates, "capture_state": "complete",
                         "data_role": "evaluation_only", "source_kind": "synthetic_producer_fixture"}
        self.records = {name: [] for name in STREAMS}
        for frame in (10, 11, 12):
            self.records["observations"].append({**self.scope, **self.clock(frame),
                "observation_id": f"obs:{frame}", "observation_state": "observed", "sensors": {},
                "ego_pose_missing_reason": "unavailable", "lane_missing_reason": "unavailable"})
        self.records["predictions"] = [
            {**self.scope, **self.clock(frame, "generated_"), "prediction_id": f"pred:{frame}",
             "observation_id": f"obs:{frame}", "planning": {
                 "frame": "tfv6_plan_ego", "route_xy_m": [[1.0, 0.1]], "waypoints_xy_m": [[0.5, 0.1]],
             }}
            for frame in (10, 11)
        ]
        ref = {"prediction_id": "pred:10", "provenance": "controller argument"}
        self.records["controls"] = [
            {**self.scope, **self.clock(10, "generated_"), "record_kind": "generated", "control_id": "ctl:10",
             "generated": {"throttle": 0.0}, "reference": ref},
            {**self.scope, **self.clock(11, "applied_"), "record_kind": "applied", "control_id": "ctl:10",
             **{key: value for key, value in self.clock(10, "generated_").items() if key != "world_frame"},
             "reference": deepcopy(ref), "applied": {"throttle": 0.0}, "applied_provenance": "unit fixture",
             "prediction_id": "pred:10", "prediction_age_us": 50_000, "prediction_fresh": False},
        ]
        self.records["official_events"] = [{**self.scope, **self.clock(11),
            "event_id": "off:criterion:1/event:1", "revision": 1, "original_event_key": "criterion:1/event:1",
            "event_type": "EXAMPLE", "criterion": "fixture", "first_seen_world_frame": 11,
            "first_seen_simulation_time_us": 550_000, "first_seen_route_time_us": 50_000,
            "occurred_world_frame": 10, "occurred_simulation_time_us": 500_000, "occurred_route_time_us": 0}]

    @staticmethod
    def clock(frame, prefix=""):
        return {"world_frame": frame, prefix + "simulation_time_us": frame * 50_000,
                prefix + "route_time_us": (frame - 10) * 50_000, prefix + "monotonic_time_ns": frame * 50_000_000}

    def seal(self):
        for name, rows in self.records.items():
            (self.incoming / f"{name}.jsonl").write_bytes(b"".join(map(wire, rows)))
        self.manifest["files"] = {}
        for name in STREAMS:
            filename = f"{name}.jsonl"
            data = (self.incoming / filename).read_bytes()
            self.manifest["files"][filename] = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
        raw = wire(self.manifest)
        (self.incoming / "manifest.json").write_bytes(raw)
        return sha256(raw).hexdigest()

    def test_import_retry_and_same_attempt_digest_conflict(self):
        expected = self.seal()
        first, created = self.store.ingest(self.incoming, expected)
        self.assertTrue(created)
        self.assertEqual(self.store.ingest(self.incoming, expected), (first, False))
        self.manifest["capture_state"] = "partial"
        with self.assertRaisesRegex(Conflict, "manifest changed"):
            self.store.ingest(self.incoming, self.seal())
        self.assertEqual(self.store.read("eval-fixture", "attempt-001", expected), first)

    def test_concurrent_import_has_one_writer(self):
        expected = self.seal()
        with ThreadPoolExecutor(max_workers=2) as jobs:
            results = list(jobs.map(lambda _: self.store.ingest(self.incoming, expected)[1], range(2)))
        self.assertEqual(sorted(results), [False, True])

    def test_missing_file_size_change_and_byte_change(self):
        expected = self.seal()
        path = self.incoming / "controls.jsonl"
        original = path.read_bytes()
        path.write_bytes(original[:-1])
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            load_bundle(self.incoming, expected)
        path.write_bytes(original.replace(b"ctl:10", b"ctl:11", 1))
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            load_bundle(self.incoming, expected)
        path.unlink()
        with self.assertRaisesRegex(ValueError, "staging file inventory"):
            load_bundle(self.incoming, expected)

    def test_traversal_and_symlink(self):
        self.seal()
        self.manifest["files"]["../controls.jsonl"] = self.manifest["files"].pop("controls.jsonl")
        raw = wire(self.manifest)
        (self.incoming / "manifest.json").write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "manifest file inventory"):
            load_bundle(self.incoming, sha256(raw).hexdigest())
        expected = self.seal()
        original = self.incoming / "controls.jsonl"
        sibling = self.root / original.name
        original.rename(sibling)
        original.symlink_to(sibling)
        with self.assertRaises(OSError):
            load_bundle(self.incoming, expected)

    def test_cross_attempt_and_cross_route_records(self):
        row = self.records["predictions"][0]
        for key, wrong in (("attempt_id", "attempt-002"), ("route_id", 999), ("evaluation_batch_id", "batch-002")):
            with self.subTest(key=key):
                row[key] = wrong
                with self.assertRaisesRegex(ValueError, "crosses evaluation identity"):
                    load_bundle(self.incoming, self.seal())
                row[key] = self.scope[key]

    def test_future_control_reference_and_event_clock(self):
        self.records["controls"][0]["reference"]["prediction_id"] = "pred:11"
        with self.assertRaisesRegex(ValueError, "unavailable prediction reference"):
            load_bundle(self.incoming, self.seal())
        self.records["controls"][0]["reference"]["prediction_id"] = "pred:10"
        self.records["official_events"][0]["occurred_route_time_us"] = 100
        with self.assertRaisesRegex(ValueError, "clock disagrees"):
            load_bundle(self.incoming, self.seal())

    def test_partial_observation_keeps_missing_reason(self):
        self.manifest["capture_state"] = "partial"
        row = self.records["observations"][-1]
        row.update(observation_state="dropped", observation_id=None, observation_missing_reason="no input")
        result = load_bundle(self.incoming, self.seal())
        self.assertEqual(result.summary()["capture_state"], "partial")
        row.pop("observation_missing_reason")
        with self.assertRaisesRegex(ValueError, "dropped observation lacks reason"):
            load_bundle(self.incoming, self.seal())

    def test_statistics_and_expert_namespaces_are_closed(self):
        expected = self.seal()
        summary = self.store.ingest(self.incoming, expected)[0].summary()
        self.assertFalse(summary["statistics_eligible"])
        self.assertFalse(summary["expert_eligible"])
        self.manifest["data_role"] = "expert"
        with self.assertRaisesRegex(ValueError, "dataset namespace rejected"):
            self.store.ingest(self.incoming, self.seal())
        with self.assertRaisesRegex(ValueError, "not registered"):
            parse_pinned(Repository(self.expert), "v0001", "research", expected, "train")

    def test_replay_auth_exact_frame_attempt_and_manifest(self):
        expected = self.seal()
        self.store.ingest(self.incoming, expected)
        creds = {"username": "test", "password_hash": generate_password_hash("unit-only"), "secret_key": "unit-only"}
        base = "https://review.example"
        prefix = f"/api/evaluation/eval-fixture/attempt-001/{expected}"
        client = create_app(self.expert, "test", creds, "verification", evaluation_root=self.eval_root).test_client()
        self.assertEqual(client.get(prefix, base_url=base).status_code, 401)
        self.assertEqual(client.post("/api/login", base_url=base,
                                    json={"username": "test", "password": "unit-only"}).status_code, 200)
        summary = client.get(prefix, base_url=base).get_json()
        self.assertEqual(summary["media"]["status"], "NOT_AVAILABLE")
        response = client.get(f"{prefix}/frames/11", base_url=base)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["applied_prediction_references"][0]["prediction_id"], "pred:10")
        self.assertEqual(response.get_json()["predictions"][0]["prediction_id"], "pred:11")
        self.assertEqual(client.get(f"{prefix}/frames/800", base_url=base).status_code, 404)
        self.assertEqual(client.get(prefix.replace("attempt-001", "attempt-002"), base_url=base).status_code, 404)
        self.assertEqual(client.get(prefix.replace(expected, "0" * 64), base_url=base).status_code, 409)
        self.assertEqual(client.post(prefix, base_url=base, json={}).status_code, 405)
        with self.assertRaisesRegex(ValueError, "separate verification storage"):
            create_app(self.expert, "test", creds, evaluation_root=self.eval_root)
        with self.assertRaisesRegex(ValueError, "separate verification storage"):
            create_app(self.expert, "test", creds, "verification", evaluation_root=self.expert)


class FeatureExchangeTests(unittest.TestCase):
    def test_data_v02_keeps_w2_bytes_and_separates_the_clocks(self):
        anchors = version_data_anchors()
        self.assertEqual(sha256(DATA_W2.read_bytes()).hexdigest(), DATA_W2_SHA)
        self.assertEqual(len(anchors["rows"]), 4)
        for item in anchors["rows"]:
            self.assertEqual(item["schema_version"], VERSION)
            self.assertEqual(item["dataset_revision"], REVISION)
            self.assertEqual(item["anchor_us"], item["observation_reference_time_us"])
            self.assertIsNone(item["event_reference_time_us"])
            self.assertTrue(item["event_reference_time_missing_reason"])
            self.assertNotIn("reference_time_us", item)

    def test_empty_train_delivery_cannot_report_comparison_success(self):
        with self.assertRaisesRegex(ValueError, "expected 30 TRAIN anchors and 450 features"):
            compare_exchange([], [], version_data_anchors()["rows"])


if __name__ == "__main__":
    unittest.main()
