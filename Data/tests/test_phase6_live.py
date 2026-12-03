"""Contract-only tests for large, sealed Pilot artifacts and read-only replay."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from dashboard import create_app
from phase6_ingest import Conflict, INCOMING
from phase6_live import (
    CARLA, FILES, FIXTURE_ROOT, INTAKE, PILOT_BUDGET, TEST, LiveStore, parse_intake, verify_producer_lock,
)
from phase6_live_fixture import seal_fixture, set_up, wire, write_stream


@unittest.skipUnless((INCOMING / "sim-synthetic-v01/manifest.json").is_file(), "Wave 3 CPU test input required")
class LivePilotTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(FIXTURE_ROOT.resolve(), FIXTURE_ROOT)
        FIXTURE_ROOT.mkdir(mode=0o700, exist_ok=True, parents=True)
        temp = TemporaryDirectory(prefix="live-unit-", dir=FIXTURE_ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "staging"
        self.evaluation = self.root / "evaluation"
        self.evaluation.mkdir()
        self.store = LiveStore(self.evaluation)

    def read_intake(self):
        return json.loads((self.source / INTAKE).read_bytes())

    def ingest(self, mode="lightweight", **kwargs):
        digest = set_up(self.source, mode=mode, **kwargs)
        receipt, created = self.store.ingest(self.source, digest)
        self.assertTrue(created)
        return digest, receipt

    def transform_row(self, rel, update):
        entries = [json.loads(line) for line in (self.source / rel).read_bytes().splitlines()]
        entries[0].update(update)
        write_stream(self.source, rel, entries)
        return seal_fixture(self.source, self.read_intake())

    def client(self, *, login=True):
        expert = self.root / "verification-expert"
        expert.mkdir(exist_ok=True)
        credentials = {"username": "fixture-only", "password_hash": generate_password_hash("test-only"), "secret_key": "test-only"}
        app = create_app(expert, "fixture-only", credentials, "verification", pilot_evaluation_root=self.evaluation)
        client = app.test_client()
        if login:
            self.assertEqual(client.post("/api/login", base_url="https://test.example",
                                         json={"username": "fixture-only", "password": "test-only"}).status_code, 200)
        return client

    def test_large_streams_verified_without_path_read_bytes_plus_real_pts_and_range(self):
        digest = set_up(self.source, mode="triggered", large=True)
        video = "capture/media/clip-1/video.mp4"
        pts = "capture/media/clip-1/pts.jsonl"
        for rel in (video, FILES["observations"]):
            self.assertGreater((self.source / rel).stat().st_size, 4 * 1024 ** 2)
        with patch.object(Path, "read_bytes", side_effect=AssertionError("whole-file read in intake")):
            receipt, created = self.store.ingest(self.source, digest)
            self.assertTrue(created)
            self.assertEqual(self.store.ingest(self.source, digest), (receipt, False))
        self.assertEqual(receipt["records"]["observations"], 5)
        self.assertEqual(receipt["records"]["evidence"], 1)
        self.assertEqual(receipt["media"]["clips"]["clip-1"]["encoded_frames_verified"], 5)
        self.assertEqual(receipt["media"]["clips"]["clip-1"]["last_pts_us"], 200000)
        self.assertEqual(receipt["source_kind"], TEST)
        self.assertEqual(receipt["statistics_reason"], "CPU_CONTRACT_FIXTURE")
        self.assertFalse(receipt["expert_eligible"] or receipt["statistics_eligible"])
        base = f"/api/pilot/fixture-live-run/attempt-1/{digest}"
        origin = "https://test.example"
        url = f"{base}/artifacts/{video}"
        unauthenticated = self.client(login=False).get(url, base_url=origin, headers={"Range": "bytes=200-299"})
        self.assertEqual(unauthenticated.status_code, 401)
        client = self.client()
        authorized = client.get(url, base_url=origin, headers={"Range": "bytes=5000000-5000099"})
        self.assertEqual(authorized.status_code, 206)
        self.assertEqual(authorized.data, (self.source / video).read_bytes()[5000000:5000100])
        authorized.close()
        summary = client.get(base, base_url=origin).get_json()
        self.assertEqual(summary["artifacts"][pts]["role"], "video_pts")
        self.assertEqual(summary["official"]["status"], "Failed - Agent blocked")
        lookup = client.get(base + "/frames/11", base_url=origin).get_json()
        self.assertEqual(lookup["applied_prediction_references"][0]["prediction_id"], "pred:1")
        self.assertEqual(client.get(base + "/frames/1234", base_url=origin).status_code, 404)
        self.assertEqual(client.get(base.replace(digest, "0" * 64), base_url=origin).status_code, 409)
        self.assertEqual(client.get(base + "/artifacts/../data-receipt.json", base_url=origin).status_code, 404)

    def test_lightweight_and_partial_and_absent_keep_distinct_missing_reasons(self):
        digest, light = self.ingest(attempt="lightweight")
        self.assertEqual((light["execution_state"], light["capture_state"], light["media"]["state"]),
                         ("completed", "complete", "not_enabled_lightweight"))
        self.assertEqual(light["official"]["status"], "Failed - Agent blocked")
        self.assertEqual(self.store.ingest(self.source, digest)[1], False)
        for mode, execution, state in (("partial", "interrupted", "interrupted"), ("absent", "error", "execution_error")):
            with self.subTest(mode=mode):
                self.source = self.root / mode
                _, result = self.ingest(mode=mode, attempt=mode)
                self.assertEqual((result["capture_state"], result["execution_state"], result["media"]["state"]),
                                 (mode, execution, state))
                self.assertIsNone(result["official"])
                self.assertIn("reason", result["missing_roles"]["official_evaluation"])
                self.assertIn("controls", result["missing_roles"])

    def test_hash_size_and_nested_path_guards(self):
        expected = set_up(self.source)
        path = self.source / FILES["predictions"]
        raw = path.read_bytes()
        path.write_bytes(raw[:-1])
        with self.assertRaisesRegex(ValueError, "artifact size mismatch"):
            self.store.ingest(self.source, expected)
        path.write_bytes(raw.replace(b"pred:1", b"pred:2", 1))
        with self.assertRaisesRegex(ValueError, "artifact hash mismatch"):
            self.store.ingest(self.source, expected)
        path.unlink()
        copy = self.root / "alternate.jsonl"
        copy.write_bytes(raw)
        path.symlink_to(copy)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            self.store.ingest(self.source, expected)
        meta = self.read_intake()
        meta["files"]["capture/../observations.jsonl"] = meta["files"].pop(FILES["observations"])
        value = wire(meta)
        with self.assertRaisesRegex(ValueError, "unsafe intake file path"):
            parse_intake(value, sha256(value).hexdigest())

    def test_missing_media_commitment_wrong_role_and_no_reason_are_rejected(self):
        set_up(self.source, mode="triggered")
        original = self.read_intake()
        for edit, error in (
            (lambda m: m["files"]["capture/media/clip-1/video.mp4"].update(role="evidence"), "file role"),
            (lambda m: m["files"].pop("capture/media/clip-1/pts.jsonl"), "requires its PTS"),
        ):
            meta = deepcopy(original)
            edit(meta)
            raw = wire(meta)
            with self.assertRaisesRegex(ValueError, error):
                parse_intake(raw, sha256(raw).hexdigest())
        self.source = self.root / "lightweight"
        set_up(self.source)
        meta = self.read_intake()
        meta["missing_roles"]["media"]["reason"] = ""
        raw = wire(meta)
        with self.assertRaisesRegex(ValueError, "missing reason required"):
            parse_intake(raw, sha256(raw).hexdigest())

    def test_same_attempt_cannot_change_seal_or_replay_tampered_media(self):
        expected, _ = self.ingest(mode="triggered")
        meta = self.read_intake()
        meta["transport_note"] = "a different package seal"
        raw = wire(meta)
        (self.source / INTAKE).write_bytes(raw)
        with self.assertRaisesRegex(Conflict, "seal changed"):
            self.store.ingest(self.source, sha256(raw).hexdigest())
        _, _, folder = self.store.read("fixture-live-run", "attempt-1", expected)
        file = folder / "capture/media/clip-1/video.mp4"
        file.chmod(0o600)
        with file.open("ab") as damaged:
            damaged.write(b"changed")
        url = f"/api/pilot/fixture-live-run/attempt-1/{expected}/artifacts/capture/media/clip-1/video.mp4"
        self.assertEqual(self.client().get(url, base_url="https://test.example").status_code, 409)

    def test_run_attempt_candidate_frame_evidence_and_encoded_pts_cross_checks(self):
        cases = (
            (FILES["observations"], {"attempt_id": "another-attempt"}, "cross Run, Attempt or route"),
            (FILES["candidates"], {"prediction_id": "pred:missing"}, "Candidate Prediction"),
            (FILES["evidence"], {"start_simulation_time_us": 9999}, "evidence clock"),
            ("capture/media/clip-1/pts.jsonl", {"pts": 1}, "differs from actual encoded"),
            ("capture/media/clip-1/pts.jsonl", {"observation_id": "other-observation"}, "observation identity mismatch"),
        )
        for index, (file, change, error) in enumerate(cases):
            with self.subTest(change=change):
                self.source = self.root / f"staging-{index}"
                set_up(self.source, mode="triggered")
                expected = self.transform_row(file, change)
                with self.assertRaisesRegex(ValueError, error):
                    self.store.ingest(self.source, expected)

    def test_carla_descriptor_needs_producer_lock_and_cannot_relabel_cpu_bytes(self):
        set_up(self.source)
        meta = self.read_intake()
        meta.update(source_kind=CARLA, contract_under_test=None, producer_commit="c" * 40)
        raw = wire(meta)
        intake = parse_intake(raw, sha256(raw).hexdigest())
        with self.assertRaisesRegex(ValueError, "pinned producer lock"):
            verify_producer_lock(intake, None, None)
        (self.source / INTAKE).write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "storage and intake provenance differ"):
            self.store.ingest(self.source, intake.sha256)

    def test_declared_and_cumulative_budget(self):
        digest, existing = self.ingest()
        meta = self.read_intake()
        meta["files"][FILES["observations"]]["bytes"] = PILOT_BUDGET
        raw = wire(meta)
        with self.assertRaisesRegex(ValueError, "byte budget"):
            parse_intake(raw, sha256(raw).hexdigest())
        self.source = self.root / "retry-attempt"
        next_sha = set_up(self.source, attempt="second-attempt")
        incoming = parse_intake((self.source / INTAKE).read_bytes(), next_sha)
        with patch("phase6_live.PILOT_BUDGET", existing["total_source_bytes"] + incoming.total_bytes - 1):
            with self.assertRaisesRegex(ValueError, "cumulative Pilot byte budget"):
                self.store.ingest(self.source, next_sha)
        self.assertEqual(self.store.read("fixture-live-run", "attempt-1", digest)[1], existing)
