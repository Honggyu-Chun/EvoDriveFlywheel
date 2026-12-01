"""Unit and thin-producer fixtures using fake CARLA/LEAD boundaries, without a simulator."""

from dataclasses import dataclass
from hashlib import sha256
from itertools import count
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

PROBE = Path(__file__).resolve().parents[1] / "tools/probe"
sys.path.insert(0, str(PROBE))
from phase6_hooks import Observers, install_wrappers  # noqa: E402
from phase6_records import Clock, Identity, JsonlBundle, Recorder, ego_pose  # noqa: E402

IDENTITY = Identity.for_attempt(
    "12345678123456781234567812345678", 17569, "fixture-attempt-001"
)
PLANNED = {
    "scenario:1": {
        "scenario_id": "scenario:1",
        "name": "LaneTest",
        "type": "SequentialLaneChange",
    },
    "scenario:2": {
        "scenario_id": "scenario:2",
        "name": "Encounter",
        "type": "YieldToEmergencyVehicle",
    },
}


def clock(frame):
    return Clock(frame, 900_000 + 50_000 * frame, 50_000 * frame, 1000 + frame)


def read_rows(root, name):
    return [
        json.loads(line) for line in (root / f"{name}.jsonl").read_text().splitlines()
    ]


@dataclass
class Point:
    x: float
    y: float
    z: float


@dataclass
class Command:
    steer: float = 0.1
    throttle: float = 0.4
    brake: float = 0.0
    hand_brake: bool = False
    reverse: bool = False
    gear: int = 1
    manual_gear_shift: bool = False


