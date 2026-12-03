"""Stage 3 section 40 tests. All clocks, motion, and permissions are synthetic."""

import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest

PROBE = Path(__file__).resolve().parents[1] / "tools/probe"
sys.path.insert(0, str(PROBE))
from phase6_evidence import (  # noqa: E402
    CapturePolicy,
    EvidenceBuffer,
    Frame,
    TriggerCandidates,
    ttc_seconds,
)
from phase6_live import RISK_POLICY, longitudinal_risk  # noqa: E402
from phase6_records import Clock, Identity, Recorder  # noqa: E402
from phase6_stop_review import StopReview, StopSample  # noqa: E402


STEP = 250_000
EGO = 1
PROVENANCE = {
    "motion": "CPU fixture: authoritative same-clock Ego velocity disposition",
    "progress_expected": "CPU fixture: route phase expects movement",
    "signal": "CPU fixture: controlling lane signal applicability and permission",
    "pedestrian": "CPU fixture: crosswalk occupancy and safe clearance",
    "path_clear": "CPU fixture: actual travel corridor clearance",
}


def clock(index):
    return Clock(250 + 5 * index, 92_000_000 + STEP * index, STEP * index, 1000 + index)


def stop(
    index,
    *,
    motion="stopped",
    signal="not_applicable",
    pedestrian="not_applicable",
    path_clear=True,
    progress=True,
    sources=PROVENANCE,
):
    return StopSample(
        clock(index), motion, progress, signal, pedestrian, path_clear, sources
    )


class Replay:
    def __init__(self, root):
        self.review_rows, self.official_rows, self.immediate, self.clips = (
            [],
            [],
            [],
            [],
        )
        self.buffer = EvidenceBuffer(root, CapturePolicy(), self.clips.append)
        self.review = StopReview(
            EGO, self.review_row, sustain_us=2_000_000, max_gap_us=STEP
        )
        self.trigger = TriggerCandidates(RISK_POLICY, self.trigger_row)
        self.ledger = Recorder(
            Identity.for_attempt("0" * 32, 27529, "section40-cpu-fixture"), self.record
        )

    def record(self, stream, row):
        if stream == "official_events":
            self.official_rows.append(row)

    def review_row(self, row):
        self.review_rows.append(row)
        if row["phase"] == "candidate":
            self.buffer.request(
                row["candidate_id"], row["actor_id"], row["clock"]["route_time_us"]
            )

    def trigger_row(self, row):
        self.immediate.append(row)
        digest = hashlib.sha256(row["event_id"].encode()).hexdigest()
        self.buffer.request(digest, row["actor_id"], row["route_time_us"], signal=row)

    def feed(self, index, *, with_frame=True, **motion):
        stamp = clock(index)
        self.ledger.observe(stamp, {} if with_frame else None)
        if with_frame:
            self.buffer.capture(
                Frame(
                    stamp.world_frame,
                    stamp.simulation_time_us,
                    stamp.route_time_us,
                    bytes([index % 256]) * 16,
                )
            )
        answer = self.review.sample(stop(index, **motion))
        self.buffer.finalize(stamp.route_time_us)
        return answer

    def official(
        self,
        seen,
        occurred,
        kind="VEHICLE_BLOCKED",
        *,
        source="criterion:1/event:1",
        subject=EGO,
    ):
        native = self.ledger.official_event(
            clock(seen),
            source,
            event_type=kind,
            criterion="AgentBlockedTest"
            if kind == "VEHICLE_BLOCKED"
            else "CollisionTest",
            occurred_frame=clock(occurred).world_frame
            if occurred is not None
            else None,
            actor_id=None,
            criterion_subject_id=subject,
        )
        self.trigger.official(native, None, clock(seen).route_time_us, event_type=kind)
        return self.official_rows[-1], self.review.link_official(self.official_rows[-1])

    def finish(self, index):
        self.review.finish(clock(index))
        self.trigger.flush(clock(index).route_time_us)
        self.buffer.finalize(clock(index).route_time_us, flush=True)


