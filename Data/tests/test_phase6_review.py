"""Review history, exact evidence references and media isolation regressions."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from phase6_ingest import Conflict, EvaluationStore, INCOMING, WAVE4_ROOT
from phase6_review import HumanReviewStore, JUDGMENTS, event_context, frame_payload
from phase6_review_fixture import ATTEMPT, PASSWORD, RUN, USERNAME, build, fixture_app, wire


@unittest.skipUnless((INCOMING / "sim-synthetic-v01/manifest.json").is_file(), "Wave 3 SIM synthetic input is required")
class HumanFailureReviewTests(unittest.TestCase):
    def setUp(self):
        WAVE4_ROOT.mkdir(mode=0o700, exist_ok=True)
        if WAVE4_ROOT.resolve(strict=True) != WAVE4_ROOT:
            raise ValueError("Expected a direct Wave 4 directory")
        temp = TemporaryDirectory(prefix="unit-", dir=WAVE4_ROOT)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bundle, self.evaluation, self.expert, self.event = build(self.root / "state")
        self.base = f"/api/evaluation/{RUN}/{ATTEMPT}/{self.bundle.digest}"
        self.origin = "https://review.test"
        self.app = fixture_app(self.expert, self.evaluation)
        self.client = self.app.test_client()
        self.login(self.client)

    def login(self, client):
        self.assertEqual(client.post("/api/login", base_url=self.origin,
                                    json={"username": USERNAME, "password": PASSWORD}).status_code, 200)

    def payload(self, event=None, world=11, **changes):
        event = event or self.event
        context = event_context(self.bundle, event)
        return {"event_id": event, "event_revision": context["event"]["revision"],
                "manifest_sha256": self.bundle.digest, "expected_revision": 0, "judgment": "confirm",
                "evidence": frame_payload(self.bundle, world)["evidence_identity"] if world is not None else None,
                **changes}

    def request_review(self, body):
        return self.client.post(self.base + "/review", base_url=self.origin, json=body)

    def history(self, event=None):
        response = self.client.get(self.base + "/review", base_url=self.origin, query_string={"event_id": event or self.event})
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_append_only_records_use_exact_actor_and_previous_result(self):
        before = self.history()
        self.assertEqual((before["review_state"], before["evidence_state"]), ("UNREVIEWED", "partial"))
        source = self.bundle.payloads["automatic_diagnosis.json"]
        result = self.request_review(self.payload(reviewer="untrusted body user"))
        self.assertEqual(result.status_code, 201)
        first = result.get_json()
        self.assertEqual(first["reviewer"], USERNAME)
        self.assertTrue(first["reviewed_at_utc"].endswith("+00:00"))
        self.assertEqual(first["evidence"]["applied_references"], [{"control_id": "ctl:3", "prediction_id": "pred:1"}])
        result = self.request_review(self.payload(expected_revision=1, judgment="add_cause",
                                                  candidate_causes=["SPEED_PLANNING_SUSPECTED"]))
        self.assertEqual(result.status_code, 201)
        later = result.get_json()
        self.assertEqual(later["changes"]["judgment"], {"previous": "confirm", "current": "add_cause"})
        self.assertEqual(later["diagnosis_comparison"]["automatic_candidates"], ["CONTROL_SUSPECTED"])
        self.assertEqual(self.history()["history"][0], first)
        self.assertEqual(later["record_scope"], "synthetic_test")
        self.assertFalse(later["statistics_eligible"] or later["expert_eligible"])
        origin = self.client.get(self.base + "/evidence/automatic_diagnosis.json", base_url=self.origin)
        self.assertEqual(origin.data, source)
        db = HumanReviewStore(self.evaluation).path
        with sqlite3.connect(db) as conn:
            for sql in ("DELETE FROM human_reviews", "UPDATE human_reviews SET entry='edited'"):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    conn.execute(sql)

    def test_review_stale_manifest_event_and_concurrent_revisions(self):
        for problem in ({"manifest_sha256": "0" * 64}, {"event_revision": 100}):
            self.assertEqual(self.request_review(self.payload(**problem)).status_code, 409)
        path = self.base.replace(self.bundle.digest, "0" * 64) + "/review"
        self.assertEqual(self.client.post(path, base_url=self.origin, json=self.payload()).status_code, 409)
        body = self.payload()
        reviews = HumanReviewStore(self.evaluation)
        context = event_context(self.bundle, self.event)

        def append(_):
            try:
                return reviews.append(self.bundle, context, body, USERNAME)["review_revision"]
            except Conflict:
                return 409

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(append, range(2))), [1, 409])
        self.assertEqual(self.request_review(body).status_code, 409)
        self.assertEqual(len(self.history()["history"]), 1)

    def test_wrong_run_attempt_evidence_prediction_and_model_are_rejected(self):
        body = self.payload()
        for key, wrong in ((RUN, "different-model-run"), (ATTEMPT, "other-attempt")):
            response = self.client.post(self.base.replace(key, wrong) + "/review", base_url=self.origin, json=body)
            self.assertEqual(response.status_code, 404)
        wrong_prediction = deepcopy(body)
        wrong_prediction["evidence"]["applied_references"][0]["prediction_id"] = "pred:4"
        self.assertEqual(self.request_review(wrong_prediction).status_code, 400)
        wrong_observation = deepcopy(body)
        wrong_observation["evidence"]["observation_id"] = "obs:12"
        self.assertEqual(self.request_review(wrong_observation).status_code, 400)
        self.assertEqual(self.request_review(self.payload(world=14)).status_code, 400)
        self.assertEqual(self.request_review({**body, "event_id": "other-event"}).status_code, 404)
        self.assertEqual(self.history()["history"], [])

    def test_insufficient_evidence_and_unsaved_review_are_independent(self):
        event = "off:fixture_missing_evidence"
        before = self.history(event)
        self.assertEqual(set(before["judgments"]), set(JUDGMENTS))
        self.assertEqual((before["review_state"], before["evidence_state"]), ("UNREVIEWED", "insufficient"))
        self.assertIsNone(before["event"]["occurred_world_frame"])
        self.assertEqual(self.request_review(self.payload(event=event, world=None)).status_code, 400)
        result = self.request_review(self.payload(event=event, world=None, judgment="insufficient_evidence",
                                                  reason="synthetic event intentionally omits occurrence"))
        self.assertEqual(result.status_code, 201)
        self.assertEqual((self.history(event)["review_state"], self.history(event)["evidence_state"]), ("REVIEWED", "insufficient"))

    def test_remaining_section_66_judgments_are_recordable(self):
        options = (
            {"judgment": "partial_revision", "candidate_causes": ["TEMPORAL_PLANNING_SUSPECTED"]},
            {"judgment": "false_positive"},
            {"judgment": "missed_event", "reason": "separate synthetic anomaly in the cited frame"},
            {"judgment": "defer", "world": None},
        )
        for revision, option in enumerate(options):
            with self.subTest(judgment=option["judgment"]):
                result = self.request_review(self.payload(expected_revision=revision, **option))
                self.assertEqual(result.status_code, 201)
                self.assertEqual(result.get_json()["judgment"], option["judgment"])
        self.assertEqual(len(self.history()["history"]), len(options))

    def test_fixture_auth_range_read_only_mode_and_expert_boundary(self):
        video = self.base + "/evidence/fixture.mp4"
        self.assertEqual(self.app.test_client().get(video, base_url=self.origin, headers={"Range": "bytes=0-31"}).status_code, 401)
        response = self.client.get(video, base_url=self.origin, headers={"Range": "bytes=0-31"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.data, self.bundle.payloads["fixture.mp4"][:32])
        self.assertEqual(self.client.get(self.base + "/evidence/../manifest.json", base_url=self.origin).status_code, 404)
        passive = fixture_app(self.expert, self.evaluation, enabled=False).test_client()
        self.login(passive)
        self.assertEqual(passive.post(self.base + "/review", base_url=self.origin, json=self.payload()).status_code, 405)
        before = self.client.get("/api/versions", base_url=self.origin).get_json()
        self.assertEqual(self.request_review(self.payload()).status_code, 201)
        preview = self.client.post("/api/versions/preview", base_url=self.origin,
                                   json={"revision": 0, "splits": {RUN: "train"}})
        self.assertEqual(preview.status_code, 400)
        self.assertEqual(self.client.get("/api/versions", base_url=self.origin).get_json(), before)

    def test_resealed_false_pts_are_compared_to_decoded_video(self):
        path = self.root / "state/bundle"
        manifest_path = path / "manifest.json"
        mapping_path = path / "video_timeline.json"
        mapping = json.loads(mapping_path.read_bytes())
        mapping["time_base"][1] *= 2
        for frame in mapping["frames"]:
            frame["pts"] *= 2
        data = wire(mapping)
        mapping_path.write_bytes(data)
        manifest = json.loads(manifest_path.read_bytes())
        manifest["files"][mapping_path.name] = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
        raw = wire(manifest)
        manifest_path.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "Decoded fixture PTS"):
            EvaluationStore(self.evaluation).ingest(path, sha256(raw).hexdigest())


if __name__ == "__main__":
    unittest.main()