def produce(
    root,
    *,
    budget=64 * 1024 * 1024,
    apply_error=False,
    evidence=None,
    tiers=None,
    velocity=Point(3.0, 4.0, 0.0),
    record_snapshot_velocity=True,
    level_c=None,
    timeout_case=None,
):
    """Drive the actual wrappers and serialize representative candidate records."""
    sim = Obj(
        frame=10, last=None, applied=[], board={"lane": False, "yield": False}, lane=-1
    )
    bundle = JsonlBundle(root, IDENTITY, "synthetic_producer_fixture", max_bytes=budget)
    recorder = Recorder(
        IDENTITY,
        level_c.emit(bundle) if level_c is not None else bundle,
        PLANNED.values(),
    )

    class World:
        def get_snapshot(self):
            stamp = clock(sim.frame)
            transform = Obj(
                location=Point(12.0, 23.0, 1.0),
                rotation=Obj(pitch=0.0, yaw=90.0, roll=0.0),
                transform=lambda point: Point(
                    12.0 - point.y, 23.0 + point.x, 1.0 + point.z
                ),
            )
            return Obj(
                frame=stamp.world_frame,
                timestamp=Obj(elapsed_seconds=stamp.simulation_time_us / 1e6),
                find=lambda actor_id: Obj(
                    get_transform=lambda: transform, get_velocity=lambda: velocity
                )
                if actor_id == 1
                else None,
            )

    class Vehicle:
        id = 1
        bounding_box = Obj(location=Point(1.0, 0.0, 0.2))

        def apply_control(self, command):
            if command.gear == -99:
                raise RuntimeError("fixture apply failure")
            sim.applied.append(command)
            return "applied"

    class Callback:
        def __init__(self, tag):
            self._tag = tag

        def __call__(self, data):
            return data.frame

    class Policy:
        def forward(self, prediction):
            return prediction

    class Agent:
        sensor_interface = Obj(_sensors_objects={"rgb_1": None, "speed": None})
        lead_config = Obj(
            evaluation=Obj(
                inference=Obj(
                    steer_modality="route",
                    throttle_modality="target_speed",
                    brake_modality="target_speed",
                )
            )
        )

        def compute_control(self, prediction, features):
            self.agent_prediction = Obj(target_speed=3.5)
            return Command()

        def run_step(self, inputs, timestamp):
            policy = Policy()
            first = policy.forward(
                Obj(
                    route=[[1.0, -0.1]],
                    future_waypoints=[[0.5, -0.02]],
                    target_speed_scalar=4.0,
                )
            )
            policy.forward(
                Obj(route=[[2.0, 0.1]], future_waypoints=None, target_speed_scalar=5.0)
            )
            generated = self.compute_control(first, {})
            if sim.frame == 10:
                sim.last = generated
            if sim.frame == 11:
                return sim.last
            return Command() if sim.frame == 12 else generated

    class Event:
        def get_dict(self):
            return {"other_actor": Obj(id=42, type_id="vehicle.fixture")}

        def get_frame(self):
            return 12

        def get_type(self):
            return Obj(name="COLLISION_VEHICLE")

        def get_message(self):
            return "synthetic event"

    events = []
    criterion = Obj(name="CollisionTest", actor=Obj(id=1), events=events)
    lane_scenario = Obj(
        config=Obj(name="LaneTest", route_var_name="lane"),
        other_actors=[],
        scenario_tree=Obj(status=Obj(name="RUNNING")),
    )
    encounter = Obj(
        config=Obj(name="Encounter", route_var_name="yield"),
        other_actors=[Obj(id=42, is_alive=True, type_id="walker.fixture")],
        scenario_tree=Obj(status=Obj(name="RUNNING")),
    )
    scene = Obj(
        list_scenarios=[lane_scenario, encounter],
        get_criteria=lambda: [criterion],
        map=Obj(
            get_waypoint=lambda where, project_to_road: Obj(
                road_id=5,
                section_id=0,
                lane_id=sim.lane,
                lane_type="Driving",
                is_junction=False,
            )
        ),
    )

    class RouteTimeoutBehavior:
        timeout = False
        status = Obj(name="SUCCESS")

    class Manager:
        scenario_tree = Obj(status=Obj(name="SUCCESS"))
        _running = True

        def expire(self):
            self.scenario.timeout_node.timeout = True
            self._running = False

        def load_scenario(self, scenario, agent):
            self.ego_vehicles = [Vehicle()]
            self.agent = agent
            self.scenario = scenario
            if timeout_case:
                node = RouteTimeoutBehavior()
                node._ego_vehicle = (
                    Obj(id=2) if timeout_case == "other_ego" else self.ego_vehicles[0]
                )
                scenario.timeout_node = node
                scenario.scenario_tree = self.scenario_tree
                self.scenario_tree.children = (
                    [] if timeout_case == "not_root_child" else [node]
                )
            return "loaded"

        def _tick_scenario(self):
            self._timestamp_last_run = clock(sim.frame).simulation_time_us / 1e6
            if sim.frame == 13:
                if timeout_case not in (None, "stop_only", "watchdog"):
                    self.expire()
                if timeout_case == "stale_clock":
                    self._timestamp_last_run -= 0.05
                if apply_error:
                    self.ego_vehicles[0].apply_control(Command(gear=-99))
            else:
                sensor_frame = 10 if sim.frame == 11 else sim.frame
                when = clock(sensor_frame).simulation_time_us / 1e6 + (
                    0.002 if sim.frame == 12 else 0
                )
                Callback("rgb_1")(Obj(frame=sensor_frame, timestamp=when))
                # A pseudo-sensor has a frame and no native timestamp.
                Callback("speed")(Obj(frame=sensor_frame))
                inputs = {
                    "rgb_1": (sensor_frame, None),
                    "speed": (sensor_frame, {"speed": 0.0}),
                }
                if evidence is not None or tiers is not None:
                    import numpy as np

                    stamp = clock(sim.frame)
                    Callback("rgb_2")(
                        Obj(frame=sim.frame, timestamp=stamp.simulation_time_us / 1e6)
                    )
                    inputs["rgb_2"] = (
                        sim.frame,
                        np.full((384, 384, 4), sim.frame, np.uint8),
                    )
                    if tiers is not None:
                        for tag in ("rgb_1", "rgb_3", "rgb_4", "rgb_5", "rgb_6"):
                            Callback(tag)(
                                Obj(
                                    frame=sim.frame,
                                    timestamp=stamp.simulation_time_us / 1e6,
                                )
                            )
                            inputs[tag] = (
                                sim.frame,
                                np.full((384, 384, 4), int(tag[-1]) * 20, np.uint8),
                            )
                applied = self.ego_vehicles[0].apply_control(
                    self.agent.run_step(inputs, clock(sim.frame).route_time_us / 1e6)
                )
                assert applied == "applied"
            return "tick"

        def stop_scenario(self):
            return "stopped"

    hooks = Observers(
        recorder,
        bundle,
        PLANNED,
        World,
        Obj(
            get_time=lambda: clock(sim.frame).route_time_us / 1e6,
            get_frame=lambda: sim.frame,
        ),
        lambda: Obj(get=lambda key: sim.board.get(key)),
        evidence,
        tiers,
        record_snapshot_velocity=record_snapshot_velocity,
        level_c=level_c,
    )
    install_wrappers(
        hooks,
        manager_cls=Manager,
        agent_cls=Agent,
        policy_cls=Policy,
        sensor_callback_cls=Callback,
        vehicle_cls=Vehicle,
    )
    manager = Manager()
    assert manager.load_scenario(scene, Agent()) == "loaded"
    for sim.frame in (10, 11, 12):
        if sim.frame >= 11:
            sim.lane = -2
            sim.board["yield"] = True
        assert manager._tick_scenario() == "tick"
    sim.frame = 13
    events.append(Event())
    try:
        manager._tick_scenario()
    except RuntimeError as error:
        assert str(error) == "fixture apply failure"
    else:
        assert not apply_error, "The upstream exception was swallowed"
    if not timeout_case:
        sim.frame = 14
        hooks.after_tick(manager)
    if timeout_case == "stop_only":
        manager.expire()
    assert manager.stop_scenario() == "stopped"
    hooks.finish()
    return sim, bundle


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.recorder = Recorder(
            IDENTITY,
            lambda stream, row: self.rows.append((stream, row)),
            PLANNED.values(),
        )
        self.recorder.observe(clock(10), {"rgb_1": (10, clock(10).simulation_time_us)})

    def test_same_frame_deduplicates_and_clock_drift_rejects(self):
        same = Clock(10, clock(10).simulation_time_us, clock(10).route_time_us, 1500)
        self.assertEqual(self.recorder.observe(same, {}), "obs:10")
        self.assertEqual(len(self.rows), 1)
        with self.assertRaisesRegex(ValueError, "Different timestamps"):
            self.recorder.observe(
                Clock(10, same.simulation_time_us + 4, same.route_time_us, 1500), {}
            )
        with self.assertRaisesRegex(ValueError, "moved backwards"):
            self.recorder.observe(clock(9), {})

    def test_invalid_coordinates_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "coordinate frame"):
            self.recorder.predict(clock(10), {"frame": "carla_world"})
        with self.assertRaisesRegex(ValueError, "coordinates"):
            self.recorder.predict(
                clock(10),
                {"frame": "tfv6_plan_ego", "route_xy_m": [[1.0, float("nan")]]},
            )
        with self.assertRaisesRegex(ValueError, "rotation"):
            ego_pose([0, 0, 0], [0, 0, 0], [0, 0])

    def test_future_control_and_unknown_prediction_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown prediction"):
            self.recorder.generate_control(clock(10), {}, {"prediction_id": "missing"})
        self.recorder.observe(clock(11), {})
        pred = self.recorder.predict(clock(11), {"frame": "tfv6_plan_ego"})
        ctl = self.recorder.generate_control(clock(11), {}, {"prediction_id": pred})
        with self.assertRaisesRegex(ValueError, "future prediction"):
            self.recorder.apply_control(clock(10), ctl, {})

    def test_success_and_failure_require_valid_exposure(self):
        with self.assertRaisesRegex(ValueError, "valid exposure"):
            self.recorder.exposure(
                clock(10),
                "scenario:1",
                active=False,
                exposed=False,
                valid=None,
                outcome="failure",
                evidence={},
            )
        for status in ("success", "failure"):
            self.recorder.exposure(
                clock(10),
                "scenario:2",
                active=True,
                exposed=True,
                valid=True,
                outcome=status,
                evidence={"fixture_label": True},
            )
        self.assertEqual(
            [row["outcome"] for stream, row in self.rows if stream == "exposures"],
            ["success", "failure"],
        )

    def test_event_update_keeps_first_seen_id_and_unknown_occurrence(self):
        def event(at, frame, payload):
            return self.recorder.official_event(
                clock(at),
                "criterion:1/event:1",
                event_type="ROUTE_COMPLETION",
                criterion="route",
                occurred_frame=frame,
                actor_id=None,
                payload=payload,
            )

        first = event(10, None, {"progress": 0})
        self.assertEqual(first, event(11, None, {"progress": 0}))
        self.assertEqual(first, event(11, 10, {"progress": 5}))
        rows = [row for stream, row in self.rows if stream == "official_events"]
        self.assertEqual([row["revision"] for row in rows], [1, 2])
        self.assertIsNone(rows[0]["occurred_simulation_time_us"])
        self.assertEqual(rows[1]["first_seen_world_frame"], 10)
        self.assertEqual(
            rows[1]["occurred_simulation_time_us"], clock(10).simulation_time_us
        )


