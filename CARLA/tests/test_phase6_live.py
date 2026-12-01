"""CPU integration for the live adapter and real codec, using fake route ticks."""

from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from phase6_eval import launch_baseline, project_path, validate  # noqa: E402
from test_phase6_observe import IDENTITY, clock, produce, read_rows  # noqa: E402
from phase6_evidence import CapturePolicy, Frame, ttc_seconds  # noqa: E402
from phase6_hooks import Observers  # noqa: E402
from phase6_live import LIVE_POLICY, EvidenceAdapter, Limits, longitudinal_risk  # noqa: E402
from phase6_records import Recorder  # noqa: E402
from phase6_video import mux_frames, verify_video  # noqa: E402


def capture_test_directory():
    worktree = Path(__file__).resolve().parents[2]
    scratch = project_path(worktree, worktree / "CARLA/runs")
    scratch.mkdir(exist_ok=True)
    return tempfile.TemporaryDirectory(dir=scratch)


class LiveCaptureTests(unittest.TestCase):
    def setUp(self):
        temp = capture_test_directory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.capture = self.root / "evidence"
        self.recorder = Recorder(IDENTITY, lambda *_: None)
        self.image = np.zeros((384, 384, 4), np.uint8)

    def adapter(
        self,
        *,
        details=False,
        full_reference=True,
        limits=Limits(),
        policy=CapturePolicy(),
    ):
        return EvidenceAdapter(
            self.capture,
            IDENTITY,
            details=details,
            full_reference=full_reference,
            limits=limits,
            policy=policy,
        )

    def commands(self, adapter, frame, *, camera_delta=0, apply=True):
        stamp = clock(frame)
        identifier = self.recorder.observe(stamp, {})
        adapter.stage(
            stamp,
            identifier,
            (frame, self.image),
            stamp.simulation_time_us + camera_delta,
        )
        if apply:
            command = self.recorder.generate_control(stamp, {"steer": 0.1}, None)
            adapter.applied(
                stamp, self.recorder.apply_control(stamp, command, {"steer": 0.1})
            )
        return stamp

    def test_real_wrappers_keep_upstream_control_and_original_event_and_pts(self):
        expected_sim, _ = produce(self.root / "uncaptured")
        adapter = self.adapter(details=True)
        sim, bundle = produce(self.root / "joined", evidence=adapter)
        self.assertEqual(sim.applied, expected_sim.applied)
        self.assertEqual((sim.frame, sim.lane), (expected_sim.frame, expected_sim.lane))

        def event_content(root):
            return [
                {
                    key: value
                    for key, value in event.items()
                    if key != "monotonic_time_ns"
                }
                for event in read_rows(root, "official_events")
            ]

        self.assertEqual(
            event_content(bundle.root), event_content(self.root / "uncaptured")
        )
        reference = read_rows(self.capture, "reference-pts")
        self.assertEqual([item["world_frame"] for item in reference], [10, 11, 12])
        self.assertEqual(
            [item["sensor_frame"] for item in [r["capture"] for r in reference]],
            [10, 11, 12],
        )
        self.assertEqual([item["pts"] for item in reference], [0, 50, 100])
        self.assertEqual({item["pts_time_base"] for item in reference}, {"1/1000"})
        controls = [item["capture"]["applied_control"] for item in reference]
        self.assertEqual(controls[0]["control_id"], controls[1]["control_id"])
        self.assertEqual(controls[0]["prediction_id"], controls[1]["prediction_id"])
        self.assertEqual(controls[1]["prediction_age_us"], 50_000)
        self.assertIsNone(controls[2]["prediction_id"])
        signals = read_rows(self.capture, "signals")
        self.assertEqual(len(signals), 1)
        event = read_rows(bundle.root, "official_events")[0]
        self.assertEqual(signals[0]["event_id"], event["event_id"])
        self.assertEqual(signals[0]["source"]["occurred_world_frame"], 12)
        self.assertEqual(signals[0]["source"]["world_frame"], 13)
        self.assertEqual(
            read_rows(self.capture, "clips")[0]["event_id"], event["event_id"]
        )

    def test_sparse_actual_pts_skips_dropped_frames_and_records_missing_control(self):
        adapter = self.adapter()
        adapter.tick(self.commands(adapter, 10))
        adapter.tick(self.commands(adapter, 11, camera_delta=10))
        adapter.tick(self.commands(adapter, 13, apply=False))
        adapter.finish(True)
        mapping = read_rows(self.capture, "reference-pts")
        self.assertEqual([row["pts"] for row in mapping], [0, 150])
        self.assertEqual([row["world_frame"] for row in mapping], [10, 13])
        self.assertIsNone(mapping[1]["capture"]["applied_control"])
        result = json.loads((self.capture / "reference.json").read_text())
        self.assertEqual(result["state"], "partial")
        self.assertIn("world_frame_gap", result["partial_reasons"])
        self.assertIn("camera_frame_timestamp_mismatch", result["partial_reasons"])
        self.assertIn("same_frame_applied_control_unknown", result["partial_reasons"])
        pkt = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_packets",
                "-show_entries",
                "packet=pts",
                "-of",
                "csv=p=0",
                str(self.capture / "reference.mkv"),
            ],
            text=True,
        )
        self.assertEqual(pkt.splitlines(), ["0", "150"])

    def test_misordered_or_changed_source_and_pts_are_rejected(self):
        adapter = self.adapter()
        for frame in (10, 11):
            adapter.tick(self.commands(adapter, frame))
        adapter.tick(clock(9))
        stamp = self.commands(adapter, 12)
        adapter.tick(replace(stamp, simulation_time_us=stamp.simulation_time_us + 10))
        adapter.finish(True)
        rows = read_rows(self.capture, "reference-jpeg")
        self.assertEqual(len(rows), 2)
        directory = self.capture / "reference-jpeg"
        with self.assertRaisesRegex(ValueError, "misordered"):
            mux_frames(
                self.root / "bad.mkv",
                directory,
                rows[::-1],
                nominal_hz=20,
                byte_limit=1_000_000,
            )
        changed = [
            rows[0],
            {**rows[1], "simulation_time_us": rows[1]["simulation_time_us"] + 10_000},
        ]
        with self.assertRaisesRegex(ValueError, "PTS"):
            verify_video(self.capture / "reference.mkv", changed)
        result = json.loads((self.capture / "reference.json").read_text())
        self.assertIn("sampled_world_clock_changed", result["partial_reasons"])
        self.assertIn("world_clock_reversed", result["partial_reasons"])

    def test_independent_reference_hits_cap_without_losing_frames(self):
        adapter = self.adapter(limits=replace(Limits(), reference_frames=2))
        for frame in range(10, 13):
            adapter.tick(self.commands(adapter, frame))
        adapter.finish(True)
        self.assertEqual(len(read_rows(self.capture, "reference-pts")), 2)
        self.assertFalse((self.capture / "clip-jpeg").exists())
        result = json.loads((self.capture / "reference.json").read_text())
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["partial_reasons"], ["reference_cap"])
        self.assertEqual(result["frames_due"], 3)

    def test_final_flush_retains_actor_specific_evidence_and_original_ids(self):
        small = CapturePolicy(
            pre_us=100_000, post_us=150_000, sample_period_us=50_000, candidates=1
        )
        adapter = self.adapter(details=True, full_reference=False, policy=small)
        for frame in (10, 11, 12):
            stamp = self.commands(adapter, frame)
            adapter.tick(stamp)
            adapter.progress()
        adapter.official(stamp, "off:criterion:1/event:1", 41, "COLLISION_VEHICLE", {})
        adapter.official(stamp, "off:criterion:1/event:2", 42, "COLLISION_VEHICLE", {})
        adapter.official(stamp, "off:criterion:1/event:1", 41, "COLLISION_VEHICLE", {})
        adapter.finish(False)
        self.assertFalse((self.capture / "reference.mkv").exists())
        clips = read_rows(self.capture, "clips")
        self.assertEqual([r["actor_id"] for r in clips], [42, 41])
        self.assertEqual(
            {r["event_id"] for r in clips},
            {
                "off:criterion:1/event:1",
                "off:criterion:1/event:2",
            },
        )
        self.assertIn("candidate_budget", clips[0]["partial_reasons"])
        self.assertIn("route_ended_before_post_window", clips[1]["partial_reasons"])
        self.assertEqual([row["world_frame"] for row in clips[1]["pts"]], [10, 11, 12])
        self.assertEqual(len(read_rows(self.capture, "signals")), 2)
        self.assertEqual(
            json.loads((self.capture / "status.json").read_text())["state"], "partial"
        )

    def test_candidate_pre_window_is_actor_specific_and_official_window_is_unchanged(
        self,
    ):
        adapter = self.adapter(details=True, full_reference=False, policy=LIVE_POLICY)
        close = (
            {"gap_m": 4.0, "closing_mps": 6.0, "applicable": True},
            {"scenario_id": "test"},
        )
        # At 20 Hz the recorder consumes only every fifth observed frame.
        for frame in range(250):
            stamp = self.commands(adapter, frame, camera_delta=10 if frame == 55 else 0)
            adapter.tick(stamp)
            samples = {
                actor: close
                for actor, start in ((9, 240), (23, 242), (41, 249))
                if frame >= start
            }
            adapter.risks(stamp, samples)
            if frame == 248:
                adapter.official(stamp, "off:1", 9, "COLLISION_VEHICLE", {})
            adapter.progress()
        adapter.finish(False)
        self.assertEqual(adapter.buffer.peak_ring_frames, LIVE_POLICY.ring_frames - 1)
        by_id = {row["event_id"]: row for row in read_rows(self.capture, "clip-jpeg")}
        for actor, onset, detected, first in (
            (9, 12_000_000, 12_300_000, 2_000_000),
            (23, 12_100_000, 12_400_000, 2_250_000),
        ):
            clip = by_id[f"candidate:{actor}:{onset}"]
            self.assertEqual(clip["actor_id"], actor)
            self.assertEqual(clip["requested_start_route_time_us"], onset - 10_000_000)
            self.assertEqual(
                clip["requested_end_route_time_us_exclusive"], detected + 5_000_000
            )
            self.assertEqual(clip["actual_first_route_time_us"], first)
            self.assertIn("route_ended_before_post_window", clip["partial_reasons"])
            self.assertIn("sampling_gap", clip["partial_reasons"])
            self.assertNotIn(55, {sample["world_frame"] for sample in clip["frames"]})
        self.assertEqual(by_id["off:1"]["requested_start_route_time_us"], 2_400_000)
        self.assertEqual(
            by_id["off:1"]["requested_end_route_time_us_exclusive"], 17_400_000
        )
        self.assertEqual(by_id["off:1"]["actual_first_route_time_us"], 2_500_000)
        self.assertNotIn("candidate:41:12450000", by_id)
        signals = read_rows(self.capture, "signals")
        self.assertEqual(
            [row["phase"] for row in signals if row["actor_id"] == 41],
            ["candidate", "ended"],
        )

    def test_candidate_only_ends_without_published_or_staged_media(self):
        adapter = self.adapter(details=True, full_reference=False, policy=LIVE_POLICY)
        for frame in range(10, 15):
            stamp = self.commands(adapter, frame)
            adapter.tick(stamp)
            samples = {9: ({"gap_m": 4.0, "closing_mps": 6.0, "applicable": True}, {})}
            adapter.risks(stamp, samples)
        adapter.finish(False)
        self.assertEqual(
            [row["phase"] for row in read_rows(self.capture, "signals")],
            ["candidate", "ended"],
        )
        self.assertFalse(any((self.capture / "clip-jpeg").iterdir()))
        self.assertFalse((self.capture / "clip-jpeg.jsonl").exists())
        self.assertFalse((self.capture / "clips.jsonl").exists())
        self.assertFalse(list(self.capture.glob("*.mkv")))

    def test_invalid_onset_clocks_or_actor_cannot_claim_detected_evidence(self):
        adapter = self.adapter(details=True, full_reference=False, policy=LIVE_POLICY)
        onset, detected = clock(20), clock(26)
        candidate = {
            "level": "B",
            "phase": "candidate",
            "actor_id": 9,
            "event_id": "candidate:9:1000000",
            "route_time_us": onset.route_time_us,
            "onset_route_time_us": onset.route_time_us,
        }
        adapter.signal_context = {
            "kind": "carla_active_scenario_snapshot",
            **asdict(onset),
        }
        adapter.signal(candidate)
        detected_row = {
            **candidate,
            "phase": "detected",
            "route_time_us": detected.route_time_us,
        }
        valid_source = {"kind": "carla_active_scenario_snapshot", **asdict(detected)}
        for row, source in (
            (detected_row, {**valid_source, "world_frame": None}),
            (
                detected_row,
                {**valid_source, "simulation_time_us": onset.simulation_time_us - 1},
            ),
            ({**detected_row, "onset_route_time_us": 1}, valid_source),
            ({**detected_row, "actor_id": 42}, valid_source),
        ):
            adapter.signal_context = source
            adapter.signal(row)
        self.assertFalse(adapter.buffer.clips)
        adapter.last_tick = detected
        adapter.finish(False)
        status = json.loads((self.capture / "status.json").read_bytes())
        self.assertEqual(status["state"], "partial")
        self.assertEqual(status["issues"]["candidate_onset_clock_unverified"], 3)
        self.assertEqual(status["issues"]["candidate_onset_witness_unavailable"], 1)
        self.assertEqual(
            [row["phase"] for row in read_rows(self.capture, "signals")], ["candidate"]
        )

    def test_extended_window_keeps_ram_writer_and_early_end_partial(self):
        policy = replace(LIVE_POLICY, ring_frames=4, ram_bytes=100, queue_frames=2)
        adapter = self.adapter(details=True, full_reference=False, policy=policy)
        for index in range(45, 50):
            stamp = clock(index * 5)
            adapter.buffer.capture(
                Frame(
                    stamp.world_frame,
                    stamp.simulation_time_us,
                    stamp.route_time_us,
                    b"x" * 19,
                )
            )
        close = ({"gap_m": 4.0, "closing_mps": 6.0, "applicable": True}, {})
        for frame in (240, 243, 246):
            adapter.risks(clock(frame), {9: close})
        adapter.last_tick = clock(246)
        original_open = Path.open

        def fail_frame(path, *args, **kwargs):
            if path.parent.name == "clip-jpeg" and path.suffix == ".partial":
                raise OSError("injected RAM-safe writer failure")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", fail_frame):
            adapter.finish(False)
        (raw,) = read_rows(self.capture, "clip-jpeg")
        self.assertEqual(raw["state"], "partial")
        self.assertTrue(
            {"ram_budget", "writer_error", "route_ended_before_post_window"}
            <= set(raw["partial_reasons"])
        )
        self.assertLessEqual(adapter.buffer.peak_payload_bytes, policy.ram_bytes)
        self.assertLessEqual(adapter.buffer.peak_queue_frames, policy.queue_frames)
        self.assertFalse(list((self.capture / "clip-jpeg").glob("*.partial")))

    def test_mux_failure_keeps_incremental_raw_and_partial_metadata(self):
        adapter = self.adapter()
        adapter.tick(self.commands(adapter, 10))
        with patch(
            "phase6_live.mux_frames", side_effect=OSError("injected codec write error")
        ):
            adapter.finish(True)
        result = json.loads((self.capture / "reference.json").read_text())
        self.assertEqual(result["state"], "partial")
        self.assertIn("video_mux_or_verify_failed:OSError", result["partial_reasons"])
        row = read_rows(self.capture, "reference-jpeg")[0]
        self.assertTrue((self.capture / "reference-jpeg" / row["path"]).is_file())
        self.assertFalse((self.capture / "reference.mkv").exists())

    def test_actual_mux_byte_limit_keeps_raw_and_refuses_video(self):
        adapter = self.adapter(limits=replace(Limits(), reference_video_bytes=1500))
        adapter.tick(self.commands(adapter, 10))
        adapter.finish(True)
        result = json.loads((self.capture / "reference.json").read_text())
        self.assertEqual(result["state"], "partial")
        self.assertIn("video_byte_cap", result["partial_reasons"])
        self.assertEqual(result["captured_frames"], 1)
        self.assertFalse((self.capture / "reference.mkv").exists())
        self.assertFalse((self.capture / "reference.partial").exists())
        self.assertTrue((self.capture / "reference-jpeg/10.jpg").is_file())

    def test_camera_failure_leaves_wrapped_agent_and_native_events_intact(self):
        expected_sim, _ = produce(self.root / "uncaptured")
        adapter = self.adapter(details=True)
        with patch("phase6_live.jpeg", side_effect=OSError("injected camera error")):
            sim, bundle = produce(self.root / "joined", evidence=adapter)
        self.assertEqual(sim.applied, expected_sim.applied)
        event = read_rows(bundle.root, "official_events")[0]
        self.assertEqual(
            read_rows(self.capture, "signals")[0]["event_id"], event["event_id"]
        )
        result = json.loads((self.capture / "status.json").read_text())
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["issues"]["jpeg_encoding_failed"], 3)

    def test_reference_disk_and_frame_caps_do_not_publish_unverified_video(self):
        adapter = self.adapter(limits=replace(Limits(), reference_jpeg_bytes=3500))
        for frame in (10, 11):
            adapter.tick(self.commands(adapter, frame))
        adapter.finish(True)
        result = json.loads((self.capture / "reference.json").read_text())
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["partial_reasons"], ["reference_cap"])
        self.assertLessEqual(result["jpeg_bytes"], 3500)
        self.assertEqual(result["captured_frames"], 1)

    def test_risk_candidate_uses_same_lane_snapshot_with_observed_actor(self):
        import carla

        v = carla.Vector3D
        location = carla.Location
        ego = Obj(id=1, bounding_box=carla.BoundingBox(location(), v(x=2, y=1, z=1)))
        lead = Obj(
            id=9,
            type_id="vehicle.test",
            bounding_box=carla.BoundingBox(location(), v(x=2, y=1, z=1)),
        )
        host_pose, target_pose = (
            carla.Transform(location()),
            carla.Transform(location(x=12)),
        )
        snapshots = {
            ego.id: Obj(get_transform=lambda: host_pose, get_velocity=lambda: v(x=10)),
            lead.id: Obj(
                get_transform=lambda: target_pose, get_velocity=lambda: v(x=1)
            ),
        }
        lane = Obj(
            lane_type="Driving", road_id=2, section_id=0, lane_id=-1, is_junction=False
        )
        road = Obj(get_waypoint=lambda loc, project_to_road: lane)
        snapshot = Obj(find=snapshots.get)
        args, context = longitudinal_risk(snapshot, road, ego, lead)
        self.assertEqual(args, {"gap_m": 8.0, "closing_mps": 9.0, "applicable": True})
        self.assertEqual(context["lane"], (2, 0, -1))
        adapter = self.adapter(details=True, full_reference=False)
        for frame in range(10, 17):
            stamp = self.commands(adapter, frame)
            adapter.tick(stamp)
            adapter.risks(stamp, {lead.id: (args, context)})
        # The pedestrian has a native actor id but insufficient cross-path geometry for TTC.
        args, context = longitudinal_risk(
            snapshot, road, ego, Obj(id=7, type_id="walker.test")
        )
        self.assertIsNone(args["applicable"])
        adapter.risks(clock(17), {7: (args, context)})
        adapter.finish(True)
        signals = read_rows(self.capture, "signals")
        self.assertEqual({r["actor_id"] for r in signals}, {lead.id})
        self.assertEqual(
            [r["phase"] for r in signals], ["candidate", "detected", "ended"]
        )
        self.assertEqual(signals[1]["source"]["kind"], "carla_active_scenario_snapshot")

    def following_fixture(self, *, x=12, z=0, extent_z=1):
        import carla

        def body(position, velocity):
            native = carla.Transform(position)
            pose = Obj(
                location=native.location,
                rotation=native.rotation,
                transform=Mock(wraps=native.transform),
                get_forward_vector=Mock(wraps=native.get_forward_vector),
                get_right_vector=Mock(wraps=native.get_right_vector),
            )
            return Obj(
                pose=pose,
                get_transform=lambda: pose,
                get_velocity=Mock(return_value=velocity),
            )

        v = carla.Vector3D
        location = carla.Location
        ego = Obj(id=1, bounding_box=Obj(location=location(), extent=v(x=2, y=1, z=1)))
        lead = Obj(
            id=9,
            type_id="vehicle.test",
            bounding_box=Obj(location=location(), extent=v(x=2, y=1, z=extent_z)),
        )
        actors = {
            ego.id: body(location(), v(x=10)),
            lead.id: body(location(x=x, z=z), v(x=1)),
        }
        lane = Obj(
            lane_type="Driving", road_id=2, section_id=0, lane_id=-1, is_junction=False
        )
        road = Obj(get_waypoint=Mock(return_value=lane))
        return ego, lead, actors, road

    def test_nonfinite_geometry_rejected_before_using_native_inputs(self):
        cases = (
            (
                "ego nonfinite location",
                1,
                "snapshot_position",
                "position",
                "x",
                float("inf"),
            ),
            (
                "target nonfinite Z",
                9,
                "snapshot_position",
                "position",
                "z",
                float("nan"),
            ),
            (
                "nonfinite heading",
                9,
                "snapshot_rotation",
                "rotation",
                "yaw",
                float("inf"),
            ),
            (
                "nonfinite heading vector",
                1,
                "heading_vector",
                "right",
                "x",
                float("nan"),
            ),
            ("zero heading vector", 9, "heading_vector", "forward", "x", 0),
            (
                "nonfinite bbox center",
                9,
                "bounding_box_center",
                "center",
                "z",
                float("nan"),
            ),
            (
                "nonfinite height extent",
                9,
                "bounding_box_extent",
                "extent",
                "z",
                float("nan"),
            ),
            (
                "nonfinite width extent",
                1,
                "bounding_box_extent",
                "extent",
                "y",
                float("inf"),
            ),
            ("zero half extent", 1, "bounding_box_extent", "extent", "x", 0),
            ("negative half extent", 9, "bounding_box_extent", "extent", "z", -1),
            (
                "transformed center overflow",
                9,
                "transformed_bounding_box_center",
                "transformed",
                "z",
                float("inf"),
            ),
            (
                "nonfinite target velocity",
                9,
                "snapshot_velocity",
                "velocity",
                "z",
                float("nan"),
            ),
            (
                "nonfinite ego velocity",
                1,
                "snapshot_velocity",
                "velocity",
                "x",
                float("-inf"),
            ),
        )
        for label, who, reason, input_kind, component, value in cases:
            with self.subTest(case=label):
                ego, lead, actors, road = self.following_fixture(
                    z=3 if label == "nonfinite height extent" else 0
                )
                actor = ego if who == ego.id else lead
                body = actors[who]
                pose = body.pose
                if input_kind in ("position", "rotation"):
                    obj = pose.location if input_kind == "position" else pose.rotation
                    setattr(obj, component, value)
                elif input_kind in ("center", "extent"):
                    obj = (
                        actor.bounding_box.location
                        if input_kind == "center"
                        else actor.bounding_box.extent
                    )
                    setattr(obj, component, value)
                else:
                    vector = dict(x=0.0, y=0.0, z=0.0)
                    vector[component] = value
                    method = {
                        "right": pose.get_right_vector,
                        "forward": pose.get_forward_vector,
                        "transformed": pose.transform,
                        "velocity": body.get_velocity,
                    }[input_kind]
                    method.side_effect = None
                    method.return_value = Obj(**vector)
                args, context = longitudinal_risk(Obj(find=actors.get), road, ego, lead)
                self.assertEqual(
                    args, {"gap_m": None, "closing_mps": None, "applicable": None}
                )
                self.assertEqual(context["invalid_ttc_input"], reason)
                self.assertTrue(context["missing_reason"])
                json.dumps(context | args, allow_nan=False)
                if input_kind == "position":
                    road.get_waypoint.assert_not_called()
                if input_kind in ("position", "rotation"):
                    pose.get_forward_vector.assert_not_called()
                if input_kind in ("position", "rotation", "center", "extent"):
                    self.assertTrue(
                        all(not obj.pose.transform.called for obj in actors.values())
                    )

    def test_confirmed_other_lane_and_finite_height_are_inapplicable(self):
        for case, height in (("other_lane", 0), ("height", 3)):
            with self.subTest(case=case):
                ego, lead, actors, road = self.following_fixture(z=height)
                if case == "other_lane":
                    home = road.get_waypoint.return_value
                    road.get_waypoint.side_effect = [
                        home,
                        Obj(**(vars(home) | {"lane_id": -2})),
                    ]
                args, context = longitudinal_risk(Obj(find=actors.get), road, ego, lead)
                self.assertIs(args["applicable"], False)
                self.assertNotIn("invalid_ttc_input", context)
                self.assertIsNone(ttc_seconds(**args))
                if case == "other_lane":
                    for body in actors.values():
                        body.pose.transform.assert_not_called()
                else:
                    for body in actors.values():
                        body.get_velocity.assert_not_called()

    def test_runtime_preserves_ttc_boundaries_and_authoritative_events_after_invalid_sample(
        self,
    ):
        adapter = self.adapter(details=True, full_reference=False)
        faults = []
        observers = Observers(
            None, Obj(fault=faults.append), {}, None, None, None, evidence=adapter
        )

        def feed(frame, x, *, invalid=False):
            ego, lead, actors, road = self.following_fixture(
                x=x, z=float("nan") if invalid else 0
            )
            stamp = clock(frame)
            observers.ego = ego
            observers.manager = Obj(scenario=Obj(map=road))
            observers.sample_risks(
                Obj(find=actors.get), stamp, {lead.id: ("scenario:1", lead)}
            )
            return stamp

        for frame in range(10, 17):
            feed(frame, 22)  # (22 - 2 - 2) / 9 = 2.0
        self.assertFalse((self.capture / "signals.jsonl").exists())
        for frame in range(17, 24):
            feed(frame, 12)
        bad_clock = feed(24, 12, invalid=True)
        adapter.official(bad_clock, "off:collision", 9, "COLLISION_VEHICLE", {})
        for frame in range(25, 32):
            feed(frame, 12)
        feed(32, 30)  # just below the recovery threshold
        for frame in range(33, 44):
            feed(frame, 31)  # (31 - 2 - 2) / 9 = 3.0
        self.assertEqual(faults, [])
        rows = [
            json.loads(line)
            for line in (self.capture / "signals.jsonl").read_bytes().splitlines()
        ]
        level_b = [row for row in rows if row["level"] == "B"]
        self.assertEqual(
            [r["phase"] for r in level_b],
            [
                "candidate",
                "detected",
                "ended",
                "candidate",
                "detected",
                "recovery_candidate",
                "ended",
            ],
        )
        self.assertEqual(
            [r["route_time_us"] for r in level_b],
            [clock(n).route_time_us for n in (17, 23, 24, 25, 31, 33, 43)],
        )
        self.assertEqual(level_b[2]["reason"], "evidence_gap_or_inapplicable")
        self.assertIsNone(level_b[2]["source"]["applicable"])
        self.assertEqual(level_b[2]["source"]["invalid_ttc_input"], "snapshot_position")
        self.assertEqual(adapter.counts["risk_samples_invalid_snapshot_position"], 1)
        self.assertEqual(level_b[-2]["ttc_s"], 3.0)
        self.assertEqual(level_b[-1]["reason"], "recovery_confirmed")
        (event,) = [row for row in rows if row["level"] == "A"]
        self.assertEqual(event["event_id"], "off:collision")
        self.assertEqual(event["route_time_us"], bad_clock.route_time_us)
        self.assertEqual(event["phase"], "detected")
        json.dumps(rows, allow_nan=False)


