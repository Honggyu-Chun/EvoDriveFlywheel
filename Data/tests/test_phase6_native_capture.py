"""Frozen CPU capture integration and native replay negative tests."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_capture_browser import derive_browser_video
from phase6_ingest import Conflict, INCOMING, TRANSFER_ROOT, load_bundle
from phase6_live import CARLA, TEST
from phase6_native_capture import CAPTURE_ROOT, NativeCaptureStore, enforce_role_budget
from test_phase6_sim_export_check import FULL, LIGHT, SEALS


class CaptureBudgetTests(unittest.TestCase):
    def test_file_and_group_caps_allow_large_native_streams(self):
        mib = 1024**2
        enforce_role_budget({"phase6/observations.jsonl": {"role": "observations_jsonl", "bytes": 13 * mib}})
        with self.assertRaisesRegex(ValueError, "telemetry size cap"):
            enforce_role_budget({"phase6/observations.jsonl": {"role": "observations_jsonl", "bytes": 64 * mib},
                                 "phase6/predictions.jsonl": {"role": "predictions_jsonl", "bytes": 1}})
        with self.assertRaisesRegex(ValueError, "JPEG per-file cap"):
            enforce_role_budget({"x": {"role": "event_clip_jpeg", "bytes": 64 * 1024 + 1}})


@unittest.skipUnless(os.environ.get("EVO_TEST_SIM_NATIVE"), "requires the received frozen CPU archives")
class NativeCaptureTests(unittest.TestCase):
    def setUp(self):
        self.reference = Path(os.environ["EVO_TEST_SIM_NATIVE"])
        family = CAPTURE_ROOT / "cpu"
        family.mkdir(mode=0o700, parents=True, exist_ok=True)
        cpu = TemporaryDirectory(dir=family, prefix="capture-tests-")
        scratch = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="capture-tests-")
        self.addCleanup(cpu.cleanup)
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.store = NativeCaptureStore(Path(cpu.name))

    def ingest(self, sample):
        return self.store.ingest(self.reference / sample, SEALS[sample])

    def test_native_receipts_keep_original_bytes_and_provenance(self):
        for sample, size in [(FULL, 207674), (LIGHT, 46379)]:
            receipt, created = self.ingest(sample)
            self.assertTrue(created)
            self.assertEqual(self.ingest(sample), (receipt, False))
            self.assertEqual(receipt["source_kind"], TEST)
            self.assertEqual(receipt["bundle_bytes"], size)
            self.assertTrue(all(receipt[key] is False for key in ("statistics_eligible", "public_result_eligible", "expert_eligible")))
            seal, _, folder = self.store.read(receipt["evaluation_run_id"], sample, SEALS[sample])
            for name, metadata in seal.files.items():
                raw = (folder / name).read_bytes()
                self.assertEqual(raw, (self.reference / sample / name).read_bytes())
                self.assertEqual(sha256(raw).hexdigest(), metadata["sha256"])
            with self.assertRaisesRegex(ValueError, "Pilot source"):
                load_bundle(folder, seal.digest)
        self.assertEqual(self.store.listing(0, 100)["total"], 2)

    def test_resealed_same_id_and_cumulative_budget(self):
        self.ingest(LIGHT)
        with patch("phase6_native_capture.PILOT_BUDGET", 46379):
            with self.assertRaisesRegex(ValueError, "cumulative Pilot"):
                self.ingest(FULL)
        changed = self.scratch / "changed"
        shutil.copytree(self.reference / LIGHT, changed)
        manifest = changed / "manifest.json"
        raw = manifest.read_bytes() + b" "
        manifest.write_bytes(raw)
        with self.assertRaises(Conflict):
            self.store.ingest(changed, sha256(raw).hexdigest())
        empty = changed / "undeclared"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "undeclared intake directory"):
            self.store.ingest(changed, sha256(raw).hexdigest())

    def test_actual_and_fixture_storage_require_independent_attestation(self):
        real_family = CAPTURE_ROOT / "carla"
        real_family.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(dir=real_family, prefix="capture-tests-") as temp:
            real = NativeCaptureStore(Path(temp))
            self.assertEqual(real.kind, CARLA)
            original = INCOMING / "sim-smoke-aa18f4a3-27529"
            if original.exists():
                seal = sha256((original / "manifest.json").read_bytes()).hexdigest()
                with self.assertRaisesRegex(ValueError, "independently attested"):
                    real.ingest(original, seal)
                with self.assertRaisesRegex(ValueError, "provenance differ"):
                    self.store.ingest(original, seal)
        with self.assertRaisesRegex(ValueError, "cannot carry a real Producer lock"):
            self.store.ingest(self.reference / FULL, SEALS[FULL], lock_path=self.scratch / "absent", lock_sha="f" * 64)

    def app_for(self):
        expert = self.scratch / "expert"
        expert.mkdir()
        creds = {"username": "fixture-user", "password_hash": generate_password_hash("fixture"), "secret_key": "fixture"}
        with self.assertRaisesRegex(ValueError, "separate verification"):
            create_app(expert, "fixture-user", creds, pilot_native_capture_root=self.store.root)
        return create_app(expert, "fixture-user", creds, "verification", pilot_native_capture_root=self.store.root)

    def test_native_queues_timeline_identify_applied_control_and_private_range(self):
        full, _ = self.ingest(FULL)
        light, _ = self.ingest(LIGHT)
        app = self.app_for()
        client = app.test_client()
        origin = "https://capture-test.invalid"
        prefix = f"/api/pilot/{full['evaluation_run_id']}/{FULL}/{SEALS[FULL]}"
        no_video = f"/api/pilot/{light['evaluation_run_id']}/{LIGHT}/{SEALS[LIGHT]}"
        reference = "phase6-evidence/reference.mkv"
        raw_rgb = "phase6-evidence/reference-jpeg/200.jpg"
        movie = f"{prefix}/artifacts/{reference}"
        queue = "/api/pilot/native-captures"
        for path in (queue, movie, prefix + "/timeline/reference/0", prefix + "/frames/200", prefix + "/artifacts/" + raw_rgb):
            self.assertEqual(client.get(path, base_url=origin).status_code, 401)
        self.assertEqual(client.post("/api/login", base_url=origin, json={"username": "fixture-user", "password": "fixture"}).status_code, 200)
        with client.get(movie, base_url=origin, headers={"Range": "bytes=5-20"}) as ranged:
            self.assertEqual(ranged.status_code, 206)
            self.assertEqual(ranged.data, (self.reference / FULL / reference).read_bytes()[5:21])
            self.assertIn("private", ranged.headers["Cache-Control"])
            self.assertIn("no-store", ranged.headers["Cache-Control"])
        with client.get(prefix + "/artifacts/" + raw_rgb, base_url=origin) as rgb:
            self.assertEqual(rgb.mimetype, "image/jpeg")
        listing = client.get(queue + "?limit=1", base_url=origin).get_json()
        self.assertEqual((listing["total"], len(listing["attempts"])), (2, 1))
        self.assertEqual(client.get(queue + "?limit=101", base_url=origin).status_code, 400)
        self.assertEqual(client.get(prefix + "?limit=1", base_url=origin).get_json()["artifact_count"], 40)
        events = client.get(prefix + "/events", base_url=origin).get_json()
        self.assertEqual(events["total"], 2)
        self.assertEqual({item["event_id"] for item in events["events"]},
                         {"candidate:9:2000000", "off:criterion:1/event:1"})
        video_queue = client.get(prefix + "/videos", base_url=origin).get_json()
        self.assertEqual(video_queue["total"], 3)
        for video in video_queue["videos"]:
            video_id = video["video_id"]
            details, created = derive_browser_video(self.store, full["evaluation_run_id"], FULL, SEALS[FULL], video_id)
            self.assertTrue(created)
            self.assertEqual(details["verified_frames"], 12 if video_id == "reference" else 3)
            self.assertEqual(derive_browser_video(self.store, full["evaluation_run_id"], FULL, SEALS[FULL], video_id), (details, False))
        offered = client.get(prefix + "/videos", base_url=origin).get_json()["videos"]
        browser = next(row for row in offered if row["video_id"] == "reference")["browser_url"]
        self.assertEqual(app.test_client().get(browser, base_url=origin).status_code, 401)
        with client.get(browser, base_url=origin, headers={"Range": "bytes=0-23"}) as derivative:
            self.assertEqual(derivative.status_code, 206)
            self.assertEqual(derivative.mimetype, "video/mp4")
            self.assertIn(b"ftyp", derivative.data)
        first = client.get(prefix + "/timeline/reference/0", base_url=origin).get_json()["frame"]
        self.assertEqual((first["pts"], first["world_frame"]), (0, 200))
        frame = client.get(first["frame_url"], base_url=origin).get_json()
        self.assertEqual(frame["observation"]["observation_id"], first["capture"]["observation_id"])
        applied = [control for control in frame["controls"] if control["record_kind"] == "applied"]
        self.assertEqual(applied[0]["control_id"], first["capture"]["applied_control"]["control_id"])
        self.assertEqual(frame["applied_prediction_references"][0]["prediction_id"], applied[0]["prediction_id"])
        self.assertEqual(client.get(prefix + "/timeline/reference?limit=2", base_url=origin).get_json()["total"], 12)
        self.assertEqual(client.get(no_video + "/videos", base_url=origin).get_json()["total"], 0)
        for path in (no_video + "/timeline/reference", prefix + "/timeline/reference/9999", prefix + "/frames/9999",
                     prefix + "/artifacts/../replay.sqlite", prefix + "/artifacts/producer-lock.json"):
            self.assertEqual(client.get(path, base_url=origin).status_code, 404)
        self.assertEqual(client.get(prefix.replace(SEALS[FULL], "0" * 64), base_url=origin).status_code, 409)
