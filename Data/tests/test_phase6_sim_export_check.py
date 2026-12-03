import json
import os
from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from phase6_ingest import directory
from phase6_sim_export_check import TEST, check, manifest, native_role

FULL = "000001-00000000000000000000000000000001"
LIGHT = "000001-00000000000000000000000000000002"
SEALS = {
    FULL: "e92351250aa76bdea198de9f38861dbb05f93036497b74a72b61a911fe1b0f71",
    LIGHT: "ad35db41ed87feec15a141ec652176c4bf736677351d1d645eaad21f4a588384",
}


class NativePathTests(unittest.TestCase):
    def test_native_role_path_is_closed(self):
        self.assertEqual(native_role("phase6/observations.jsonl"), "observations_jsonl")
        self.assertEqual(native_role("phase6-evidence/reference-jpeg/200.jpg"), "full_reference_jpeg")
        self.assertEqual(native_role("phase6-evidence/drops.jsonl"), "capture_drop_journal")
        for path in ("../run.json", "phase6-evidence/other.mkv", "phase6-evidence/drop.jsonl"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                native_role(path)


@unittest.skipUnless(os.environ.get("EVO_TEST_SIM_NATIVE"), "requires the received native CPU pair")
class NativeCpuIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.source = Path(os.environ["EVO_TEST_SIM_NATIVE"])
        self.scratch = Path(os.environ["TMPDIR"])
        with directory(self.source), directory(self.scratch):
            pass

    def test_native_full_golden(self):
        result = check(self.source / FULL, SEALS[FULL], self.scratch)
        self.assertEqual(result["source_kind"], TEST)
        self.assertEqual(result["evidence"]["clip_media"], "partial")
        self.assertEqual(result["verified_video_packet_frames"]["reference.mkv"], 12)
        self.assertEqual(sorted(result["verified_video_packet_frames"].values()), [3, 3, 12])
        self.assertIs(result["statistics"]["expert_eligible"], False)
        self.assertIs(result["statistics"]["final_statistics_eligible"], False)

    def test_native_light_golden(self):
        result = check(self.source / LIGHT, SEALS[LIGHT], self.scratch)
        self.assertEqual(result["verified_video_packet_frames"], {})
        self.assertEqual(result["evidence"]["state"], "not_requested")
        for stream in ("exposures", "official_events"):
            self.assertEqual(result["telemetry"]["streams"][stream], "no_records")
            self.assertEqual(result["telemetry"]["records"][stream], 0)

    def test_wrong_seal_actual_claim_and_fixture_promotion_rejected(self):
        original = (self.source / FULL / "manifest.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            manifest(original, SEALS[LIGHT])
        actual = json.loads(original)
        actual["source_kind"] = "carla_evaluation"
        raw = json.dumps(actual).encode()
        with self.assertRaisesRegex(ValueError, "CPU contract fixtures only"):
            manifest(raw, sha256(raw).hexdigest())
        promoted = json.loads(original)
        promoted["statistics"]["final_statistics_eligible"] = True
        raw = json.dumps(promoted).encode()
        with self.assertRaisesRegex(ValueError, "cannot enter Expert or research"):
            manifest(raw, sha256(raw).hexdigest())

    def test_tampered_payload_rejected(self):
        with TemporaryDirectory(dir=self.scratch) as temp:
            bundle = Path(temp) / "bundle"
            shutil.copytree(self.source / LIGHT, bundle)
            payload = bundle / "run.json"
            raw = payload.read_bytes()
            payload.write_bytes(raw.replace(b'"cpu_contract_fixture"', b'"bad_contract_fixture"', 1))
            self.assertEqual(payload.stat().st_size, len(raw))
            with self.assertRaisesRegex(ValueError, "artifact hash mismatch"):
                check(bundle, SEALS[LIGHT], self.scratch)

    def reseal(self, bundle, path, updated):
        (bundle / path).write_bytes(updated)
        envelope = json.loads((bundle / "manifest.json").read_bytes())
        entry = envelope["files"][path]
        envelope["payload_bytes"] += len(updated) - entry["bytes"]
        entry.update(bytes=len(updated), sha256=sha256(updated).hexdigest())
        raw = json.dumps(envelope).encode()
        (bundle / "manifest.json").write_bytes(raw)
        return sha256(raw).hexdigest()

    def test_resealed_attempt_rejects_cross_run(self):
        with TemporaryDirectory(dir=self.scratch) as temp:
            bundle = Path(temp) / "bundle"
            shutil.copytree(self.source / LIGHT, bundle)
            attempt = json.loads((bundle / "attempt.json").read_bytes())
            attempt["evaluation_run_id"] = "wrong_run"
            seal = self.reseal(bundle, "attempt.json", json.dumps(attempt).encode())
            with self.assertRaisesRegex(ValueError, "Run, Attempt, Route or provenance mismatch"):
                check(bundle, seal, self.scratch)

    def test_resealed_timeline_rejects_wrong_pts_and_wrong_applied_prediction(self):
        path = "phase6-evidence/reference-pts.jsonl"
        for field, error in (("pts", "encoded PTS"), ("prediction", "wrong applied Control or Prediction")):
            with self.subTest(field=field), TemporaryDirectory(dir=self.scratch) as temp:
                bundle = Path(temp) / "bundle"
                shutil.copytree(self.source / FULL, bundle)
                rows = (bundle / path).read_bytes().splitlines(keepends=True)
                row = json.loads(rows[0])
                if field == "pts":
                    row["pts"] = 1
                else:
                    row["capture"]["applied_control"]["prediction_id"] = "pred:missing"
                rows[0] = json.dumps(row).encode() + b"\n"
                seal = self.reseal(bundle, path, b"".join(rows))
                with self.assertRaisesRegex(ValueError, error):
                    check(bundle, seal, self.scratch)
