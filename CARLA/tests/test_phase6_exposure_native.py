"""CPU-only tests for the separately selected native exposure witness."""

import ast
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

import py_trees

from test_phase6_level_c import ASSET_ROOT
from test_phase6_level_c_observer import RUNS, actor, behavior
from test_phase6_level_c_runtime import without_monotonic
from test_phase6_observe import IDENTITY, PLANNED, produce, read_rows
from phase6_exposure_contract import ROUTES, ROLE, selection
from phase6_exposure_native import (
    ExposureJournal,
    ExposureRuntime,
    HISTORY,
    install_native,
)
from phase6_eval import MANIFEST, build_plan, launch_baseline, write_json
from phase6_level_c_runtime import selected
from phase6_records import Clock, Identity, SCHEMA, STREAMS, to_us


Status = py_trees.common.Status
Sequence = py_trees.composites.Sequence
Parallel = py_trees.composites.Parallel
SOURCE = Path(
    "TFv6/lead/3rd_party/leaderboard/bench2drive/scenario_runner/srunner/scenariomanager/scenarioatomics"
)


class Point(Obj):
    def distance(self, other):
        return abs(self.x - other.x)

    def __sub__(self, other):
        return Point(x=self.x - other.x, y=self.y - other.y, z=self.z - other.z)

    def dot(self, other):
        return self.x * other.x + self.y * other.y + self.z * other.z


def point(x, y=0, z=0):
    return Point(x=x, y=y, z=z)


def waypoint(lane, junction=None):
    return Obj(
        road_id=11,
        section_id=0,
        lane_id=lane,
        s=40.0,
        is_junction=junction is not None,
        get_junction=lambda: Obj(id=junction),
    )


def native_method(filename, cls, method, namespace):
    path = ASSET_ROOT / SOURCE / filename
    tree = ast.parse(path.read_text(), filename=str(path))
    node = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == cls
    )
    method = next(
        node
        for node in node.body
        if isinstance(node, ast.FunctionDef) and node.name == method
    )
    exec(
        compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"),
        namespace,
    )
    return namespace[method.name]