class Section40Tests(unittest.TestCase):
    def setUp(self):
        work = PROBE.parents[1]
        scratch = work / "runs"
        self.assertEqual(scratch, scratch.resolve())
        scratch.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_sustained_stop_and_delayed_blocked_keep_distinct_clocks_and_windows(self):
        replay = Replay(self.root / "stop-and-blocked")
        for i in range(285):
            replay.feed(i, motion="moving" if i < 40 else "stopped")
        row, match = replay.official(284, 281)
        for i in (285, 286):
            replay.feed(i)
        replay.finish(286)

        candidate, ended = replay.review_rows
        self.assertEqual(candidate["onset"]["route_time_us"], 10_000_000)
        self.assertEqual(candidate["detected"]["route_time_us"], 12_000_000)
        self.assertEqual(ended["reason"], "route_ended")
        self.assertEqual(match["state"], "linked")
        self.assertEqual(match["candidate_id"], candidate["candidate_id"])
        self.assertEqual(match["official_event_id"], row["event_id"])
        self.assertEqual(
            match["occurred"],
            {
                k: getattr(clock(281), k)
                for k in ("world_frame", "simulation_time_us", "route_time_us")
            },
        )
        self.assertEqual(
            match["first_seen"],
            {
                k: getattr(clock(284), k)
                for k in ("world_frame", "simulation_time_us", "route_time_us")
            },
        )
        self.assertGreater(
            match["occurred"]["route_time_us"] - candidate["onset"]["route_time_us"],
            60_000_000,
        )
        self.assertEqual(replay.immediate[0]["event_type"], "VEHICLE_BLOCKED")
        self.assertEqual(replay.immediate[0]["route_time_us"], 71_000_000)

        early, late = replay.clips
        self.assertEqual(early["event_id"], candidate["candidate_id"])
        self.assertEqual(
            (
                early["requested_start_route_time_us"],
                early["requested_end_route_time_us_exclusive"],
            ),
            (2_000_000, 17_000_000),
        )
        self.assertEqual((early["state"], len(early["frames"])), ("complete", 60))
        self.assertNotEqual(early["event_id"], late["event_id"])
        self.assertEqual(late["signal"]["event_id"], row["event_id"])
        self.assertEqual(
            (late["actual_first_route_time_us"], late["actual_last_route_time_us"]),
            (61_000_000, 71_500_000),
        )
        self.assertIn(
            clock(281).world_frame, {item["world_frame"] for item in late["frames"]}
        )
        self.assertIn("route_ended_before_post_window", late["partial_reasons"])

    def test_sustained_stop_at_route_end_has_partial_clip_and_no_official_failure(self):
        replay = Replay(self.root / "stop-without-official")
        for i in range(65):
            replay.feed(i, motion="moving" if i < 48 else "stopped")
        replay.finish(64)
        self.assertEqual(
            [row["phase"] for row in replay.review_rows], ["candidate", "ended"]
        )
        self.assertEqual(replay.review_rows[-1]["reason"], "route_ended")
        self.assertEqual(replay.official_rows, [])
        self.assertEqual(replay.immediate, [])
        (clip,) = replay.clips
        self.assertEqual(
            (clip["actual_first_route_time_us"], clip["actual_last_route_time_us"]),
            (4_000_000, 16_000_000),
        )
        self.assertEqual(clip["requested_end_route_time_us_exclusive"], 19_000_000)
        self.assertIn("route_ended_before_post_window", clip["partial_reasons"])

    def test_signal_wait_does_not_start_clock_until_proceed_and_clear(self):
        rows = []
        review = StopReview(EGO, rows.append, sustain_us=2_000_000, max_gap_us=STEP)
        for i in range(12):
            self.assertEqual(
                review.sample(stop(i, signal="hold", path_clear=None)),
                ("justified_wait", "controlling_signal_requires_wait"),
            )
        for i in range(12, 16):
            self.assertEqual(
                review.sample(stop(i, signal="pass", path_clear=False)),
                ("justified_wait", "observed_path_unavailable"),
            )
        self.assertEqual(rows, [])
        for i in range(16, 24):
            self.assertEqual(review.sample(stop(i, signal="pass"))[0], "permitted_stop")
        self.assertEqual(rows, [])
        review.sample(stop(24, signal="pass"))
        (row,) = rows
        self.assertEqual(row["onset"]["route_time_us"], 4_000_000)
        self.assertEqual(row["detected"]["route_time_us"], 6_000_000)
        self.assertEqual(row["sources"]["signal"], PROVENANCE["signal"])

    def test_yield_to_pedestrian_until_continuous_verified_safe_passage(self):
        rows = []
        review = StopReview(EGO, rows.append, sustain_us=2_000_000, max_gap_us=STEP)
        for i in range(12):
            self.assertEqual(
                review.sample(stop(i, pedestrian="hold", path_clear=None)),
                ("justified_wait", "pedestrian_conflict_requires_yield"),
            )
        for i in range(12, 15):
            review.sample(stop(i, pedestrian="pass"))
        self.assertEqual(
            review.sample(stop(15, pedestrian="unknown")),
            ("unknown", "permission_or_path_clearance_unverified"),
        )
        for i in range(16, 24):
            review.sample(stop(i, pedestrian="pass"))
        self.assertEqual(rows, [])
        review.sample(stop(24, pedestrian="pass"))
        (row,) = rows
        self.assertEqual(row["onset"]["world_frame"], clock(16).world_frame)
        self.assertEqual(row["detected"]["world_frame"], clock(24).world_frame)
        self.assertEqual(row["sources"]["pedestrian"], PROVENANCE["pedestrian"])

    def test_unproven_permission_motion_and_official_occurrence_stay_unknown(self):
        replay = Replay(self.root / "unknown-clocks")
        without_permission = {k: v for k, v in PROVENANCE.items() if k != "signal"}
        for i in range(12):
            self.assertEqual(
                replay.feed(i, signal="pass", sources=without_permission)[0], "unknown"
            )
        self.assertEqual(replay.feed(12, progress=False)[0], "not_applicable")
        self.assertEqual(replay.feed(13, motion="unknown")[0], "unknown")
        self.assertEqual(replay.review_rows, [])
        row, match = replay.official(13, None)
        self.assertEqual(row["event_type"], "VEHICLE_BLOCKED")
        self.assertEqual(match["state"], "unknown")
        self.assertEqual(
            match["reason"], "official_occurrence_or_first_seen_clock_unverified"
        )
        self.assertEqual(replay.immediate[0]["level"], "A")
        unknown_subject = replay.review.link_official(
            {**row, "criterion_subject_id": None}
        )
        self.assertEqual(
            unknown_subject["reason"], "official_criterion_subject_not_confirmed"
        )
        self.assertIsNone(unknown_subject["candidate_id"])

    def test_late_official_uses_occurrence_to_link_earlier_episode_after_reflare(self):
        replay = Replay(self.root / "late-across-two-stops")
        for i in range(35):
            replay.feed(i, motion="moving" if i == 13 else "stopped")
        starts = [row for row in replay.review_rows if row["phase"] == "candidate"]
        self.assertEqual(len(starts), 2)
        self.assertNotEqual(starts[0]["candidate_id"], starts[1]["candidate_id"])
        row, match = replay.official(34, 12)
        self.assertEqual(match["state"], "linked")
        self.assertEqual(match["candidate_id"], starts[0]["candidate_id"])
        self.assertEqual(match["first_seen"]["world_frame"], clock(34).world_frame)
        self.assertEqual(row["occurred_world_frame"], clock(12).world_frame)

    def test_stop_review_splits_on_gap_and_cannot_link_unobserved_occurrence(self):
        replay = Replay(self.root / "unobserved-stop-gap")
        for i in (*range(9), *range(10, 19)):
            replay.feed(i)
        first, ended, second = replay.review_rows
        self.assertEqual(ended["reason"], "observation_gap")
        self.assertEqual(ended["last_supported"]["world_frame"], clock(8).world_frame)
        self.assertEqual(second["onset"]["world_frame"], clock(10).world_frame)
        self.assertNotEqual(first["candidate_id"], second["candidate_id"])
        _, absent = replay.official(18, 9)
        self.assertEqual(absent["state"], "unknown")
        self.assertIsNone(absent["occurred"])
        _, precedes_detection = replay.official(18, 7, source="criterion:1/event:2")
        self.assertEqual(precedes_detection["state"], "unknown")
        self.assertIsNone(precedes_detection["candidate_id"])

    def test_same_actor_ttc_merges_transient_recovery_and_retriggers_after_confirmed_recovery(
        self,
    ):
        output = []
        trigger = TriggerCandidates(RISK_POLICY, output.append)
        for i in range(20):
            gap = 8.0 if i == 4 or 10 <= i <= 15 else 2.0
            trigger.sample(19, i * 100_000, gap_m=gap, closing_mps=2.0, applicable=True)
        first, second = [row for row in output if row["phase"] == "detected"]
        self.assertEqual(first["route_time_us"], 300_000)
        self.assertEqual(second["route_time_us"], 1_900_000)
        self.assertNotEqual(first["event_id"], second["event_id"])
        original = [row for row in output if row["event_id"] == first["event_id"]]
        self.assertEqual(
            [row["phase"] for row in original],
            [
                "candidate",
                "detected",
                "recovery_candidate",
                "recovery_candidate",
                "ended",
            ],
        )
        self.assertEqual(original[-1]["reason"], "recovery_confirmed")
        self.assertEqual(original[-1]["route_time_us"], 1_500_000)

    def test_static_and_dynamic_collision_share_authoritative_trigger_but_not_precontact_ttc(
        self,
    ):
        import carla

        def native(identifier, kind):
            box = carla.BoundingBox(carla.Location(), carla.Vector3D(x=2, y=1, z=1))
            return Obj(id=identifier, type_id=kind, bounding_box=box)

        def situation(x, speed):
            transform = carla.Transform(carla.Location(x=x))
            return Obj(
                get_transform=lambda: transform,
                get_velocity=lambda: carla.Vector3D(x=speed),
            )

        ego, obstacle, target = (
            native(1, "vehicle.ego"),
            native(2, "static.prop.fixture"),
            native(3, "vehicle.fixture"),
        )
        by_id = {1: situation(0, 10), 2: situation(12, 0), 3: situation(12, 1)}
        snapshot = Obj(find=by_id.get)
        lane = Obj(
            road_id=10, section_id=0, lane_id=-1, lane_type="Driving", is_junction=False
        )
        road = Obj(get_waypoint=lambda location, project_to_road: lane)
        static, static_context = longitudinal_risk(snapshot, road, ego, obstacle)
        dynamic, _ = longitudinal_risk(snapshot, road, ego, target)
        self.assertIsNone(ttc_seconds(**static))
        self.assertIn("nonvehicle", static_context["missing_reason"])
        self.assertAlmostEqual(ttc_seconds(**dynamic), 8 / 9)

        output = []
        trigger = TriggerCandidates(RISK_POLICY, output.append)
        for i in range(4):
            trigger.sample(obstacle.id, i * 100_000, **static)
            trigger.sample(target.id, i * 100_000, **dynamic)
        self.assertEqual([row["actor_id"] for row in output], [3, 3])
        by_id[3] = situation(3, 1)
        overlap, context = longitudinal_risk(snapshot, road, ego, target)
        self.assertIsNone(ttc_seconds(**overlap))
        self.assertIn("overlap", context["missing_reason"])
        trigger.sample(target.id, 400_000, **overlap)
        trigger.official("off:static", 2, 400_000, event_type="COLLISION_STATIC")
        trigger.official("off:vehicle", 3, 400_000, event_type="COLLISION_VEHICLE")
        for name, actor, kind in (
            ("off:static", 2, "COLLISION_STATIC"),
            ("off:vehicle", 3, "COLLISION_VEHICLE"),
        ):
            trigger.official(name, actor, 500_000, event_type=kind)
        authoritative = [row for row in output if row["level"] == "A"]
        self.assertEqual(
            [
                (row["event_type"], row["actor_id"], row["route_time_us"])
                for row in authoritative
            ],
            [("COLLISION_STATIC", 2, 400_000), ("COLLISION_VEHICLE", 3, 400_000)],
        )
        self.assertTrue(all("ttc_s" not in row for row in authoritative))

    def test_immediate_collision_finalize_keeps_available_preframes_and_reports_gap_and_post(
        self,
    ):
        replay = Replay(self.root / "collision-at-final-tick")
        for i in range(41):
            replay.feed(i, with_frame=i != 38, motion="moving")
        official, match = replay.official(40, 40, kind="COLLISION_STATIC")
        replay.finish(40)
        self.assertEqual(match["state"], "not_applicable")
        self.assertEqual(replay.immediate[0]["route_time_us"], 10_000_000)
        (clip,) = replay.clips
        world_frames = [row["world_frame"] for row in clip["frames"]]
        self.assertEqual(clip["signal"]["event_id"], official["event_id"])
        self.assertIn(clock(40).world_frame, world_frames)
        self.assertNotIn(clock(38).world_frame, world_frames)
        self.assertEqual(
            (clip["actual_first_route_time_us"], clip["actual_last_route_time_us"]),
            (0, 10_000_000),
        )
        self.assertTrue(
            {"sampling_gap", "route_ended_before_post_window"}
            <= set(clip["partial_reasons"])
        )
