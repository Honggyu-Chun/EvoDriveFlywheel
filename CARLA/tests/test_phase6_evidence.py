"""CPU tests for the bounded evidence and risk candidates."""

from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROBE = Path(__file__).resolve().parents[1] / "tools/probe"
sys.path.insert(0, str(PROBE))
from phase6_evidence import (  # noqa: E402
    CANDIDATE_PRE_EXTENSION_US,
    CapturePolicy,
    EvidenceBuffer,
    Frame,
    TriggerCandidates,
    TriggerPolicy,
    pts_timeline,
    retrospective_pet,
    ttc_seconds,
)

PERIOD = 250_000


def frame(index, size=19):
    return Frame(
        index, 50_000_000 + index * PERIOD, index * PERIOD, bytes([index]) * size
    )


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        scratch = PROBE.parents[1] / "runs"
        scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.rows = []

    def test_full_windows_and_overlapping_actors(self):
        policy = CapturePolicy()
        buffer = EvidenceBuffer(self.work / "capture", policy, self.rows.append)
        for index in range(41):
            buffer.capture(frame(index))
        buffer.request("candidate:1:10000000", 1, 10_000_000)
        buffer.request("candidate:1:10000000", 1, 10_000_000)
        buffer.drain()
        buffer.request("candidate:2:10000000", 2, 10_000_000)
        buffer.drain()
        for index in range(41, 61):
            buffer.capture(frame(index))
            buffer.finalize(index * PERIOD)
        self.assertEqual([row["actor_id"] for row in self.rows], [1, 2])
        self.assertTrue(all(row["state"] == "complete" for row in self.rows))
        self.assertTrue(all(len(row["frames"]) == 60 for row in self.rows))
        self.assertNotEqual(
            self.rows[0]["frames"][0]["path"], self.rows[1]["frames"][0]["path"]
        )
        self.assertEqual(buffer.disk_bytes, 120 * 19)

    def test_pre_anchor_cannot_extend_beyond_the_fixed_history_budget(self):
        buffer = EvidenceBuffer(
            self.work / "capture",
            CapturePolicy(),
            self.rows.append,
            pre_extension_us=CANDIDATE_PRE_EXTENSION_US,
        )
        detected = 12_550_000
        self.assertEqual(CANDIDATE_PRE_EXTENSION_US, 550_000)
        buffer.request("candidate:1", 1, detected, pre_anchor_us=12_000_000)
        self.assertEqual(buffer.clips["candidate:1"].start_us, 2_000_000)
        self.assertEqual(buffer.clips["candidate:1"].end_us, detected + 5_000_000)
        for anchor in (11_999_999, detected + 1, True):
            with self.subTest(anchor=anchor):
                with self.assertRaisesRegex(ValueError, "outside the bounded history"):
                    buffer.request("candidate:2", 2, detected, pre_anchor_us=anchor)
        with self.assertRaisesRegex(ValueError, "pre-anchor"):
            buffer.request("candidate:1", 1, detected, pre_anchor_us=12_100_000)

    def test_caps_and_partial_preserve_candidates(self):
        policy = replace(
            CapturePolicy(),
            ring_frames=2,
            queue_frames=1,
            ram_bytes=57,
            disk_bytes=19,
            clips=1,
            candidates=2,
        )
        buffer = EvidenceBuffer(self.work / "capture", policy, self.rows.append)
        for index in range(10):
            buffer.capture(frame(index))
            self.assertLessEqual(buffer.retained_payload_bytes, policy.ram_bytes)
            self.assertLessEqual(len(buffer.ring), policy.ring_frames)
        buffer.request("candidate:1", 1, 9 * PERIOD)
        with self.assertRaisesRegex(ValueError, "another actor"):
            buffer.request("candidate:1", 2, 9 * PERIOD)
        buffer.request("candidate:2", 2, 9 * PERIOD)
        buffer.request("candidate:3", 3, 9 * PERIOD)
        buffer.drain()
        buffer.capture(frame(10))
        buffer.finalize(10 * PERIOD, flush=True)
        self.assertLessEqual(buffer.disk_bytes, policy.disk_bytes)
        results = {row["event_id"]: row for row in self.rows}
        self.assertEqual(set(results), {"candidate:1", "candidate:2", "candidate:3"})
        self.assertTrue(all(row["state"] == "partial" for row in results.values()))
        self.assertIn("active_clip_budget", results["candidate:2"]["partial_reasons"])
        self.assertIn("candidate_budget", results["candidate:3"]["partial_reasons"])
        self.assertTrue(
            {"queue_budget", "disk_budget", "route_ended_before_post_window"}.issubset(
                results["candidate:1"]["partial_reasons"]
            )
        )

    def test_writer_failure_and_clock_validation(self):
        buffer = EvidenceBuffer(
            self.work / "capture", CapturePolicy(), self.rows.append
        )
        buffer.capture(frame(0))
        buffer.request("official:1", None, 0)
        with patch.object(Path, "open", side_effect=OSError("synthetic disk error")):
            buffer.drain()
        with self.assertRaisesRegex(ValueError, "increase"):
            buffer.capture(frame(0))
        buffer.finalize(0, flush=True)
        result = self.rows[0]
        self.assertEqual(result["state"], "partial")
        self.assertIn("writer_error", result["partial_reasons"])
        self.assertEqual(result["frames"], [])

    def test_pts_rejects_wrong_count_cadence_and_source_order(self):
        frames = [
            {
                "world_frame": i,
                "simulation_time_us": i * PERIOD,
                "route_time_us": i * PERIOD,
            }
            for i in range(2)
        ]
        with self.assertRaisesRegex(ValueError, "one-to-one"):
            pts_timeline(frames, [0], "1/1000", sample_period_us=PERIOD)
        with self.assertRaisesRegex(ValueError, "declared cadence"):
            pts_timeline(frames, [0, 500], "1/1000", sample_period_us=PERIOD)
        with self.assertRaisesRegex(ValueError, "reversed"):
            pts_timeline(
                list(reversed(frames)), [0, 250], "1/1000", sample_period_us=PERIOD
            )

    @unittest.skipUnless(
        shutil.which("ffmpeg") and shutil.which("ffprobe"), "CPU video tools required"
    )
    def test_real_synthetic_video_pts_round_trip(self):
        pixels = b"".join(bytes([index * 60]) * 256 for index in range(4))
        video = self.work / "synthetic.mkv"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "rawvideo",
                "-pixel_format",
                "gray",
                "-video_size",
                "16x16",
                "-framerate",
                "4",
                "-i",
                "pipe:0",
                "-threads",
                "1",
                "-c:v",
                "ffv1",
                str(video),
            ],
            input=pixels,
            check=True,
        )
        probe = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "frame=pts,pkt_pts:stream=time_base",
                    "-of",
                    "json",
                    str(video),
                ]
            )
        )
        frames = [
            {
                "world_frame": 200 + i * 5,
                "simulation_time_us": 30_000_000 + i * PERIOD,
                "route_time_us": i * PERIOD,
            }
            for i in range(4)
        ]
        timeline = pts_timeline(
            frames,
            [
                item["pts"] if "pts" in item else item["pkt_pts"]
                for item in probe["frames"]
            ],
            probe["streams"][0]["time_base"],
            sample_period_us=PERIOD,
        )
        self.assertEqual([row["world_frame"] for row in timeline], [200, 205, 210, 215])
        decoded = subprocess.check_output(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(video),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "pipe:1",
            ]
        )
        self.assertEqual(pixels, decoded)