class Harness:
    def __init__(self, parent, route, **limits):
        family = ROUTES[route]
        self.project = parent
        self.family, self.ego, self.peer = family, actor(1), actor(2)
        self.native = type(family, (), {})()
        self.name = family + "_1"
        self.native.config = Obj(name=self.name, route_var_name="ScenarioRouteNumber0")
        self.native.ego_vehicles = [self.ego]
        self.native.other_actors = [self.peer] if route == 25378 else []
        self.lanes = {}
        self.map = Obj(
            get_waypoint=lambda p, project_to_road: self.lanes.get(p.x)
            if not project_to_road
            else None
        )
        self.world = Obj(get_snapshot=lambda: self.snapshot)
        self.time = Obj(
            get_frame=lambda: self.game_frame, get_time=lambda: self.seconds
        )
        self.provider = Obj(get_world=lambda: self.world)
        self.act = None
        self.manager = type(
            "ScenarioManager",
            (),
            {
                "_tick_scenario": lambda manager: self.act(),
                "stop_scenario": lambda manager: self.act(),
            },
        )()
        self.manager.scenario = Obj(map=self.map, list_scenarios=[self.native])
        self.manager.ego_vehicles = [self.ego]
        self.spec = {"type": family, "scenario_id": "scenario:1", "name": self.name}
        self.identity = Identity.for_attempt("ab" * 16, route, "000001-" + "cd" * 16)
        self.output = parent / "candidate"
        self.journal = ExposureJournal(
            parent, self.output, self.identity, "cpu_contract_fixture", **limits
        )
        self.runtime = ExposureRuntime(self.journal, self.spec)
        self.distance = behavior("DriveDistance", _actor=self.ego)
        self.timeout = behavior("ScenarioTimeout")
        self.wait = behavior(
            "WaitEndIntersection", actor=self.ego, _inside_junction=False
        )
        self.main_nodes = [self.distance, self.timeout]
        self.tree()

    def tree(self, *nodes):
        body = Sequence(
            self.family, children=list(nodes) or [Parallel(children=self.main_nodes)]
        )
        self.native.behavior_tree = Sequence(
            "route wrapper", children=[behavior("Trigger"), body]
        )

    def frame(self, frame, samples, *, game_frame=None, timestamp_last_run=None):
        self.seconds = frame / 20.0
        self.game_frame = frame if game_frame is None else game_frame
        data = {}
        for key, (x, lane, *actual) in samples.items():
            pos = point(x, z=4)
            transform = Obj(location=pos, rotation=Obj(pitch=0.0, yaw=45.0, roll=0.0))
            data[key] = Obj(
                id=actual[0] if actual else key,
                get_transform=lambda t=transform: t,
                get_velocity=lambda: point(1),
            )
            self.lanes[x] = lane
        self.data = data
        self.snapshot = Obj(
            frame=frame, timestamp=Obj(elapsed_seconds=self.seconds), find=data.get
        )
        self.manager._timestamp_last_run = (
            self.seconds if timestamp_last_run is None else timestamp_last_run
        )
        self.clock = Clock(frame, to_us(self.seconds), to_us(self.seconds), frame * 100)

    def sample(self):
        self.runtime.after_tick(
            self.manager, self.snapshot, self.clock, self.time, lambda: None
        )

    def event(self, frame, *, subject=1, peer=2, occurred_us=None, **extra):
        time = to_us(frame / 20.0)
        row = {
            "schema": SCHEMA,
            **vars(self.identity),
            "event_id": "off:criterion:1/event:1",
            "original_event_key": "criterion:1/event:1",
            "revision": 1,
            "event_type": "COLLISION_VEHICLE",
            "criterion": "CollisionTest",
            "criterion_subject_id": subject,
            "actor_id": peer,
            "occurred_world_frame": frame,
            "occurred_simulation_time_us": time if occurred_us is None else occurred_us,
            "occurred_route_time_us": time,
            "first_seen_world_frame": self.clock.world_frame,
            "first_seen_simulation_time_us": self.clock.simulation_time_us,
            "first_seen_route_time_us": self.clock.route_time_us,
            **vars(self.clock),
            **extra,
        }
        rows = []
        self.runtime.emit(lambda stream, item: rows.append((stream, item)))(
            "official_events", row
        )
        assert rows == [("official_events", row)]
        return row

    def rows(self, kind):
        self.runtime.finish(True)
        return [
            row
            for line in self.journal.path.read_bytes().splitlines()
            if (row := json.loads(line))["kind"] == kind
        ]


class ExposureNativeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=RUNS)
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)

    def fixture(self, route, **limits):
        h = Harness(self.project, route, **limits)
        self.addCleanup(h.runtime.finish, False)
        return h

    def test_collision_actor_uses_occurrence_snapshot_then_reports_lane_transition(
        self,
    ):
        h = self.fixture(17569)
        h.frame(100, {1: (10, waypoint(-4)), 2: (88, waypoint(-3))})
        h.sample()
        h.frame(101, {1: (11, waypoint(-3)), 2: (99, waypoint(-3))})
        original = h.event(100)
        h.sample()
        (event,) = h.rows("official_event_observation")
        self.assertEqual(
            event["pair_snapshot"]["actor"]["pose"]["origin_xyz_m"], [88.0, 0.0, 4.0]
        )
        self.assertEqual(event["pair_snapshot"]["ego"]["lane"]["lane_id"], -4)
        self.assertEqual(event["first_seen"]["world_frame"], 101)
        self.assertEqual(event["occurred"]["world_frame"], 100)
        self.assertEqual(
            event["original"]["canonical_row_sha256"],
            sha256(
                (
                    json.dumps(original, sort_keys=True, separators=(",", ":")) + "\n"
                ).encode()
            ).hexdigest(),
        )
        self.assertIsNone(event["scenario_membership"])
        self.assertIsNone(event["ego_exposed"])
        _, second = h.rows("world_sample")
        self.assertEqual(second["ego_transition"]["from"]["world_frame"], 100)
        self.assertEqual(second["ego_transition"]["to_lane"]["lane_id"], -3)
        self.assertIsNone(second["target_lane_sequence"])

    def test_collision_rejects_stale_clock_wrong_actor_subject_and_sequence_gaps(self):
        h = self.fixture(17569)
        h.frame(100, {1: (10, waypoint(-4)), 2: (90, waypoint(-3), 97)})
        h.sample()
        h.frame(102, {1: (14, waypoint(-3)), 2: (91, waypoint(-3))})
        h.event(100)
        h.event(100, subject=7)
        h.event(100, occurred_us=5000001)
        h.event(100, attempt_id="foreign")
        h.event(101)
        h.sample()
        events = h.rows("official_event_observation")
        self.assertEqual(
            [row["pair_reason"] for row in events],
            [
                "exact_actor_pair_pose_unavailable",
                "event_subject_or_peer_mismatch",
                "exact_occurrence_snapshot_clock_unavailable",
                "exact_occurrence_snapshot_clock_unavailable",
            ],
        )
        self.assertTrue(all(row["pair_snapshot"] is None for row in events))
        self.assertEqual(h.journal.issues["foreign_official_event"], 1)
        self.assertIsNone(h.rows("world_sample")[-1]["ego_transition"])

    def test_snapshot_history_is_bounded_without_falling_back_to_first_seen(self):
        h = self.fixture(17569)
        for frame in range(100, 100 + HISTORY + 1):
            h.frame(frame, {1: (10, waypoint(-4)), 2: (11, waypoint(-4))})
            h.sample()
        h.event(100)
        (row,) = h.rows("official_event_observation")
        self.assertEqual(len(h.runtime.history), HISTORY)
        self.assertIsNone(row["pair_snapshot"])

    def test_capture_cap_remains_partial(self):
        h = self.fixture(17569, row_cap=1)
        for frame in (10, 11):
            h.frame(frame, {1: (10, waypoint(-4))})
            h.sample()
        self.assertEqual(len(h.rows("world_sample")), 1)
        state = json.loads((h.output / "status.json").read_bytes())
        self.assertEqual((state["state"], state["dropped_rows"]), ("partial", 1))
        self.assertFalse(state["final_statistics_eligible"])
        self.assertEqual(state["source_kind"], "cpu_contract_fixture")

    @unittest.skipIf(ASSET_ROOT is None, "pinned native source missing")
    def test_pinned_yield_update_and_termination_preserve_original_cleanup_order(self):
        h = self.fixture(25378)

        class Criterion:
            def terminate(self, new_status):
                self.super_status = new_status

        class Event:
            def __init__(self, event_type, frame):
                self.get_type = lambda: event_type
                self.get_frame = lambda: frame

            def set_message(self, message):
                self.get_message = lambda: message

        class YieldToEmergencyVehicleTest(Criterion):
            pass

        criterion = YieldToEmergencyVehicleTest()
        criterion.actor, criterion._ev = h.ego, h.peer
        criterion._terminated, criterion.events = False, []
        criterion.status = Status.RUNNING
        criterion.logger = Obj(debug=lambda *args: None)
        h.native.get_criteria = lambda: [criterion]
        criterion.test_status = "INIT"
        h.provider.get_location = (
            lambda handle: point(20 if handle.id == 1 else 10)
            if handle.is_alive
            else None
        )
        h.provider.get_transform = lambda handle: Obj(
            get_forward_vector=lambda: point(1)
        )
        h.provider.remove_actor_by_id = lambda _: setattr(h.peer, "is_alive", False)
        context = {
            "CarlaDataProvider": h.provider,
            "GameTime": h.time,
            "TrafficEvent": Event,
            "py_trees": py_trees,
            "TrafficEventType": Obj(
                YIELD_TO_EMERGENCY_VEHICLE=Obj(name="YIELD_TO_EMERGENCY_VEHICLE")
            ),
        }
        cls = YieldToEmergencyVehicleTest
        cls.update = native_method(
            "atomic_criteria.py", cls.__name__, "update", context
        )
        # The extracted function retains the pinned body, including the parent call.
        scope = dict(context)
        scope["super"] = lambda: super(cls, criterion)
        cls.terminate = native_method(
            "atomic_criteria.py", cls.__name__, "terminate", scope
        )
        cleanup = behavior("ActorDestroy", _actor=h.peer)
        type(cleanup).update = native_method(
            "atomic_behaviors.py", "ActorDestroy", "update", context
        )
        h.tree(cleanup)
        install_native(
            h.runtime,
            type(h.manager),
            [
                (cls, ("update", "terminate")),
                (type(cleanup), ("update",)),
            ],
            h.provider,
            h.time,
        )

        h.frame(100, {1: (20, waypoint(-2)), 2: (10, waypoint(-2))})
        h.act = criterion.update
        self.assertEqual(h.manager._tick_scenario(), Status.RUNNING)
        self.assertEqual(criterion.test_status, "FAILURE")
        h.sample()
        h.frame(101, {1: (20, waypoint(-2)), 2: (10, waypoint(-2))})

        def ordered():
            self.assertEqual(cleanup.update(), Status.SUCCESS)
            self.assertEqual(criterion.update(), Status.RUNNING)
            criterion.terminate(Status.INVALID)
            criterion.terminate(Status.INVALID)

        h.act = ordered
        h.manager._tick_scenario()
        h.sample()
        self.assertEqual(len(criterion.events), 1)
        rows = h.rows("native_call")
        self.assertEqual(
            [r["native_method"] for r in rows],
            ["update", "update", "update", "terminate", "terminate"],
        )
        self.assertEqual(
            [(r["world_frame"], r["sequence"]) for r in rows],
            [
                (100, 1),
                (101, 2),
                (101, 3),
                (101, 4),
                (101, 5),
            ],
        )
        self.assertEqual(rows[0]["pair_snapshot"]["actor_id"], 2)
        self.assertEqual(rows[1]["native_class"], "ActorDestroy")
        self.assertTrue(rows[1]["cleanup_handle_cleared"])
        self.assertEqual(rows[3]["criterion_actor_id"], 1)
        self.assertEqual(rows[3]["native_peer_actor_id"], 2)
        self.assertIsNone(rows[3]["pair_snapshot"])
        self.assertEqual(rows[3]["test_status_before"], "FAILURE")
        self.assertEqual(rows[3]["new_native_event"]["world_frame"], 101)
        self.assertIsNone(rows[4]["new_native_event"])

    def test_native_yield_stale_and_actor_replacement_dont_change_return_or_capture_pair(
        self,
    ):
        h = self.fixture(25378)

        class YieldToEmergencyVehicleTest:
            def update(self):
                return "native result"

        criterion = YieldToEmergencyVehicleTest()
        criterion.actor, criterion._ev, criterion.events = h.ego, h.peer, []
        h.native.get_criteria = lambda: [criterion]
        install_native(
            h.runtime,
            type(h.manager),
            [(type(criterion), ("update",))],
            h.provider,
            h.time,
        )
        h.act = criterion.update
        h.frame(100, {1: (20, waypoint(-2)), 2: (10, waypoint(-2))}, game_frame=99)
        self.assertEqual(h.manager._tick_scenario(), "native result")
        h.frame(
            101, {1: (20, waypoint(-2)), 2: (10, waypoint(-2))}, timestamp_last_run=5.0
        )
        self.assertEqual(h.manager._tick_scenario(), "native result")
        h.frame(102, {1: (20, waypoint(-2)), 2: (10, waypoint(-2))})
        for foreign in (actor(88), actor(2)):
            criterion._ev = foreign
            self.assertEqual(h.manager._tick_scenario(), "native result")
        criterion._ev = h.peer
        h.frame(103, {1: (20, waypoint(-2))})
        h.manager._tick_scenario()
        (row,) = h.rows("native_call")
        self.assertIsNone(row["pair_snapshot"])
        self.assertEqual(
            h.journal.issues["native_callback_clock_unaligned_or_stale"], 2
        )
        self.assertEqual(
            h.journal.issues["criterion_subject_or_native_peer_mismatch"], 2
        )

    def test_flow_native_roster_and_ego_junction_record_entry_exit_and_skip_absent_pose(
        self,
    ):
        h = self.fixture(2091)
        h.native._junction = Obj(id=77)
        h.native._source_wp, h.native._sink_wp = waypoint(-3), waypoint(-3)
        flow = behavior(
            "ActorFlow",
            _actor_list=[h.peer],
            _source_wp=h.native._source_wp,
            _sink_wp=h.native._sink_wp,
        )
        end = Sequence(children=[h.wait, h.distance])
        h.tree(Parallel(children=[end, flow, h.timeout]))
        type(flow).update = lambda node: self.flow_update(node)
        self.flow_update = lambda node: Status.RUNNING
        install_native(
            h.runtime, type(h.manager), [(type(flow), ("update",))], h.provider, h.time
        )
        h.act = flow.update
        for n, lane in [
            (100, waypoint(-2)),
            (101, waypoint(-2, 77)),
            (102, waypoint(-3)),
        ]:
            h.frame(n, {1: (7, lane), 2: (50, lane), 3: (60, lane)})
            h.wait.status = Status.SUCCESS if n == 102 else Status.RUNNING
            h.manager._tick_scenario()
            h.sample()
        newcomer = actor(4)
        self.flow_update = lambda node: (
            node._actor_list.append(newcomer) or Status.RUNNING
        )
        h.frame(103, {1: (8, waypoint(-3)), 2: (51, waypoint(-3))})
        h.manager._tick_scenario()
        h.sample()
        self.flow_update = lambda node: Status.RUNNING
        h.frame(
            104,
            {1: (8, waypoint(-3)), 2: (51, waypoint(-3)), 4: (70, waypoint(-3), 40)},
        )
        h.manager._tick_scenario()
        h.sample()
        rows = h.rows("native_call")
        self.assertEqual(
            [r["flow_actor_ids_before"] for r in rows], [[2], [2], [2], [2], [2, 4]]
        )
        self.assertEqual(
            rows[1]["flow_roster_before"][0]["junction_transition"]["kind"],
            "map_junction_entry",
        )
        self.assertEqual(
            rows[2]["flow_roster_before"][0]["junction_transition"]["kind"],
            "map_junction_exit",
        )
        self.assertEqual(rows[3]["flow_actor_ids_after"], [2, 4])
        self.assertIsNone(rows[4]["flow_roster_before"][1]["snapshot"]["pose"])
        world = h.rows("world_sample")
        self.assertEqual(world[1]["ego_transition"]["kind"], "map_junction_entry")
        self.assertEqual(world[2]["ego_transition"]["kind"], "map_junction_exit")
        self.assertEqual(world[2]["wait_end_intersection"], "SUCCESS")
        self.assertIsNone(world[2]["scenario_success"])
        self.assertNotIn(3, rows[2]["flow_actor_ids_before"])

    def test_flow_inventory_rejects_duplicate_or_excess_members_and_preserves_exception(
        self,
    ):
        h = self.fixture(2091)
        flow = behavior("ActorFlow", _actor_list=[actor(i) for i in range(2, 11)])
        h.tree(Parallel(children=[flow]))

        def crash(_):
            raise ValueError("original native error")

        type(flow).update = crash
        install_native(
            h.runtime, type(h.manager), [(type(flow), ("update",))], h.provider, h.time
        )
        h.act = flow.update
        for frame, handles in [(100, flow._actor_list), (101, [h.peer, actor(2)])]:
            flow._actor_list = handles
            h.frame(frame, {1: (7, waypoint(-2)), 2: (50, waypoint(-2))})
            with self.assertRaisesRegex(ValueError, "original native error"):
                h.manager._tick_scenario()
        rows = h.rows("native_call")
        self.assertFalse(any(r["call_completed"] for r in rows))
        self.assertEqual(
            [r["flow_inventory_reason"] for r in rows],
            [
                "native_flow_actor_cap",
                "native_flow_actor_ids_ambiguous",
            ],
        )
        self.assertTrue(all(r["flow_roster_before"] is None for r in rows))

    @unittest.skipIf(ASSET_ROOT is None, "pinned native source missing")
    def test_pinned_flow_update_retains_removed_actor_pre_tick_sample(self):
        h = self.fixture(2091)
        source, sink = waypoint(-3), waypoint(-3)
        h.native._source_wp, h.native._sink_wp = source, sink
        h.native._junction, h.native._direction = Obj(id=77), "opposite"
        flow = behavior(
            "ActorFlow",
            _actor_list=[h.peer],
            _source_wp=source,
            _sink_wp=sink,
            _collision_sensor_list=[None],
            _source_location=point(1),
            _sink_location=point(50),
            _source_transform=None,
            _sink_dist=1,
            _spawn_dist=20,
        )
        h.peer.destroy = lambda: setattr(h.peer, "is_alive", False)
        flow._spawn_actor = lambda transform: flow._actor_list.append(actor(8))
        h.provider.get_location = lambda actor: point(50)
        type(flow).update = native_method(
            "atomic_behaviors.py",
            "ActorFlow",
            "update",
            {"CarlaDataProvider": h.provider, "py_trees": py_trees},
        )
        h.tree(Parallel(children=[flow]))
        install_native(
            h.runtime, type(h.manager), [(type(flow), ("update",))], h.provider, h.time
        )
        h.act = flow.update
        h.frame(100, {1: (7, waypoint(-2, 77)), 2: (50, waypoint(-3, 77))})
        self.assertEqual(h.manager._tick_scenario(), Status.RUNNING)
        h.sample()
        (row,) = h.rows("native_call")
        self.assertEqual(row["flow_actor_ids_before"], [2])
        self.assertEqual(row["flow_actor_ids_after"], [8])
        self.assertEqual(row["native_flow_direction"], "opposite")
        self.assertEqual(
            row["flow_roster_before"][0]["snapshot"]["lane"]["junction_id"], 77
        )
        self.assertFalse(h.peer.is_alive)

    def test_sidecar_enabled_keeps_primary_streams_and_applied_commands(self):
        journal = ExposureJournal(
            self.project, self.project / "sidecar", IDENTITY, "cpu_contract_fixture"
        )
        runtime = ExposureRuntime(journal, PLANNED["scenario:1"])
        off, original = produce(self.project / "off")
        on, selected = produce(self.project / "on", level_c=runtime)
        self.assertEqual(off.applied, on.applied)
        self.assertEqual(original.issues, selected.issues)
        for stream in STREAMS:
            self.assertEqual(
                list(map(without_monotonic, read_rows(original.root, stream))),
                list(map(without_monotonic, read_rows(selected.root, stream))),
            )
        self.assertTrue(journal.closed)

    def test_frozen_original_events_do_not_supply_missing_native_actor_pairs(self):
        index = RUNS / "phase6-w6-exposure-evidence/actual-exposure-audit-v3.json"
        if not index.is_file():
            self.skipTest("preserved evaluations are local")
        actual = json.loads(index.read_bytes())
        original_batch = (
            RUNS
            / "phase6-w4-dev10-ready/first-execution/handoff/dev10-first-final-compat.json"
        )
        technical_batch = (
            RUNS / "phase6-w6-tier-native/handoff/tier-native-verification-handoff.json"
        )
        groups = {
            "official_first_batch": (
                actual["official_first"],
                json.loads(original_batch.read_bytes())["routes"],
            ),
            "technical_batch_only": (
                actual["technical_only"],
                json.loads(technical_batch.read_bytes())["route_checks"],
            ),
        }
        checked = 0
        for group, (audits, records) in groups.items():
            for audit in audits:
                ids = audit["identity"]
                route = ids["route_id"]
                if route not in (17569, 25378):
                    continue
                record = next(row for row in records if row["route"] == route)
                seal = (
                    Path(record["attempts"][0]["seal"]["path"]) / "manifest.json"
                    if group == "official_first_batch"
                    else Path(record["sealed_manifest_path"])
                )
                self.assertEqual(
                    sha256(seal.read_bytes()).hexdigest(), audit["seal_sha256"]
                )
                event_file = seal.parent / "phase6/official_events.jsonl"
                rows = [
                    json.loads(line) for line in event_file.read_bytes().splitlines()
                ]
                (incident,) = audit["target_official_events"]
                event = next(
                    row for row in rows if row["event_id"] == incident["event_id"]
                )
                case_dir = self.project / f"{route}-{group}"
                case_dir.mkdir()
                h = Harness(case_dir, route)
                h.journal.header.update(ids)
                h.runtime.ego = event["criterion_subject_id"]
                at = incident["occurred"]
                # The old seal has no retained peer ActorSnapshot or native Criterion witness.
                # Replay the sealed event as the sole event source and the exact clock only.
                h.runtime.history[at["world_frame"]] = (
                    at,
                    Obj(find=lambda identifier: None),
                    h.map,
                )
                h.runtime.queue_event(event)
                (observed,) = h.rows("official_event_observation")
                self.assertIsNone(observed["pair_snapshot"])
                self.assertIsNone(observed["scenario_membership"])
                self.assertIsNone(observed["ego_exposed"])
                self.assertEqual(observed["actor_id"], event["actor_id"])
                self.assertEqual(observed["occurred"], at)
                self.assertEqual(
                    sha256(seal.read_bytes()).hexdigest(), audit["seal_sha256"]
                )
                checked += 1
        self.assertEqual(checked, 4)

    def test_selection_requires_exact_plan_scope_and_keeps_normal_launch_unchanged(
        self,
    ):
        h = self.fixture(17569)
        identity = h.identity
        run = self.project / identity.evaluation_batch_id
        context = run / "attempts/17569" / identity.attempt_id / "attempt.json"
        context.parent.mkdir(parents=True)
        write_json(context, {})
        output = run / "exposure-observations/17569" / identity.attempt_id
        output.parent.mkdir(parents=True)
        manifest = json.loads(MANIFEST.read_bytes())
        checked = {row["route"]: row for row in manifest["sets"]["dev10"]}
        args = Obj(exposure_preflight=True, evidence_mode="light")
        plan = build_plan(args, manifest, checked, "dev10", [17569]) | {
            "run_id": identity.evaluation_batch_id,
        }
        self.assertEqual(plan["phase6_exposure_preflight"]["role"], ROLE)
        for scope, mode in [([3255], "light"), ([17569], "full")]:
            with self.assertRaisesRegex(ValueError, "requires technical light"):
                build_plan(
                    Obj(exposure_preflight=True, evidence_mode=mode),
                    manifest,
                    checked,
                    "dev10",
                    scope,
                )
        env = {
            "EVO_PHASE6_LEVEL_C_PROJECT_ROOT": str(self.project),
            "EVO_PHASE6_LEVEL_C_OUTPUT": str(output),
            "EVO_PHASE6_EXPOSURE_PREFLIGHT": "1",
        }
        with patch.dict("os.environ", env, clear=True):
            write_json(
                run / "run.json",
                plan | {"phase6_exposure_preflight": {**selection(), "role": "wrong"}},
            )
            self.assertIsNone(
                selected(
                    context,
                    identity,
                    {"scenario:1": h.spec},
                    source_kind="cpu_contract_fixture",
                )
            )
            self.assertFalse(output.exists())
            write_json(run / "run.json", plan)
            runtime = selected(
                context,
                identity,
                {"scenario:1": h.spec},
                source_kind="cpu_contract_fixture",
            )
            self.assertIsNotNone(runtime)
            runtime.finish(False)
        runs = self.project / "CARLA/runs/check"
        commands = []
        for enabled in (False, True):
            attempt = runs / str(enabled) / "attempts/17569/a"
            attempt.mkdir(parents=True)
            args = Obj(
                runs_dir=runs,
                port=2000,
                tm_port=8000,
                server_pid=1,
                exposure_preflight=enabled,
                evidence_mode="light",
            )
            with patch(
                "phase6_eval.subprocess.run", return_value=Obj(returncode=0)
            ) as process:
                launch_baseline(self.project, 17569, attempt, args)
            self.assertEqual(
                "EVO_PHASE6_EXPOSURE_PREFLIGHT" in process.call_args.kwargs["env"],
                enabled,
            )
            command = [
                part.replace(str(attempt), "<attempt>")
                for part in process.call_args.args[0]
            ]
            commands.append(command)
        self.assertEqual(*commands)
