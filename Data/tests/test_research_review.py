"""Exercise event decisions and the video contract on a detached sealed log."""

from fractions import Fraction
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import av
from werkzeug.security import generate_password_hash

from dashboard import create_app
from raw import read_json, sha256, write_json
from integrity import read_arrow
import review_media
from research_review import event_queue
from store import Repository


@unittest.skipUnless(os.environ.get("EVO_TEST_RAW"), "Set EVO_TEST_RAW to a sealed log with both Views")
class ResearchReviewTests(unittest.TestCase):
    def setUp(self):
        source = Path(os.environ["EVO_TEST_RAW"]).resolve()
        original_report = source.parent.parent / "quality_reports" / f"{source.name}.json"
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.collection = source.name
        self.raw = self.root / "raw" / source.name
        shutil.copytree(source, self.raw)
        self.path = self.root / "quality_reports" / f"{source.name}.json"
        self.path.parent.mkdir()
        self.report = read_json(original_report)
        self.client = create_app(self.root, "technical-test", {
            "username": "test",
            "password_hash": generate_password_hash("test-password"),
            "secret_key": "local-test-session",
        }, "verification").test_client()
        self.base = "https://review.example"
        self.prefix = f"/api/collection/{self.collection}"

    def login(self):
        result = self.post("/api/login", {"username": "test", "password": "test-password"})
        self.assertEqual(200, result.status_code)

    def post(self, path, body):
        return self.client.post(path, base_url=self.base, json=body)

    def decision(self, *, action, kind="episode", event=None, scene=None, judgment="normal", **bounds):
        return {
            "revision": self.revision(), "quality_hash": sha256(self.path),
            "action": action, "kind": kind, "event": event, "scene": scene,
            "judgment": judgment, **bounds,
        }

    def revision(self):
        repo = Repository(self.root)
        with repo.session() as db:
            return repo.revision(db)

    def test_two_event_findings_block_approval_until_each_is_resolved(self):
        passing = next(row for row in self.report["scenes"] if row["status"] == "PASS")
        peak = passing["anchor_us"]
        self.report["episode_status"] = "REVIEW"
        self.report["episode_checks"].append({
            "rule_id": "expert.official", "status": "REVIEW", "expected": "official criteria",
            "observed": "unlocated warning", "reason": "missing exact position",
        })
        self.report["review_intervals"] = [
            {"metric": "jerk_mps3", "time_us": peak, "start_us": peak, "end_us": peak,
             "value": 32, "threshold": 25, "actor_id": 122},
            {"metric": "deceleration_mps2", "time_us": peak, "start_us": peak, "end_us": peak,
             "value": -11, "threshold": -9},
        ]
        write_json(self.path, self.report)
        events = event_queue(self.report)
        event = next(item for item in events if item["peak_us"] == peak)
        untimed = next(item for item in events if item["peak_us"] is None)
        self.assertEqual(2, len(event["findings"]))
        self.assertIsNone(untimed["start_us"])
        self.login()
        endpoint = self.prefix + "/review-scope/"
        record = self.decision(action="record", kind="anchor", scene=passing["id"], event=event["id"])
        self.assertEqual(200, self.post(endpoint + "commit", record).status_code)
        approve = self.decision(action="approve", kind="scene", scene=passing["id"])
        self.assertEqual(0, self.post(endpoint + "preview", approve).json["count"])
        self.assertEqual(400, self.post(endpoint + "commit", approve).status_code)
        record = self.decision(action="record", kind="scene", scene=passing["id"], event=untimed["id"])
        self.assertEqual(200, self.post(endpoint + "commit", record).status_code)
        approve = self.decision(action="approve", kind="scene", scene=passing["id"])
        self.assertEqual(200, self.post(endpoint + "commit", approve).status_code)
        self.assertEqual(400, self.post(endpoint + "commit", approve).status_code)
        repo = Repository(self.root)
        with repo.session() as db:
            audit = repo.actions(db, self.collection, "verification")
            event_note = next(row for row in audit.values() if row["kind"] == "event")
            self.assertIn("기준 25", event_note["reason"])
            self.assertEqual(2, len(json.loads(event_note["payload"])["evidence"]))

    def test_range_exclusion_and_fail_and_old_report_block_approval(self):
        write_json(self.path, self.report)
        self.login()
        endpoint = self.prefix + "/review-scope/"
        passing = next(row for row in self.report["scenes"] if row["status"] == "PASS")
        time = passing["anchor_us"]
        exclude = self.decision(action="exclude", kind="interval",
                                start_us=time, end_us=time, judgment="poor_quality")
        plan = self.post(endpoint + "preview", exclude).json
        self.assertGreaterEqual(plan["count"], 1)
        self.assertEqual(200, self.post(endpoint + "commit", exclude).status_code)
        approve = self.decision(action="approve", kind="scene", scene=passing["id"])
        self.assertEqual(400, self.post(endpoint + "commit", approve).status_code)
        self.report["episode_status"] = "FAIL"
        self.path.write_text(json.dumps(self.report))
        self.assertEqual(400, self.post(endpoint + "commit", approve).status_code)
        self.assertEqual(0, self.post(endpoint + "preview", self.decision(action="approve_pass")).json["count"])

    def test_both_videos_keep_raw_pts_and_require_authentication_for_byte_ranges(self):
        write_json(self.path, self.report)
        quality = sha256(self.path)
        views = {row["view"] for row in self.report["scenes"]}
        self.assertEqual(set(review_media.VIEWS), views)
        for view in views:
            review_media.build(self.root, self.report, quality, view)
            folder = review_media.directory(self.root, self.report, quality, view)
            manifest = review_media.manifest_for(folder)
            with av.open(folder / "mosaic.mp4") as stream:
                times = [int(frame.pts * frame.time_base / Fraction(1, 1_000_000))
                         for frame in stream.decode(video=0)]
            self.assertEqual([frame["pts_us"] for frame in manifest["frames"]], times)
            self.assertTrue(all(row["anchor_us"] - manifest["origin_us"] == time
                                for row, time in zip(manifest["frames"], times, strict=True)))
        url = f"{self.prefix}/media/normal_view/{quality}/mosaic.mp4"
        headers = {"Range": "bytes=1024-2047"}
        self.assertEqual(401, self.client.get(url, base_url=self.base, headers=headers).status_code)
        self.login()
        with self.client.get(url, base_url=self.base, headers=headers) as video:
            self.assertEqual(206, video.status_code)
            self.assertEqual(1024, len(video.data))
            self.assertEqual("video/mp4", video.mimetype)
            self.assertTrue(video.headers["Content-Range"].startswith("bytes 1024-2047/"))
        self.path.write_text(self.path.read_text() + "\n")
        self.assertEqual(400, self.client.get(url, base_url=self.base, headers=headers).status_code)

    def test_irregular_rgb_clock_remains_variable_without_synthesized_frames(self):
        manifest = read_json(self.raw / "collection_manifest.json")
        table = read_arrow(self.raw / manifest["normal_log"] / "camera.pcam_f0.arrow")
        cameras = [("pcam_f0", table["camera.pcam_f0.data"], {i: i for i in range(3)})] * 6
        frames = [
            {"anchor_us": 0, "pts_us": 0, "duration_us": 500_000},
            {"anchor_us": 1, "pts_us": 500_000, "duration_us": 800_000},
            {"anchor_us": 2, "pts_us": 1_300_000, "duration_us": 250_000},
        ]
        target = self.root / "irregular.mp4"
        review_media.encode(target, cameras, frames)
        with av.open(target) as stream:
            video = stream.streams.video[0]
            self.assertEqual(Fraction(1_550_000, 1_000_000), video.duration * video.time_base)
            times = [frame.pts * frame.time_base for frame in stream.decode(video=0)]
        self.assertEqual([Fraction(item["pts_us"], 1_000_000) for item in frames], times)

    def test_clip_verdicts_feed_dataset_preparation_and_preserve_other_exclusions(self):
        passing = [row for row in self.report["scenes"] if row["status"] == "PASS"]
        first, other = passing[0], next(row for row in passing if row["anchor_us"] != passing[0]["anchor_us"])
        peak = first["anchor_us"]
        self.report["episode_status"] = "REVIEW"
        self.report["episode_checks"].append({
            "rule_id": "expert.official", "status": "REVIEW", "expected": "official criteria",
            "observed": "untimed evidence", "reason": "episode concern",
        })
        self.report["review_intervals"] = [
            {"metric": "jerk_mps3", "time_us": peak, "start_us": peak, "end_us": peak,
             "value": 32, "threshold": 25},
        ]
        write_json(self.path, self.report)
        self.login()
        root = self.prefix + "/review-scope/"
        events = event_queue(self.report)
        timed = next(item for item in events if item["peak_us"] == peak)
        episode = next(item for item in events if item["peak_us"] is None)

        def decide(event, verdict):
            response = self.post(root + "commit", self.decision(
                action="clip_" + verdict, event=event["id"],
                judgment="normal" if verdict == "approve" else "poor_quality",
            ))
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["verdict"], verdict)

        def evaluated():
            repo = Repository(self.root)
            with repo.session() as db:
                report, _ = repo.evaluate(db, self.collection, "verification")
            return {row["id"]: row for row in report["scenes"]}

        def prepare(preview=False):
            return self.post(root + ("preview" if preview else "commit"),
                             self.decision(action="prepare"))

        original = self.decision(action="clip_approve", event=timed["id"], judgment="normal")
        decide(timed, "approve")
        current_revision = self.revision()
        stale = self.post(root + "commit", original)
        self.assertEqual(stale.status_code, 400)
        self.assertIn("Stale review revision", stale.json["error"])
        stale_hash = {**original, "revision": current_revision, "quality_hash": "expired"}
        changed = self.post(root + "commit", stale_hash)
        self.assertEqual(changed.status_code, 400)
        self.assertIn("품질 보고서가 변경됐습니다", changed.json["error"])
        self.assertEqual(self.revision(), current_revision)
        self.assertEqual(prepare(preview=True).json["count"], 0)
        decide(episode, "approve")
        self.assertFalse(evaluated()[first["id"]]["eligible"])
        self.assertEqual(prepare().status_code, 200)
        self.assertTrue(evaluated()[first["id"]]["eligible"])
        self.assertFalse((self.root / "current.json").exists())
        self.assertFalse((self.root / "verification").exists())
        self.assertEqual(self.post(root + "commit", self.decision(
            action="exclude", kind="scene", scene=other["id"], judgment="poor_quality"
        )).status_code, 200)
        decide(timed, "reject")
        decide(episode, "reject")
        decide(timed, "approve")
        self.assertTrue(evaluated()[first["id"]]["manual_exclusion"])
        decide(episode, "approve")
        self.assertFalse(evaluated()[first["id"]]["manual_exclusion"])
        self.assertTrue(evaluated()[other["id"]]["manual_exclusion"])
        self.assertFalse(evaluated()[first["id"]]["eligible"])
        self.assertEqual(prepare().status_code, 200)
        self.assertTrue(evaluated()[first["id"]]["eligible"])
        self.assertFalse(evaluated()[other["id"]]["eligible"])
