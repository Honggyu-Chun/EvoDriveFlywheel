"""CPU coverage for snapshot velocity, provenance and sealed Attempt review."""

from pathlib import Path
import tempfile
import unittest

from test_phase6_export import build_fixture, export, runner
from test_phase6_observe import Point, produce, read_rows
from phase6_records import SNAPSHOT_VELOCITY_SOURCE, ego_pose
from phase6_stop_provenance import LANE_SOURCE, review_frame, same_frame_context


PROJECT = Path(__file__).resolve().parents[1] / "runs"
LANE = {
    "road_id": 17,
    "section_id": 0,
    "lane_id": -1,
    "lane_type": "Driving",
    "is_junction": False,
    "source": LANE_SOURCE,
}


def fixture_context(stamp, **changes):
    pose = ego_pose([1, 2, 3], [1, 2, 4], [0, 0, 0])
    pose["snapshot_velocity"] = {
        "ego_actor_id": 1,
        "world_frame": stamp.world_frame,
        "simulation_time_us": stamp.simulation_time_us,
        "route_time_us": stamp.route_time_us,
        "coordinate_frame": "carla_world",
        "unit": "m/s",
        "xyz_mps": [0.0, 0.0, 0.0],
        "missing_reason": None,
        "source": SNAPSHOT_VELOCITY_SOURCE,
        **changes,
    }
    return pose, LANE


class StopProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(PROJECT, PROJECT.resolve())
        area = tempfile.TemporaryDirectory(dir=PROJECT)
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)

    def seal(self, **options):
        run, attempt = build_fixture(self.root, **options)
        return export.export_attempt(
            self.root, run, attempt, self.root / "exports", fixture=True
        )

    def read(self, sealed, world_frame=205):
        return review_frame(
            self.root,
            Path(sealed["path"]),
            sealed["manifest_sha256"],
            world_frame,
            allow_fixture=True,
        )

    def test_snapshot_velocity_uses_current_world_when_sensor_is_reused(self):
        sim, _ = produce(self.root / "current")
        observed = read_rows(self.root / "current", "observations")[1]
        velocity = observed["ego_pose"]["snapshot_velocity"]
        stale = observed["sensors"]["speed"]
        self.assertEqual(stale["sensor_frame"], 10)
        self.assertIsNone(stale["sensor_time_us"])
        self.assertEqual(velocity["world_frame"], 11)
        self.assertEqual(velocity["simulation_time_us"], observed["simulation_time_us"])
        self.assertEqual(velocity["route_time_us"], observed["route_time_us"])
        self.assertEqual(velocity["ego_actor_id"], 1)
        self.assertEqual(velocity["xyz_mps"], [3.0, 4.0, 0.0])
        self.assertEqual(velocity["source"], SNAPSHOT_VELOCITY_SOURCE)
        applied = [
            row
            for row in read_rows(self.root / "current", "controls")
            if row["record_kind"] == "applied" and row["world_frame"] == 11
        ][0]
        self.assertFalse(applied["prediction_fresh"])
        self.assertEqual(len(sim.applied), 3)

    def test_invalid_snapshot_velocity_keeps_pose_lane_and_actual_control(self):
        before, _ = produce(self.root / "before")
        after, _ = produce(self.root / "missing", velocity=Point(float("nan"), 0, 0))
        row = read_rows(self.root / "missing", "observations")[0]
        self.assertEqual(row["lane"]["lane_id"], -1)
        self.assertEqual(row["ego_pose"]["actor_origin_xyz_m"], [12.0, 23.0, 1.0])
        self.assertIsNone(row["ego_pose"]["snapshot_velocity"]["xyz_mps"])
        self.assertIn(
            "unavailable or invalid",
            row["ego_pose"]["snapshot_velocity"]["missing_reason"],
        )
        self.assertEqual(before.applied, after.applied)

    def test_reads_sealed_frame_motion_lane_control_and_bounded_actor_context(self):
        sealed = self.seal(mode="full", six=True, observation_context=fixture_context)
        report = self.read(sealed)
        self.assertEqual(report["source_kind"], "cpu_contract_fixture")
        self.assertEqual(report["data_role"], "research_only")
        self.assertEqual(report["attempt_manifest_sha256"], sealed["manifest_sha256"])
        self.assertEqual(report["observation_id"], "obs:205")
        self.assertEqual(report["simulation_time_us"], 12_250_000)
        self.assertEqual(report["route_time_us"], 2_250_000)
        self.assertEqual(report["ego_snapshot_speed"]["value"], 0.0)
        self.assertEqual(report["lane"]["value"], LANE)
        actors = report["nearby_actors"]["value"]["actors"]
        self.assertEqual([actor["actor_id"] for actor in actors], [42, 43, 44])
        self.assertEqual(actors[1]["type_id"], "walker.pedestrian.fixture")
        self.assertEqual(actors[2]["raw_state"], "Green")
        control = report["applied_controls"]["value"][0]
        self.assertEqual(
            control["prediction_id"], control["reference"]["prediction_id"]
        )
        self.assertEqual(control["prediction_age_us"], 0)
        for key in (
            "ego_standstill",
            "progress_expected",
            "governing_signal",
            "crossing_yield",
            "path_clear",
        ):
            self.assertEqual(report[key]["state"], "UNKNOWN")
            self.assertIsNone(report[key]["value"])
            self.assertTrue(report[key]["reason"])

    def test_legacy_and_missing_frame_dispositions(self):
        sealed = self.seal()
        legacy = self.read(sealed)
        self.assertEqual(legacy["ego_snapshot_speed"]["reason"], "ego_pose_unavailable")
        self.assertEqual(legacy["nearby_actors"]["state"], "UNKNOWN")
        missing = self.read(sealed, world_frame=999)
        self.assertIsNone(missing["simulation_time_us"])
        self.assertIsNone(missing["observation_id"])
        self.assertEqual(
            missing["applied_controls"]["reason"],
            "world_frame_not_recorded_for_attempt",
        )
        with self.assertRaisesRegex(ValueError, "explicitly allow CPU"):
            review_frame(
                self.root, Path(sealed["path"]), sealed["manifest_sha256"], 205
            )

        old_pose = self.read(
            self.seal(
                index=2,
                observation_context=lambda _: (
                    ego_pose([1, 2, 3], [1, 2, 4], [0, 0, 0]),
                    LANE,
                ),
            )
        )
        self.assertEqual(
            old_pose["ego_snapshot_speed"]["reason"], "snapshot_velocity_not_recorded"
        )
        no_velocity = self.read(
            self.seal(
                index=3,
                observation_context=lambda stamp: fixture_context(
                    stamp, xyz_mps=None, missing_reason="explicit fixture drop"
                ),
            )
        )
        self.assertEqual(
            no_velocity["ego_snapshot_speed"]["reason"], "explicit fixture drop"
        )
        self.assertIsNone(no_velocity["ego_snapshot_speed"]["value"])
        self.assertEqual(
            no_velocity["ego_snapshot_speed"]["sample"]["world_frame"], 205
        )

    def test_seal_rejects_mismatched_velocity_clock_coordinates_actor_and_source(self):
        variants = (
            {"world_frame": 999},
            {"simulation_time_us": 99},
            {"route_time_us": 42},
            {"coordinate_frame": "tfv6_plan_ego"},
            {"source": "Pseudo speedometer"},
            {"ego_actor_id": 7},
            {"xyz_mps": None},
        )
        for index, variant in enumerate(variants, start=1):
            with (
                self.subTest(variant=variant),
                self.assertRaisesRegex(ValueError, "Ego snapshot velocity"),
            ):
                self.seal(
                    index=index,
                    observation_context=lambda stamp: fixture_context(
                        stamp, **(variant if stamp.world_frame == 205 else {})
                    ),
                )

    def test_stale_or_wrong_actor_or_lane_context_cannot_join(self):
        observed = {
            "world_frame": 205,
            "route_time_us": 20,
            "simulation_time_us": 30,
            "observation_id": "obs:205",
        }
        world = {"ego_actor_id": 1, "lane": LANE, "state": "observed"}
        frame = {
            **observed,
            "capture": {"observation_id": "obs:205", "world_context": world},
        }
        cases = (
            (
                {**frame, "route_time_us": 19},
                world,
                "detailed_frame_or_observation_mismatch",
            ),
            (
                {**frame, "capture": {**frame["capture"], "observation_id": "obs:204"}},
                world,
                "detailed_frame_or_observation_mismatch",
            ),
            (frame, {**world, "ego_actor_id": 2}, "detailed_ego_or_waypoint_mismatch"),
            (
                frame,
                {**world, "lane": {**LANE, "lane_id": -2}},
                "detailed_ego_or_waypoint_mismatch",
            ),
        )
        for at, context, reason in cases:
            with self.subTest(reason=reason):
                item = {**at, "capture": {**at["capture"], "world_context": context}}
                clips = [{"clip_id": "fixture-only", "frames": [item]}]
                self.assertEqual(
                    same_frame_context(
                        clips,
                        observed,
                        {"sample": {"ego_actor_id": 1}},
                        {"state": "OBSERVED", "value": LANE},
                    )["reason"],
                    reason,
                )

    def test_pre_stop_capture_hashes_are_accepted_as_a_set(self):
        plan = {
            "baseline_sha256": runner.sha256(runner.BASELINE),
            "probe_sha256": runner.sha256(runner.PROBE),
            "phase6_observer": {
                "hooks_sha256": export.W3_TIER_PROBE["phase6_hooks.py"],
                "records_sha256": export.W3_TIER_PROBE["phase6_records.py"],
            },
            "phase6_evidence": {
                "sources": {
                    k: export.W3_TIER_PROBE[k]
                    for k in ("phase6_live.py", "phase6_evidence.py", "phase6_video.py")
                }
            },
            "phase6_video_tiers": {
                "sources": {k: export.W3_TIER_PROBE[k] for k in runner.TIER_SOURCES}
            },
        }
        export.check_producer(plan)
        plan["phase6_observer"]["records_sha256"] = runner.sha256(
            runner.PROBE.with_name("phase6_records.py")
        )
        with self.assertRaisesRegex(ValueError, "capture producer differs"):
            export.check_producer(plan)
