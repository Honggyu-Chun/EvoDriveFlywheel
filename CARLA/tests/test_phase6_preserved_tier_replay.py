"""CPU checks for derived display clocks and failure isolation during finalization."""

from fractions import Fraction
import json
from pathlib import Path
import sys
import tempfile
import unittest

import cv2
import numpy as np

CARLA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CARLA / "tools"))
sys.path.insert(0, str(CARLA / "tools/probe"))
from phase6_records import Clock, Identity  # noqa: E402
from phase6_replay_preserved_tiers import CAMERAS, index_clocks, mux_review  # noqa: E402
from phase6_tiers import TierRecorder  # noqa: E402


class PreservedTierReplayTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=CARLA / "runs")
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)

    def test_h264_retains_sparse_native_clocks_without_generating_frames(self):
        source = []
        for world, simulation in ((11, 1_000_000), (21, 1_500_000)):
            image = np.full((32, 32, 3), world, dtype=np.uint8)
            ok, jpg = cv2.imencode(".jpg", image)
            self.assertTrue(ok)
            source.append(
                (
                    {
                        "world_frame": world,
                        "simulation_time_us": simulation,
                        "route_time_us": simulation - 500_000,
                    },
                    jpg.tobytes(),
                )
            )
        indexed = index_clocks([r for r, _ in source])
        self.assertEqual(list(indexed), [11, 21])
        with self.assertRaisesRegex(ValueError, "repeated or reversed"):
            index_clocks([source[1][0], source[0][0]])
        video = mux_review(self.root / "sparse.mp4", source, (32, 32))
        self.assertEqual(video["frames"], 2)
        mapping = video["frame_map"]
        self.assertEqual([r["world_frame"] for r in mapping], [11, 21])
        self.assertEqual(
            [r["display_pts"] * Fraction(r["display_time_base"]) for r in mapping],
            [Fraction(0), Fraction(1, 2)],
        )

    def test_tier_serialization_failure_during_flush_keeps_packs_and_finishes_overview(
        self,
    ):
        # Synthetic failure injection at the recovered video tier boundary.
        identity = Identity.for_attempt("f" * 32, 25378, "000001-" + "b" * 32)
        tier = TierRecorder(self.root / "tiers", identity, overview=True, cameras=True)
        clock = Clock(11, 3_000_000, 1_000_000, 99)
        image = np.zeros((384, 384, 4), np.uint8)
        tier.stage(clock, "obs:1", {tag: (11, image, 3_000_000) for tag in CAMERAS})
        tier.pending["context"] = {
            "state": "observed",
            "fixture_invalid_value": float("nan"),
        }
        tier.calibration = {"state": "available"}
        tier.request(
            "fixture-incident",
            {"event_id": "fixture-event", "actor_id": None, "route_time_us": 1_000_000},
        )
        tier.tick(clock, {"control_id": "fixture-control"}, None)
        tier.ring.drain()
        raw = tier.root / "camera-packs/fixture-incident-11.frame"
        original_pack = raw.read_bytes()
        tier.finish(True)
        self.assertEqual(raw.read_bytes(), original_pack)
        self.assertFalse((tier.root / "camera-clips.jsonl").exists())
        self.assertTrue((tier.root / "route.mkv").is_file())
        pts = json.loads((tier.root / "route-pts.jsonl").read_text())
        self.assertEqual((pts["world_frame"], pts["pts"]), (11, 0))
        self.assertEqual(pts["simulation_time_us"], clock.simulation_time_us)
        status = json.loads((tier.root / "status.json").read_bytes())
        self.assertEqual(status["state"], "partial")
        self.assertTrue(status["evaluator_completed"])
        self.assertEqual(status["route_video"]["state"], "complete")
        detail = status["six_camera_evidence"]
        self.assertEqual(detail["state"], "partial")
        self.assertEqual(detail["events"], 0)
        self.assertEqual(detail["reasons"], ["camera_clip_index_failed:ValueError"])
        (failure,) = detail["unindexed_clips"]
        self.assertEqual(failure["event_id"], "fixture-event")
        self.assertEqual(failure["retained_pack_count"], 1)
        self.assertEqual(failure["retained_pack_bytes"], len(original_pack))
        self.assertEqual(failure["actual_bounds_world_frame"], [11, 11])
        self.assertIn(
            "route_ended_before_post_window", failure["capture_partial_reasons"]
        )
        diagnostic = failure["diagnostic"]
        self.assertEqual(
            (diagnostic["stage"], diagnostic["error_type"], diagnostic["kind"]),
            ("json_encode", "ValueError", "nonfinite_number"),
        )
        self.assertEqual(
            diagnostic["location"],
            {
                "path": [
                    "frames",
                    0,
                    "capture",
                    "world_context",
                    "fixture_invalid_value",
                ],
                "value_class": "nan",
                "world_frame": 11,
            },
        )


if __name__ == "__main__":
    unittest.main()