class LauncherModeTests(unittest.TestCase):
    def test_options_are_independent_and_official_command_is_unchanged(self):
        with capture_test_directory() as folder:
            root = Path(folder)
            commands = []
            for mode, ref in (
                ("baseline", False),
                ("light", False),
                ("full", False),
                ("baseline", True),
                ("full", True),
            ):
                attempt = root / f"{mode}-{ref}"
                attempt.mkdir()
                args = Obj(
                    evidence_mode=mode,
                    full_reference=ref,
                    port=2000,
                    tm_port=8000,
                    server_pid=1,
                    runs_dir=root / f"runs-{mode}-{ref}",
                )
                with (
                    patch.dict(
                        os.environ,
                        {
                            "EVO_PHASE6_CONTEXT": "foreign",
                            "EVO_PHASE6_DETAILS": "1",
                            "EVO_PHASE6_FULL_REFERENCE": "1",
                            "EVO_PHASE6_ROUTE_VIDEO": "1",
                            "EVO_PHASE6_SIX_CAMERAS": "1",
                            "TMPDIR": str(root.parent),
                            "TORCH_HOME": str(root.parent),
                        },
                    ),
                    patch(
                        "phase6_eval.subprocess.run", return_value=Obj(returncode=0)
                    ) as run,
                ):
                    self.assertEqual(launch_baseline(root, 3255, attempt, args), 0)
                (argv,) = run.call_args.args
                env = run.call_args.kwargs["env"]
                self.assertEqual(
                    env.get("EVO_PHASE6_DETAILS"), "1" if mode == "full" else None
                )
                self.assertEqual(
                    env.get("EVO_PHASE6_FULL_REFERENCE"), "1" if ref else None
                )
                self.assertEqual("EVO_PHASE6_CONTEXT" in env, mode != "baseline" or ref)
                self.assertNotIn("EVO_PHASE6_ROUTE_VIDEO", env)
                self.assertNotIn("EVO_PHASE6_SIX_CAMERAS", env)
                self.assertEqual(env["NUMBA_NUM_THREADS"], "2")
                self.assertEqual(env["CARLA_QUALITY_LEVEL"], "Epic")
                self.assertEqual(Path(env["TMPDIR"]), attempt / "tmp")
                self.assertEqual(
                    Path(env["TORCH_HOME"]), root / ".phase6-runtime-cache/torch"
                )
                commands.append(
                    [arg if arg != str(attempt) else "<attempt>" for arg in argv]
                )
            self.assertTrue(all(command == commands[0] for command in commands))

    def test_external_input_and_nested_cache_link_are_rejected_before_writes(self):
        with capture_test_directory() as folder:
            parent = Path(folder)
            runtime = parent / "runtime"
            attempt = runtime / "attempt"
            attempt.mkdir(parents=True)
            external = parent / "outer"
            external.mkdir()
            official = runtime / "official.xml"
            official.symlink_to(external / "dev10.xml")
            with self.assertRaisesRegex(ValueError, "Path escapes project root"):
                validate({}, runtime, official)

            cache = runtime / ".phase6-runtime-cache"
            cache.mkdir()
            (cache / "torch").symlink_to(external, target_is_directory=True)
            args = Obj(runs_dir=runtime / "run")
            with self.assertRaisesRegex(ValueError, "Path escapes project root"):
                launch_baseline(runtime, 3255, attempt, args)
            self.assertEqual(list(attempt.iterdir()), [])
            self.assertEqual(list(external.iterdir()), [])
