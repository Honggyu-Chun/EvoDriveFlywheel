"""Frozen a669be49 tiers and authenticated replay regression."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_capture_browser import derive_browser_video
from phase6_frozen_sim import TIERS_COMMIT
from phase6_ingest import Conflict, TRANSFER_ROOT
from phase6_native_capture import CAPTURE_ROOT, NativeCaptureStore
from test_phase6_sim_export_check import FULL, SEALS

TIER_SEAL = "56c78527b4b85d62a6bf3ef227c51ab83737e89fd32a7b6f95c223e72e7ff4a8"


@unittest.skipUnless(os.environ.get("EVO_TEST_VIDEO_TIERS"), "requires the approved staged CPU video tiers")
class NativeVideoTiersTests(unittest.TestCase):
    def setUp(self):
        self.source = Path(os.environ["EVO_TEST_VIDEO_TIERS"])
        family = CAPTURE_ROOT / "cpu"
        family.mkdir(mode=0o700, parents=True, exist_ok=True)
        store = TemporaryDirectory(dir=family, prefix="tiers-tests-")
        tmp = TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="tiers-tests-")
        self.addCleanup(store.cleanup)
        self.addCleanup(tmp.cleanup)
        self.store = NativeCaptureStore(Path(store.name))
        self.tmp = Path(tmp.name)

    def ingest(self):
        return self.store.ingest(self.source, TIER_SEAL)

    def test_receiver_and_legacy_same_id_conflict(self):
        golden = os.environ.get("EVO_TEST_SIM_NATIVE")
        if golden:
            self.store.ingest(Path(golden) / FULL, SEALS[FULL])
            with self.assertRaises(Conflict):
                self.ingest()
        else:
            self.skipTest("requires legacy Full CPU bundle")

    def test_resealed_repeated_overview_and_wrong_calibration_rejected(self):
        changes = {
            "phase6-tiers/route-frames.jsonl": lambda row: row["capture"].update(repeated_frame=True),
            "phase6-tiers/calibration.json": lambda row: row.update(source="different calibration"),
        }
        for name, alter in changes.items():
            with self.subTest(name=name), TemporaryDirectory(dir=self.tmp) as scratch:
                bundle = Path(scratch) / "bundle"
                shutil.copytree(self.source, bundle)
                file, outer = bundle / name, bundle / "manifest.json"
                for item in (file, outer):
                    item.chmod(0o600)
                if name.endswith(".jsonl"):
                    data = file.read_bytes().splitlines(keepends=True)
                    row = json.loads(data[0])
                    alter(row)
                    raw = json.dumps(row).encode() + b"\n" + b"".join(data[1:])
                else:
                    row = json.loads(file.read_bytes())
                    alter(row)
                    raw = json.dumps(row).encode()
                manifest = json.loads(outer.read_bytes())
                previous = manifest["files"][name]["bytes"]
                manifest["payload_bytes"] += len(raw) - previous
                manifest["files"][name].update(bytes=len(raw), sha256=sha256(raw).hexdigest())
                envelope = json.dumps(manifest).encode()
                file.write_bytes(raw)
                outer.write_bytes(envelope)
                with self.assertRaisesRegex(ValueError, "frozen SIM verifier rejected"):
                    self.store.ingest(bundle, sha256(envelope).hexdigest())
        self.assertEqual(self.store.listing(0, 10)["total"], 0)

    def test_originals_roles_packs_controls_timing_and_authenticated_playback(self):
        receipt, created = self.ingest()
        self.assertTrue(created)
        self.assertEqual(self.ingest(), (receipt, False))
        self.assertEqual(receipt["producer_commit"], TIERS_COMMIT)
        self.assertEqual(receipt["bundle_bytes"], 382559)
        self.assertTrue(all(receipt["statistics"][key] is False for key in
                            ("expert_eligible", "final_statistics_eligible", "official_route_result_eligible")))
        run, attempt = receipt["evaluation_run_id"], receipt["attempt_id"]
        seal, _, bundle = self.store.read(run, attempt, TIER_SEAL)
        self.assertEqual(len(seal.files), 55)
        for name, item in seal.files.items():
            original = (self.source / name).read_bytes()
            self.assertEqual((bundle / name).read_bytes(), original)
            self.assertEqual((len(original), sha256(original).hexdigest()), (item["bytes"], item["sha256"]))

        expert = self.tmp / "expert"
        expert.mkdir()
        creds = {"username": "tiers-fixture", "password_hash": generate_password_hash("fixture"), "secret_key": "fixture"}
        app = create_app(expert, "tiers-fixture", creds, "verification", pilot_native_capture_root=self.store.root)
        public, reviewer = app.test_client(), app.test_client()
        origin = "https://tiers-test.invalid"
        path = f"/api/pilot/{run}/{attempt}/{TIER_SEAL}"
        login = reviewer.post("/api/login", base_url=origin, json={"username": "tiers-fixture", "password": "fixture"})
        self.assertEqual(login.status_code, 200)

        def get(url):
            result = reviewer.get(url, base_url=origin)
            self.assertEqual(result.status_code, 200)
            return result.get_json()

        videos = get(path + "/videos")
        self.assertCountEqual([item["role"] for item in videos["videos"]],
                              ["route_overview_video", "full_reference_video", "event_clip_video", "event_clip_video"])
        route = get(path + "/timeline/route_overview")
        self.assertEqual([(row["pts"], row["world_frame"]) for row in route["frames"]], [(0, 200), (250, 205), (500, 210)])
        self.assertEqual(route["frames"][1]["capture"]["missing_tiles"], ["rgb_6"])
        self.assertTrue(all(not row["capture"]["repeated_frame"] and not row["capture"]["synthetic_frame"] for row in route["frames"]))
        frame = get(route["frames"][1]["frame_url"])
        self.assertEqual(frame["observation"]["observation_id"], "obs:205")
        self.assertIn("pred:11", [p["prediction_id"] for p in frame["applied_prediction_references"]])

        camera = get(path + "/camera-clips")
        self.assertEqual(camera["total"], 2)
        self.assertEqual(len(get(get(path + "/events")["events"][0]["camera_clips_url"])["camera_clips"]), 1)
        self.assertEqual(camera["calibration"]["sha256"], seal.files["phase6-tiers/calibration.json"]["sha256"])
        for clip in camera["camera_clips"]:
            self.assertEqual(clip["state"], "partial")
            self.assertEqual(len(clip["packs"]), 3)
            pack = get(clip["packs"][1]["url"])
            self.assertEqual(pack["capture"]["applied_control"]["control_id"], "ctl:12")
            self.assertEqual(pack["capture"]["applied_control"]["prediction_id"], "pred:11")
            self.assertEqual(pack["capture"]["missing_cameras"], ["rgb_6"])
            image_url = pack["capture"]["cameras"]["rgb_2"]["image_url"]
            for resource in (image_url, pack["archive_url"], camera["calibration"]["url"]):
                self.assertEqual(public.get(resource, base_url=origin).status_code, 401)
            with reviewer.get(pack["archive_url"], base_url=origin) as archive:
                self.assertEqual(archive.mimetype, "application/zip")
                self.assertEqual((len(archive.data), sha256(archive.data).hexdigest()), (pack["bytes"], pack["sha256"]))
                with ZipFile(BytesIO(archive.data)) as zip_data, reviewer.get(image_url, base_url=origin) as picture:
                    self.assertEqual(picture.mimetype, "image/jpeg")
                    self.assertEqual(picture.data, zip_data.read("rgb_2.jpg"))
            self.assertEqual(reviewer.get(image_url.replace("rgb_2.jpg", "rgb_6.jpg"), base_url=origin).status_code, 404)
            self.assertEqual(reviewer.get(image_url.replace("rgb_2.jpg", "%2E%2E%2Fcalibration.json"), base_url=origin).status_code, 404)

        for vid in videos["videos"]:
            details, made = derive_browser_video(self.store, run, attempt, TIER_SEAL, vid["video_id"])
            self.assertTrue(made)
            self.assertLessEqual(details["gray_max_frame_mean_absolute_error"], 6)
        offers = get(path + "/videos")["videos"]
        self.assertEqual(sum(row["browser_derivative"]["verified_frames"] for row in offers), 21)
        for offer in offers:
            for resource in (offer["url"], offer["browser_url"]):
                self.assertEqual(public.get(resource, base_url=origin).status_code, 401)
                with reviewer.get(resource, base_url=origin, headers={"Range": "bytes=0-31"}) as ranged:
                    self.assertEqual(ranged.status_code, 206)
                    self.assertIn("no-store", ranged.headers["Cache-Control"])
        self.assertEqual(reviewer.get(path.replace(TIER_SEAL, SEALS[FULL]) + "/browser-videos/route_overview",
                                     base_url=origin).status_code, 409)
        self.assertEqual(reviewer.get(path + "/artifacts/../replay.sqlite", base_url=origin).status_code, 404)