class TriggerTests(unittest.TestCase):
    def test_separate_actor_persistence_recovery_and_flush(self):
        rows = []
        candidates = TriggerCandidates(
            TriggerPolicy(2.0, 3.0, 500_000, 500_000, 350_000), rows.append
        )
        for t in (0, PERIOD, 2 * PERIOD):
            candidates.sample(1, t, gap_m=4.0, closing_mps=4.0, applicable=True)
        candidates.sample(2, 2 * PERIOD, gap_m=2.0, closing_mps=3.0, applicable=True)
        for t in (3 * PERIOD, 4 * PERIOD, 5 * PERIOD):
            candidates.sample(1, t, gap_m=16.0, closing_mps=4.0, applicable=True)
            candidates.sample(2, t, gap_m=2.0, closing_mps=3.0, applicable=True)
        candidates.flush(6 * PERIOD)
        actor1 = [row for row in rows if row["actor_id"] == 1]
        actor2 = [row for row in rows if row["actor_id"] == 2]
        self.assertEqual(
            [r["phase"] for r in actor1],
            ["candidate", "detected", "recovery_candidate", "ended"],
        )
        self.assertEqual(actor1[-1]["reason"], "recovery_confirmed")
        self.assertEqual(actor2[-1]["reason"], "route_ended_before_resolution")
        self.assertNotEqual(actor1[0]["event_id"], actor2[0]["event_id"])

    def test_immediate_official_and_no_ttc_when_waiting_or_missing(self):
        rows = []
        candidates = TriggerCandidates(
            TriggerPolicy(2.0, 3.0, 500_000, 500_000, 350_000), rows.append
        )
        for t in (0, PERIOD, 2 * PERIOD):
            candidates.sample(1, t, gap_m=1.0, closing_mps=0.0, applicable=True)
            candidates.sample(2, t, gap_m=1.0, closing_mps=5.0, applicable=False)
            candidates.sample(3, t, gap_m=None, closing_mps=5.0, applicable=True)
        self.assertEqual(rows, [])
        self.assertIsNone(ttc_seconds(4, -2, applicable=True))
        for stamp in (100, 500):
            candidates.official("event:1", 12, stamp, event_type="COLLISION_VEHICLE")
        candidates.official("speed", 12, 500, event_type="MIN_SPEED_INFRACTION")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["level"], "A")
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            candidates.official("event:1", 99, 500, event_type="COLLISION_VEHICLE")

    def test_gap_and_transient_candidates_are_preserved_without_detection(self):
        rows = []
        candidates = TriggerCandidates(
            TriggerPolicy(2.0, 3.0, 500_000, 500_000, 350_000), rows.append
        )
        candidates.sample(1, 0, gap_m=4.0, closing_mps=4.0, applicable=True)
        candidates.sample(1, PERIOD, gap_m=10.0, closing_mps=4.0, applicable=True)
        candidates.sample(1, 3 * PERIOD, gap_m=4.0, closing_mps=4.0, applicable=True)
        candidates.sample(1, 5 * PERIOD, gap_m=1.0, closing_mps=0.0, applicable=True)
        self.assertEqual(
            [row["phase"] for row in rows], ["candidate", "ended", "candidate", "ended"]
        )
        self.assertEqual(rows[-1]["reason"], "evidence_gap_or_inapplicable")

    def test_pet_only_after_both_passages(self):
        self.assertIsNone(retrospective_pet(100, 300, as_of_us=200)["pet_us"])
        self.assertIsNone(retrospective_pet(300, 100, as_of_us=500)["pet_us"])
        self.assertEqual(retrospective_pet(100, 300, as_of_us=300)["pet_us"], 200)
