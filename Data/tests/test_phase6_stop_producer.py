"""Exercise the frozen stop verifier against CPU capture bytes only."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from phase6_frozen_sim import STOP_COMMIT, verify_capture
from phase6_ingest import TRANSFER_ROOT
from phase6_live import TEST
from phase6_native_capture import CAPTURE_ROOT, NativeCaptureStore
from test_phase6_sim_export_check import FULL, LIGHT, SEALS


def encoded(document):
    return (json.dumps(document, separators=(",", ":"), allow_nan=False) + "\n").encode()


def velocity_fixture(donor, bundle, *, velocities=None, second=None):
    # New CPU-only fixture. Donor files stay read-only; it never enters a CARLA store.
    shutil.copytree(donor, bundle)
    outer = bundle / "manifest.json"
    inner = bundle / "phase6/manifest.json"
    observations = bundle / "phase6/observations.jsonl"
    run_path = bundle / "run.json"
    for path in (outer, inner, observations, run_path):
        path.chmod(0o600)
    manifest, capture, run = (json.loads(path.read_bytes()) for path in (outer, inner, run_path))
    run["fixture_provenance"] += " · CPU snapshot velocity contract test, no live measurement"
    run_bytes = encoded(run)
    run_path.write_bytes(run_bytes)
    observations_rows = [json.loads(line) for line in observations.read_bytes().splitlines()]
    velocities = ({row["world_frame"]: ([0.2, 0.1, 0.0] if idx == 0 else None)
                   for idx, row in enumerate(observations_rows[:2])} if velocities is None else velocities)
    changed = []
    for idx, row in enumerate(item for item in observations_rows if item["world_frame"] in velocities):
        value = velocities[row["world_frame"]]
        changed.append(row)
        sample = {
            "ego_actor_id": 17, "coordinate_frame": "carla_world", "unit": "m/s",
            "source": "CARLA WorldSnapshot.find(ego_actor_id).get_velocity()",
            "xyz_mps": value,
            "missing_reason": "CPU fixture marks velocity unavailable" if value is None else None,
            **{key: row[key] for key in ("world_frame", "simulation_time_us", "route_time_us")},
        }
        if idx == 1 and second:
            sample.update(second)
        row.update(ego_pose_missing_reason=None, ego_pose={
            "frame": "carla_world", "actor_frame": "carla_ego_actor", "actor_origin_xyz_m": [idx, 0, 0],
            "bbox_center_xyz_m": [idx, 0, 0], "pitch_yaw_roll_deg": [0, 0, 0],
            "provenance": "pose fixture for CPU contract test", "snapshot_velocity": sample,
        })
    data = b"".join(encoded(row) for row in observations_rows)
    observations.write_bytes(data)
    capture["files"]["observations.jsonl"] = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
    capture_bytes = encoded(capture)
    inner.write_bytes(capture_bytes)
    for name, raw in (("run.json", run_bytes), ("phase6/manifest.json", capture_bytes), ("phase6/observations.jsonl", data)):
        spec = manifest["files"][name]
        manifest["payload_bytes"] += len(raw) - spec["bytes"]
        spec.update(bytes=len(raw), sha256=sha256(raw).hexdigest())
    raw = encoded(manifest)
    outer.write_bytes(raw)
    return bundle, sha256(raw).hexdigest(), changed


@unittest.skipUnless(os.environ.get("EVO_TEST_SIM_NATIVE"), "requires the approved CPU capture goldens")
class StopProducerCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.goldens = Path(os.environ["EVO_TEST_SIM_NATIVE"])
        temp = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="stop-producer-fixture-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_frozen_stop_verifier_preserves_legacy_cpu_full_and_light(self):
        cases = [(self.goldens / sample, SEALS[sample]) for sample in (FULL, LIGHT)]
        if path := os.environ.get("EVO_TEST_VIDEO_TIERS"):
            bundle = Path(path)
            cases.append((bundle, sha256((bundle / "manifest.json").read_bytes()).hexdigest()))
        for bundle, digest in cases:
            with self.subTest(bundle=bundle.name):
                result = verify_capture(bundle, digest, self.root, fixture=True, producer=STOP_COMMIT)
                self.assertEqual(result["source_kind"], TEST)
                self.assertEqual(result["manifest_sha256"], digest)
                self.assertFalse(result["statistics"]["official_route_result_eligible"])
                self.assertFalse(result["statistics"]["final_statistics_eligible"])
                self.assertFalse(result["statistics"]["expert_eligible"])

    def velocity_fixture(self, case, *, second=None):
        return velocity_fixture(self.goldens / LIGHT, self.root / case, second=second)

    def test_optional_snapshot_velocity_round_trips_in_isolated_cpu_store(self):
        fixture, seal, observations = self.velocity_fixture("valid-velocity")
        home = CAPTURE_ROOT / "cpu"
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=home, prefix="stop-producer-contract-") as tmp:
            store = NativeCaptureStore(Path(tmp))
            receipt, created = store.ingest(fixture, seal, fixture_commit=STOP_COMMIT)
            self.assertTrue(created)
            self.assertEqual(store.ingest(fixture, seal, fixture_commit=STOP_COMMIT), (receipt, False))
            self.assertEqual(receipt["source_kind"], TEST)
            self.assertEqual(receipt["producer_commit"], STOP_COMMIT)
            self.assertFalse(receipt["statistics_eligible"] or receipt["public_result_eligible"] or receipt["expert_eligible"])
            _, _, folder = store.read(receipt["evaluation_run_id"], receipt["attempt_id"], seal)
            for row in observations:
                response = store.query(folder, receipt, "frame", row["world_frame"])
                self.assertEqual(response["observation"]["ego_pose"]["snapshot_velocity"], row["ego_pose"]["snapshot_velocity"])

    def test_resealed_velocity_bad_clock_actor_or_missing_reason_is_rejected(self):
        for case, changes, reason in (
            ("clock", {"route_time_us": 0}, "velocity clock"),
            ("actor", {"ego_actor_id": 18}, "velocity Actor changed"),
            ("missing", {"missing_reason": None}, "velocity or missing reason"),
        ):
            with self.subTest(case=case):
                fixture, seal, _ = self.velocity_fixture(case, second=changes)
                with self.assertRaisesRegex(ValueError, reason):
                    verify_capture(fixture, seal, self.root, fixture=True, producer=STOP_COMMIT)
