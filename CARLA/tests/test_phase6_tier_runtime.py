"""CPU tests for tier resource isolation and native snapshot context."""

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

CARLA = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CARLA / "tools/probe"))
from phase6_evidence import CapturePolicy  # noqa: E402
from phase6_records import Clock, Identity  # noqa: E402
from phase6_tier_context import CAMERAS, neighborhood  # noqa: E402
from phase6_tiers import CAMERA_CLIPS, TierLimits, TierRecorder, json_index_diagnostic  # noqa: E402


class TierResourceTests(unittest.TestCase):
    def setUp(self):
        folder = CARLA / "runs"
        folder.mkdir(exist_ok=True)
        self.assertEqual(folder, folder.resolve())
        temp = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.identity = Identity.for_attempt("a" * 32, 3255, "cpu-tiers")
        self.pixels = np.zeros((384, 384, 4), np.uint8)

    def sample(self, tier, number, *, context=None):
        stamp = Clock(
            100 + number * 5,
            9_000_000 + number * 250_000,
            1_000_000 + number * 250_000,
            30 + number,
        )
        tier.stage(
            stamp,
            "test-id",
            {
                key: (stamp.world_frame, self.pixels, stamp.simulation_time_us)
                for key in CAMERAS
            },
        )
        if context is not None:
            tier.context(*context)
        tier.tick(stamp, None, "explicit CPU fixture")
        return stamp

    def test_limit_and_writer_failure_preserve_known_overview_prefix(self):
        tier = TierRecorder(
            self.dir / "tiers",
            self.identity,
            overview=True,
            cameras=False,
            limits=replace(TierLimits(), route_frames=1, route_video_bytes=1024),
        )
        for sample in range(3):
            self.sample(tier, sample)
        tier.finish(True)
        state = json.loads((tier.root / "status.json").read_text())
        self.assertEqual(state["route_video"]["state"], "partial")
        self.assertIn("overview_storage_cap", state["route_video"]["reasons"])
        self.assertIn("overview_cap_remaining", state["route_video"]["reasons"])
        self.assertEqual(state["route_video"]["frame_count"], 1)
        self.assertTrue((tier.root / "route-jpeg/100.jpg").is_file())
        self.assertFalse((tier.root / "route.mkv").exists())
        self.assertEqual(state["six_camera_evidence"]["state"], "not_requested")

    def test_camera_clip_disk_cap_is_independent_of_route_overview(self):
        tier = TierRecorder(
            self.dir / "tiers",
            self.identity,
            overview=True,
            cameras=True,
            policy=CapturePolicy(ram_bytes=4 * 1024**2, disk_bytes=1024),
        )
        first = self.sample(tier, 0)
        tier.request(
            "event",
            {"event_id": "evt:1", "actor_id": 7, "route_time_us": first.route_time_us},
        )
        self.sample(tier, 1)
        tier.progress()
        tier.finish(True)
        state = json.loads((tier.root / "status.json").read_text())
        self.assertEqual(state["route_video"]["state"], "complete")
        self.assertEqual(state["six_camera_evidence"]["state"], "partial")
        record = json.loads((tier.root / "camera-clips.jsonl").read_text())
        self.assertIn("disk_budget", record["partial_reasons"])
        self.assertEqual(record["frames"], [])

    def test_world_context_uses_nearby_actual_snapshots_and_marks_missing_metadata(
        self,
    ):
        import carla

        def body(actor_id, x):
            pose = carla.Transform(carla.Location(x=x))
            return Obj(
                id=actor_id,
                get_transform=lambda: pose,
                get_velocity=lambda: carla.Vector3D(x=x, y=2.0),
            )

        ego, nearby, out = body(1, 0.0), body(7, 5.0), body(20, 80.0)

        class Snapshot(list):
            def find(self, handle):
                return next((a for a in self if a.id == handle), None)

        snapshot = Snapshot([ego, nearby, out])
        world = Obj(get_actors=lambda ids: [])
        context = neighborhood(snapshot, world, 1, {"road_id": 3}, "Town04")
        self.assertEqual([entry["actor_id"] for entry in context["actors"]], [7])
        self.assertEqual(context["actors"][0]["origin_world_m"], [5.0, 0.0, 0.0])
        self.assertIsNone(context["actors"][0]["type_id"])
        self.assertTrue(context["actors"][0]["type_missing_reason"])
        self.assertEqual(context["town"], "Town04")

    def nearby_bbox_context(self, center, extent):
        import carla

        def body(actor_id, x):
            pose = carla.Transform(carla.Location(x=x))
            return Obj(
                id=actor_id,
                get_transform=lambda: pose,
                get_velocity=lambda: carla.Vector3D(x=0.25),
            )

        class Snapshot(list):
            def find(self, handle):
                return next((item for item in self if item.id == handle), None)

        ego, neighbor = body(36670, 0.0), body(36680, 5.0)
        snapshot = Snapshot([ego, neighbor])

        def vector(values):
            return Obj(x=values[0], y=values[1], z=values[2])

        handle = Obj(
            id=neighbor.id,
            type_id="fixture.neighbor",
            bounding_box=Obj(location=vector(center), extent=vector(extent)),
        )
        world = Obj(get_actors=lambda ids: [handle] if ids == [neighbor.id] else [])
        return snapshot, world, ego.id, {"road_id": 67}, "Town03"

    def test_native_bbox_nan_keeps_strict_six_camera_index_and_pts(self):
        context = self.nearby_bbox_context((float("nan"), 0.25, 1.0), (2.5, 1.25, 1.0))
        tier = TierRecorder(
            self.dir / "tiers",
            self.identity,
            overview=True,
            cameras=True,
            policy=CapturePolicy(pre_us=250_000, post_us=250_000),
        )
        tier.calibration = {"state": "available"}
        first = self.sample(tier, 0, context=context)
        tier.request(
            "event",
            {
                "event_id": "evt:native-bbox",
                "actor_id": None,
                "route_time_us": first.route_time_us,
            },
        )
        for frame in range(1, 4):
            self.sample(tier, frame, context=context)
            tier.progress()
        tier.finish(True)

        status = json.loads((tier.root / "status.json").read_bytes())
        self.assertEqual(status["issues"], {})
        self.assertEqual(status["six_camera_evidence"]["events"], 1)
        self.assertNotIn("unindexed_clips", status["six_camera_evidence"])
        self.assertEqual(status["route_video"]["state"], "complete")
        clip = json.loads((tier.root / CAMERA_CLIPS).read_bytes())
        self.assertEqual(clip["event_id"], "evt:native-bbox")
        self.assertTrue(clip["frames"])
        json.dumps(clip, allow_nan=False)
        for row in clip["frames"]:
            (actor,) = row["capture"]["world_context"]["actors"]
            self.assertEqual(actor["actor_id"], 36680)
            self.assertEqual(actor["origin_world_m"], [5.0, 0.0, 0.0])
            self.assertEqual(actor["velocity_world_mps"], [0.25, 0.0, 0.0])
            self.assertIsNone(actor["bbox_local_center_m"])
            self.assertEqual(actor["bbox_half_extent_m"], [2.5, 1.25, 1.0])
            self.assertEqual(
                actor["bbox_missing_reason"], "native bounding box non-finite: center"
            )
            pack = tier.root / "camera-packs" / row["path"]
            self.assertEqual(sha256(pack.read_bytes()).hexdigest(), row["sha256"])
            with ZipFile(pack) as archive:
                self.assertEqual(
                    set(archive.namelist()), {camera + ".jpg" for camera in CAMERAS}
                )
                self.assertIsNone(archive.testzip())
        pts = [
            json.loads(line)
            for line in (tier.root / "route-pts.jsonl").read_bytes().splitlines()
        ]
        self.assertEqual([row["world_frame"] for row in pts], [100, 105, 110, 115])
        self.assertEqual([row["pts"] for row in pts], [0, 250, 500, 750])
        self.assertEqual({row["pts_time_base"] for row in pts}, {"1/1000"})

    def test_bbox_extent_nonfinite_keeps_center_and_normal_context(self):
        center, extent = (0.125, -0.25, 1.0), (2.5, 1.25, 1.0)
        (normal,) = neighborhood(*self.nearby_bbox_context(center, extent))["actors"]
        self.assertEqual(normal["bbox_local_center_m"], list(center))
        self.assertEqual(normal["bbox_half_extent_m"], list(extent))
        self.assertIsNone(normal["bbox_missing_reason"])
        for nonfinite in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=nonfinite):
                (actor,) = neighborhood(
                    *self.nearby_bbox_context(center, (extent[0], nonfinite, extent[2]))
                )["actors"]
                self.assertEqual(
                    actor,
                    normal
                    | {
                        "bbox_half_extent_m": None,
                        "bbox_missing_reason": "native bounding box non-finite: half_extent",
                    },
                )
        (actor,) = neighborhood(
            *self.nearby_bbox_context(
                (0.0, float("inf"), 0.0), (0.0, 0.0, float("-inf"))
            )
        )["actors"]
        self.assertEqual(
            actor,
            normal
            | {
                "bbox_local_center_m": None,
                "bbox_half_extent_m": None,
                "bbox_missing_reason": "native bounding box non-finite: center, half_extent",
            },
        )

    def test_bad_index_is_retired_once_and_other_due_clip_finishes(self):
        tier = TierRecorder(
            self.dir / "tiers",
            self.identity,
            overview=True,
            cameras=True,
            policy=CapturePolicy(pre_us=250_000, post_us=250_000),
        )
        tier.calibration = {"state": "available"}
        first = self.sample(tier, 0)
        common = {"actor_id": 7, "route_time_us": first.route_time_us}
        tier.request("bad", {**common, "event_id": "evt:bad", "invalid": float("nan")})
        tier.request("good", {**common, "event_id": "evt:good"})
        for number in range(1, 5):
            self.sample(tier, number)
            tier.progress()
        tier.finish(True)
        failed_pack = tier.root / "camera-packs/bad-100.frame"
        self.assertTrue(failed_pack.is_file())
        self.assertFalse(tier.ring.clips)
        status = json.loads((tier.root / "status.json").read_text())
        self.assertEqual(status["issues"], {"camera_clip_index_failed:ValueError": 1})
        self.assertEqual(status["counts"]["camera_clip_attempts"], 2)
        detail = status["six_camera_evidence"]
        self.assertEqual(detail["events"], 1)
        (failure,) = detail["unindexed_clips"]
        self.assertEqual(failure["clip_id"], "bad")
        self.assertEqual(failure["retained_pack_bytes"], failed_pack.stat().st_size)
        clip = json.loads((tier.root / CAMERA_CLIPS).read_text())
        self.assertEqual(clip["event_id"], "evt:good")
        self.assertEqual(clip["frames"][0]["path"], "good-100.frame")
        self.assertEqual(status["route_video"]["state"], "complete")
        pts = [
            json.loads(line)
            for line in (tier.root / "route-pts.jsonl").read_text().splitlines()
        ]
        self.assertEqual([row["world_frame"] for row in pts], [100, 105, 110, 115, 120])
        self.assertEqual([row["pts"] for row in pts], [0, 250, 500, 750, 1000])
        self.assertEqual({row["pts_time_base"] for row in pts}, {"1/1000"})

    def test_camera_index_short_write_preserves_valid_prefix_and_allows_next_row(self):
        tier = TierRecorder(
            self.dir / "tiers", self.identity, overview=False, cameras=True
        )
        index = tier.root / CAMERA_CLIPS
        self.assertTrue(tier.emit(CAMERA_CLIPS, {"event_id": "first"}))
        original = index.read_bytes()
        path_open = Path.open

        @contextmanager
        def open_with_short_write(path, *args, **kwargs):
            with path_open(path, *args, **kwargs) as stream:
                self.assertEqual(path, index)
                yield Obj(
                    tell=stream.tell,
                    write=lambda raw: stream.write(raw[:5]),
                    truncate=stream.truncate,
                )

        with patch.object(Path, "open", open_with_short_write):
            tier.clip(
                {
                    "event_id": "broken",
                    "signal": {"event_id": "evt:broken"},
                    "frames": [],
                    "partial_reasons": [],
                }
            )
        self.assertEqual(index.read_bytes(), original)
        self.assertTrue(tier.emit(CAMERA_CLIPS, {"event_id": "next"}))
        self.assertEqual(
            [json.loads(line)["event_id"] for line in index.read_bytes().splitlines()],
            ["first", "next"],
        )
        self.assertEqual(
            tier.issues,
            {"journal_write_error": 1, "camera_clip_index_unavailable": 1},
        )
        self.assertEqual(
            tier.unindexed_camera_clips[0]["reason"], "camera_clip_index_unavailable"
        )

    def test_json_diagnostic_finds_native_actor_component_and_stops_at_limit(self):
        context = {
            "actors": [{"actor_id": 25, "velocity_world_mps": [0, float("inf"), 0]}]
        }
        row = {"frames": [{"world_frame": 201, "capture": {"world_context": context}}]}
        with self.assertRaises(ValueError) as failure:
            json.dumps(row, allow_nan=False)
        diagnostic = json_index_diagnostic(row, failure.exception)
        self.assertEqual(diagnostic["kind"], "nonfinite_number")
        self.assertEqual(
            diagnostic["location"],
            {
                "path": [
                    "frames",
                    0,
                    "capture",
                    "world_context",
                    "actors",
                    0,
                    "velocity_world_mps",
                    1,
                ],
                "world_frame": 201,
                "actor_id": 25,
                "value_class": "positive_infinity",
            },
        )
        with patch("phase6_tiers.INDEX_DIAGNOSTIC_NODES", 4):
            bounded = json_index_diagnostic(row, failure.exception)
        self.assertIsNone(bounded["location"])
        self.assertTrue(bounded["scan_limit_reached"])
        self.assertEqual(bounded["nodes_examined"], 4)

    def test_json_diagnostic_distinguishes_shared_values_and_a_cycle(self):
        shared = {"state": "observed"}
        loop = []
        loop.append(loop)
        row = {"shared": [shared, shared], "loop": loop}
        with self.assertRaises(ValueError) as failure:
            json.dumps(row, allow_nan=False)
        diagnostic = json_index_diagnostic(row, failure.exception)
        self.assertEqual(diagnostic["kind"], "circular_reference")
        self.assertEqual(
            diagnostic["location"], {"path": ["loop", 0], "value_class": "list"}
        )

    def test_json_diagnostic_redacts_invalid_keys_and_classifies_unsupported_values(
        self,
    ):
        for row, kind, location in (
            (
                {"field": {("untrusted",): 1}},
                "unsupported_key_type",
                {"path": ["field", "<key>"], "value_class": "tuple"},
            ),
            (
                {"“" * 70: object()},
                "unsupported_value_type",
                {"path": ["<key>"], "value_class": "object"},
            ),
        ):
            with self.subTest(kind=kind):
                with self.assertRaises(TypeError) as failure:
                    json.dumps(row, allow_nan=False)
                diagnostic = json_index_diagnostic(row, failure.exception)
                self.assertEqual(diagnostic["kind"], kind)
                self.assertEqual(diagnostic["location"], location)

    def test_index_writer_exception_reports_writer_stage(self):
        tier = TierRecorder(
            self.dir / "tiers", self.identity, overview=False, cameras=True
        )
        row = {
            "event_id": "fixture",
            "signal": {"event_id": "evt:fixture"},
            "frames": [],
            "partial_reasons": [],
        }
        with patch.object(
            tier, "append_camera_index", side_effect=ValueError("fixture writer")
        ):
            tier.clip(row)
        (failure,) = tier.unindexed_camera_clips
        self.assertEqual(failure["reason"], "camera_clip_index_failed:ValueError")
        self.assertEqual(
            failure["diagnostic"], {"stage": "index_append", "error_type": "ValueError"}
        )

    def test_unexpected_pack_capture_and_flush_errors_leave_overview_complete(self):
        tier = TierRecorder(
            self.dir / "tiers", self.identity, overview=True, cameras=True
        )
        tier.calibration = {"state": "available"}
        with patch.object(
            tier, "save_camera_sample", side_effect=OSError("pack fault")
        ):
            self.sample(tier, 0)
        self.sample(tier, 1)
        with patch.object(
            tier.ring, "finalize", side_effect=RuntimeError("flush fault")
        ):
            tier.finish(True)
        status = json.loads((tier.root / "status.json").read_text())
        self.assertEqual(status["state"], "partial")
        self.assertEqual(status["route_video"]["state"], "complete")
        self.assertEqual(status["route_video"]["frame_count"], 2)
        self.assertEqual(
            status["six_camera_evidence"]["reasons"],
            [
                "camera_buffer_finalize_failed:RuntimeError",
                "camera_pack_capture_failed:OSError",
            ],
        )

    def test_camera_index_rollback_failure_stops_writing_only_that_index(self):
        tier = TierRecorder(
            self.dir / "tiers", self.identity, overview=True, cameras=True
        )
        tier.calibration = {"state": "available"}
        index = tier.root / CAMERA_CLIPS
        path_open = Path.open

        @contextmanager
        def open_with_failed_rollback(path, *args, **kwargs):
            with path_open(path, *args, **kwargs) as stream:

                def fail_truncate(_):
                    raise OSError("cannot truncate partial camera index")

                yield Obj(
                    tell=stream.tell,
                    write=lambda raw: stream.write(raw[:5]),
                    truncate=fail_truncate,
                )

        with patch.object(Path, "open", open_with_failed_rollback):
            self.assertFalse(tier.emit(CAMERA_CLIPS, {"event_id": "broken"}))
        damaged = index.read_bytes()
        self.assertFalse(tier.emit(CAMERA_CLIPS, {"event_id": "next"}))
        self.assertEqual(index.read_bytes(), damaged)
        self.sample(tier, 0)
        tier.finish(True)
        status = json.loads((tier.root / "status.json").read_text())
        self.assertEqual(status["route_video"]["state"], "complete")
        self.assertEqual(status["six_camera_evidence"]["state"], "partial")
        self.assertIn(
            "camera_clip_index_rollback_failed",
            status["six_camera_evidence"]["reasons"],
        )

    def test_optional_overview_through_agent_wrappers_preserves_commands(self):
        from test_phase6_observe import IDENTITY, produce

        before, _ = produce(self.dir / "original-cpu")
        tier = TierRecorder(self.dir / "tiers", IDENTITY, overview=True, cameras=False)
        after, _ = produce(self.dir / "with-overview", tiers=tier)
        self.assertEqual(after.applied, before.applied)
        saved = json.loads((tier.root / "route-pts.jsonl").read_text())
        self.assertEqual(saved["world_frame"], 10)
        self.assertEqual(set(saved["capture"]["cameras"]), set(CAMERAS))
        self.assertTrue(
            all(
                row["sensor_frame"] == 10
                for row in saved["capture"]["cameras"].values()
            )
        )