class ProducerTests(unittest.TestCase):
    def setUp(self):
        test_dir = PROBE.parents[1] / "runs"
        test_dir.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=test_dir)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "phase6"

    def test_exchange_fixture_is_reproducible(self):
        ticks = count(10000, 100)
        with patch("phase6_hooks.monotonic_ns", side_effect=lambda: next(ticks)):
            produce(self.root, record_snapshot_velocity=False)
        source = PROBE.parents[1] / "tests/fixtures/p6-sim-v01"
        self.assertEqual(
            {path.name for path in source.iterdir()},
            {path.name for path in self.root.iterdir()},
        )
        for path in source.iterdir():
            self.assertEqual(
                path.read_bytes(), (self.root / path.name).read_bytes(), path.name
            )

    def test_route_timeout_wrap_preserves_control_and_records_terminal_node_once(self):
        self.root.mkdir()
        for case in ("transition", "stop_only"):
            with self.subTest(case=case):
                root = self.root / case
                sim, bundle = produce(root, timeout_case=case)
                self.assertEqual(sim.applied, [Command(), Command(), Command()])
                self.assertFalse(bundle.issues)
                rows = read_rows(root, "official_events")
                self.assertEqual(
                    [row["event_type"] for row in rows],
                    ["COLLISION_VEHICLE", "ROUTE_TIMEOUT"],
                )
                row = rows[-1]
                self.assertEqual(row["first_seen_world_frame"], 13)
                self.assertEqual(row["first_seen_simulation_time_us"], 1_550_000)
                self.assertEqual(row["first_seen_route_time_us"], 650_000)
                self.assertIsNone(row["actor_id"])
                self.assertEqual(row["criterion_subject_id"], 1)
                self.assertEqual(row["payload"]["message"], "Route timeout.")
                if case == "transition":
                    self.assertEqual(row["occurred_world_frame"], 13)
                    self.assertEqual(row["occurred_simulation_time_us"], 1_550_000)
                    self.assertEqual(row["occurred_route_time_us"], 650_000)
                else:
                    self.assertIsNone(row["occurred_world_frame"])
                    self.assertIsNone(row["occurred_route_time_us"])
                    self.assertIn("not observed", row["occurred_time_missing_reason"])

    def test_route_timeout_wrap_ignores_unmatched_or_stale_terminal_context(self):
        self.root.mkdir()
        for case in ("other_ego", "not_root_child", "stale_clock", "watchdog"):
            with self.subTest(case=case):
                root = self.root / case
                _, bundle = produce(root, timeout_case=case)
                self.assertFalse(bundle.issues)
                self.assertEqual(
                    [row["event_type"] for row in read_rows(root, "official_events")],
                    ["COLLISION_VEHICLE"],
                )

    def test_thin_producer_capture_and_manifest(self):
        sim, bundle = produce(self.root)
        self.assertEqual(len(sim.applied), 3)
        self.assertFalse(bundle.issues)
        rows = read_rows(self.root, "observations")
        self.assertEqual([row["world_frame"] for row in rows], [10, 11, 12, 13, 14])
        self.assertEqual(
            [row["observation_state"] for row in rows],
            ["observed", "reused", "partial", "dropped", "dropped"],
        )
        self.assertEqual([row["lane"]["lane_id"] for row in rows], [-1, -2, -2, -2, -2])
        self.assertEqual(rows[0]["ego_pose"]["bbox_center_xyz_m"], [12.0, 24.0, 1.2])
        self.assertEqual(rows[1]["sensors"]["rgb_1"]["sensor_age_us"], 50_000)
        self.assertIsNone(rows[1]["sensors"]["speed"]["sensor_time_us"])
        self.assertEqual(
            rows[2]["sensors"]["rgb_1"]["status"], "frame_timestamp_mismatch"
        )
        self.assertIsNone(rows[2]["sensors"]["rgb_1"]["sensor_age_us"])
        applied = [
            r for r in read_rows(self.root, "controls") if r["record_kind"] == "applied"
        ]
        predictions = read_rows(self.root, "predictions")
        self.assertEqual(len(predictions), 6)
        self.assertEqual(applied[0]["prediction_id"], predictions[0]["prediction_id"])
        self.assertNotEqual(
            applied[0]["prediction_id"], predictions[1]["prediction_id"]
        )
        self.assertEqual(
            applied[0]["generated_simulation_time_us"], clock(10).simulation_time_us
        )
        self.assertEqual(
            applied[0]["applied_simulation_time_us"], clock(10).simulation_time_us
        )
        self.assertEqual(applied[0]["reference"]["target_speed_mps"], 3.5)
        self.assertEqual(applied[1]["prediction_id"], applied[0]["prediction_id"])
        self.assertEqual(applied[1]["prediction_age_us"], 50_000)
        self.assertFalse(applied[1]["prediction_fresh"])
        self.assertIsNone(applied[2]["reference"])
        self.assertIsNone(applied[2]["prediction_id"])
        events = read_rows(self.root, "official_events")
        self.assertEqual(len(events), 1)
        self.assertEqual(
            (events[0]["actor_id"], events[0]["criterion_subject_id"]), (42, 1)
        )
        self.assertEqual(
            (events[0]["occurred_world_frame"], events[0]["first_seen_world_frame"]),
            (12, 13),
        )
        last = {r["scenario_id"]: r for r in read_rows(self.root, "exposures")}
        self.assertEqual(last["scenario:1"]["outcome"], "unexposed")
        self.assertEqual(last["scenario:2"]["outcome"], "unresolved")
        self.assertIsNone(last["scenario:2"]["exposed"])
        manifest = json.loads((self.root / "manifest.json").read_bytes())
        self.assertEqual(manifest["capture_state"], "complete")
        for filename, info in manifest["files"].items():
            contents = (self.root / filename).read_bytes()
            self.assertEqual(
                info, {"sha256": sha256(contents).hexdigest(), "bytes": len(contents)}
            )

    def test_upstream_control_failure_stays_failure_without_fake_applied_record(self):
        sim, bundle = produce(self.root, apply_error=True)
        self.assertEqual(len(sim.applied), 3)
        self.assertIn("upstream_tick_failed", bundle.issues)
        rows = [
            row
            for row in read_rows(self.root, "controls")
            if row["record_kind"] == "applied"
        ]
        self.assertEqual([row["world_frame"] for row in rows], [10, 11, 12])
        self.assertEqual(
            json.loads((self.root / "manifest.json").read_bytes())["capture_state"],
            "partial",
        )

    def test_budget_and_failed_writer_keep_upstream_controls(self):
        sim, _ = produce(self.root, budget=8)
        self.assertEqual(len(sim.applied), 3)
        self.assertEqual(
            json.loads((self.root / "manifest.json").read_bytes())["capture_state"],
            "partial",
        )
        self.assertIn(
            "sidecar_byte_budget_exceeded",
            json.loads((self.root / "status.json").read_bytes())["issues"],
        )
        root = self.root.parent / "writer-error"
        original_open = Path.open

        def fail(path, *args, **kwargs):
            if path.suffix == ".jsonl" and args == ("ab",):
                raise OSError("synthetic storage error")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", fail):
            sim, _ = produce(root)
        self.assertEqual(len(sim.applied), 3)
        self.assertEqual(
            json.loads((root / "manifest.json").read_bytes())["capture_state"],
            "partial",
        )
        self.assertIn(
            "sidecar_write_failed",
            json.loads((root / "status.json").read_bytes())["issues"],
        )
