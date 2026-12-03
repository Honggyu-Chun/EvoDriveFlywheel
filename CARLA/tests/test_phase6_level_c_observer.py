"""CPU shape fixtures for the unregistered Level C Pilot observer."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch

import py_trees

from test_phase6_level_c import ASSET_ROOT, SET_A
from test_phase6_observe import Point
from phase6_diagnostic_inputs import SealedAttempt
from phase6_eval import MANIFEST
from phase6_level_c_observer import (
    CandidateJournal,
    LevelCObserver,
    MAX_ACTORS,
    MAX_PENDING_EVENTS,
    ROUTES,
    encoded,
)
from phase6_records import Clock, Identity, JsonlBundle, Recorder


Status = py_trees.common.Status
Sequence = py_trees.composites.Sequence
Parallel = py_trees.composites.Parallel
RUNS = Path(__file__).resolve().parents[1] / "runs"


def behavior(cls, name=None, **properties):
    node = type(cls, (py_trees.behaviour.Behaviour,), {})(name or cls)
    vars(node).update(properties)
    return node


def actor(number, type_id="vehicle.example"):
    return Obj(id=number, type_id=type_id, is_alive=True)


def native_scenario(family, ego, lead_actor, support, ordinal=0):
    name = f"{family}_{ordinal + 1}"
    native = type(family, (), {})()
    native.config = Obj(name=name, route_var_name=f"ScenarioRouteNumber{ordinal}")
    native.ego_vehicles = [ego]
    arrival = behavior("InTimeToArrivalToLocation", _actor=ego)
    distance = behavior("InTriggerDistanceToLocation", _actor=ego)
    inner = Parallel("TriggerAdversaryStart", children=[arrival, distance])
    named = {"inner": inner, "arrival": arrival, "distance": distance}
    flag_reset = py_trees.blackboard.SetBlackboardVariable(
        "Reset Blackboard Variable", native.config.route_var_name, False
    )
    reset = Sequence("Scenario End", children=[flag_reset])
    if family == ROUTES[3255]:
        native.other_actors = [support, lead_actor]
        pre = behavior(
            "MovePedestrianWithEgo",
            "TrackActor",
            _actor=lead_actor,
            _reference_actor=ego,
        )
        outer = Parallel("ScenarioTrigger", children=[pre])
        restore = behavior("ActorTransformSetter", _actor=lead_actor)
        motion = behavior("KeepVelocity", "AdversaryCrossing", _actor=lead_actor)
        cleanup = behavior("ActorDestroy", "DestroyAdversary", _actor=lead_actor)
        end = behavior("DriveDistance", "EndCondition", _actor=ego)
        body = Sequence(family, children=[restore, inner, motion, cleanup, end])
        named.update(pre=pre, end=end)
    else:
        native.other_actors = [support, lead_actor]
        native._adversary_actor = lead_actor
        outer = behavior("WaitForBlackboardVariable")
        restore = behavior(
            "BatchActorTransformSetter", _actor_transform_list=[(lead_actor, None)]
        )
        motion = behavior("CutIn", _actor=lead_actor, _reference_actor=ego)
        follow = behavior("BasicAgentBehavior", _actor=lead_actor)
        movement = Sequence(children=[motion, follow])
        idle = behavior("Idle", _duration=30)
        parallel = Parallel("CutIn", children=[movement, idle])
        cleanup = behavior("ActorDestroy", _actor=lead_actor)
        body = Sequence(family, children=[restore, inner, parallel, cleanup])
        named.update(idle=idle, movement=movement, parallel=parallel, follow=follow)
    native.behavior_tree = Sequence(family, children=[outer, body, reset])
    named.update(
        restore=restore,
        motion=motion,
        cleanup=cleanup,
        reset=reset,
        flag_reset=flag_reset,
    )
    spec = {"scenario_id": f"scenario:{ordinal + 1}", "name": name, "type": family}
    return native, spec, named


class Snapshot:
    def __init__(self, clock, actors):
        self.frame = clock.world_frame
        self.timestamp = Obj(elapsed_seconds=clock.simulation_time_us / 1_000_000)
        self.samples = {
            key: Obj(
                get_transform=lambda p=Point(*position): Obj(location=p),
                get_velocity=lambda v=Point(*velocity): v,
            )
            for key, (position, velocity) in actors.items()
        }

    def find(self, actor_id):
        return self.samples.get(actor_id)


def waypoint(point, *, project_to_road):
    if project_to_road:
        raise AssertionError("fixtures only permit exact waypoint lookup")
    if point.z < 0:
        return None
    return Obj(
        road_id=12,
        section_id=0,
        lane_id=-1 if point.y < 1 else -2,
        lane_type="Driving",
        is_junction=False,
    )


def stamp(frame, sim=None):
    return Clock(
        frame,
        sim if sim is not None else frame * 50_000,
        frame * 50_000,
        frame * 100_000,
    )


def input_samples(actor_xyz=(12, 0, 1), *, primary=42):
    return {1: ((10, 0, 1), (4, 0, 0)), primary: (actor_xyz, (0, -1, 0))}


def read_rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


class Harness:
    def __init__(self, root, route, *, two=False, **limits):
        family = ROUTES[route]
        self.identity = Identity.for_attempt("1" * 32, route, "000001-" + "a" * 32)
        self.ego = actor(1)
        prefix = "walker.pedestrian" if route == 3255 else "vehicle."
        self.primary = actor(42, prefix + "fixture")
        self.support = actor(99)
        self.native, spec, self.nodes = native_scenario(
            family, self.ego, self.primary, self.support
        )
        self.specs = {spec["name"]: spec}
        self.manager = Obj(
            ego_vehicles=[self.ego],
            scenario=Obj(list_scenarios=[self.native], map=Obj(get_waypoint=waypoint)),
        )
        self.board = {self.native.config.route_var_name: False}
        if two:
            self.other = actor(84, prefix + "second")
            native, spec, self.other_nodes = native_scenario(
                family, self.ego, self.other, self.support, 1
            )
            self.manager.scenario.list_scenarios.append(native)
            self.specs[spec["name"]] = spec
            self.board[native.config.route_var_name] = True
        self.journal = CandidateJournal(
            root, root / "candidate", self.identity, "cpu_contract_fixture", **limits
        )
        self.observer = LevelCObserver(self.journal, self.specs)

    def tick(self, f, inputs=None, *, true_clock=None, game_time_frame=None):
        current = stamp(f)
        self.observer.after_tick(
            self.manager,
            Snapshot(
                true_clock or current, inputs if inputs is not None else input_samples()
            ),
            current,
            self.board,
            game_time_frame=f if game_time_frame is None else game_time_frame,
        )

    def publish(self, complete=True):
        self.observer.finish(complete)
        return read_rows(self.journal.path), json.loads(
            (self.journal.output / "status.json").read_bytes()
        )


def parking_walk(harness):
    harness.nodes["pre"].status = Status.RUNNING
    harness.tick(20, input_samples((12, 2, -100)))
    harness.tick(21, input_samples((13, 2, -100)))
    harness.board[harness.native.config.route_var_name] = True
    harness.nodes["pre"].status = Status.INVALID
    harness.nodes["restore"].status = Status.SUCCESS
    harness.nodes["inner"].status = Status.RUNNING
    harness.tick(22, input_samples((13, 2, -100)))
    harness.nodes["inner"].status = harness.nodes["distance"].status = Status.SUCCESS
    harness.nodes["motion"].status = Status.RUNNING
    harness.nodes["motion"]._start_time = 1.15
    harness.tick(23, input_samples((12, 2, 1)))
    harness.tick(24, input_samples((12, 1.5, 1)))


class LevelCObserverTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(RUNS, RUNS.resolve())
        area = TemporaryDirectory(dir=RUNS)
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)

    def harness(self, route=3255, **settings):
        harness = Harness(self.root, route, **settings)
        self.addCleanup(harness.observer.finish, False)
        return harness

    def test_parking_post_tick_preserves_native_state_and_spawn_movement_order(self):
        trial = self.harness()
        with patch.object(
            trial.native.behavior_tree,
            "tick",
            side_effect=AssertionError("must not tick"),
        ):
            parking_walk(trial)
        trial.nodes["cleanup"].status = Status.SUCCESS
        trial.nodes["cleanup"]._actor = None
        trial.primary.is_alive = False
        trial.nodes["end"].status = Status.RUNNING
        trial.tick(25, {1: input_samples()[1]})
        trial.nodes["end"].status = Status.SUCCESS
        trial.nodes["flag_reset"].status = Status.SUCCESS
        trial.board[trial.native.config.route_var_name] = False
        trial.tick(26, {1: input_samples()[1]})
        rows, status = trial.publish()
        self.assertEqual(status["state"], "complete")
        pre, underground, active, started, moving, end, reset = [
            r["scenarios"][0] for r in rows
        ]
        self.assertEqual(pre["actor_id"], 42)
        self.assertEqual([x["actor_id"] for x in pre["actor_roster"]], [99, 42])
        self.assertEqual(pre["nodes"]["pre_activation_relocation"]["status"], "RUNNING")
        self.assertFalse(pre["route_active"])
        self.assertIsNone(pre["actor_snapshot"]["lane"])
        self.assertEqual(
            underground["movement_between_snapshots"]["delta_xyz_m"], [1, 0, 0]
        )
        self.assertEqual(
            underground["movement_between_snapshots"]["interpretation"],
            "no_prior_confirmed_primary_behavior",
        )
        self.assertEqual(active["first_activation_observation"]["world_frame"], 22)
        self.assertIsNone(active["nodes"]["inner_trigger"]["first_success_observation"])
        self.assertEqual(
            started["nodes"]["inner_trigger"]["first_success_observation"][
                "world_frame"
            ],
            23,
        )
        self.assertEqual(started["nodes"]["ego_distance_trigger"]["status"], "SUCCESS")
        self.assertEqual(
            started["nodes"]["primary_behavior"]["first_running_observation"][
                "world_frame"
            ],
            23,
        )
        self.assertEqual(
            started["nodes"]["primary_behavior"]["native_game_time_start_us"], 1_150_000
        )
        self.assertIsNone(started["native_occurrence"])
        self.assertEqual(
            started["movement_between_snapshots"]["interpretation"],
            "no_prior_confirmed_primary_behavior",
        )
        self.assertEqual(
            moving["movement_between_snapshots"]["interpretation"],
            "after_observed_primary_running",
        )
        self.assertEqual(
            moving["movement_between_snapshots"]["delta_xyz_m"], [0, -0.5, 0]
        )
        self.assertEqual(moving["ego_to_actor_xyz_m"], [2, 1.5, 0])
        self.assertEqual(
            moving["actor_snapshot"]["pose"]["velocity_xyz_mps"], [0, -1, 0]
        )
        self.assertEqual(
            (
                rows[4]["ego_snapshot"]["lane"]["lane_id"],
                moving["actor_snapshot"]["lane"]["lane_id"],
            ),
            (-1, -2),
        )
        self.assertEqual(end["nodes"]["cleanup"]["status"], "SUCCESS")
        self.assertFalse(end["actor_roster"][1]["alive_post_tick"])
        self.assertEqual(
            end["actor_snapshot"]["reason"], "actor_absent_in_world_snapshot"
        )
        self.assertEqual(reset["nodes"]["route_reset_flag"]["status"], "SUCCESS")
        self.assertFalse(reset["route_active"])
        self.assertNotIn("outcome", moving)

    def test_staticcutin_idle_and_movement_branches_remain_distinct(self):
        trial = self.harness(26405)
        trial.board[trial.native.config.route_var_name] = True
        trial.nodes["inner"].status = Status.SUCCESS
        trial.nodes["motion"].status = Status.RUNNING
        trial.nodes["idle"].status = Status.RUNNING
        trial.tick(20)
        trial.nodes["parallel"].status = Status.SUCCESS
        trial.nodes["motion"].status = Status.INVALID
        trial.nodes["idle"].status = Status.SUCCESS
        trial.tick(21)
        trial.nodes["movement"].status = Status.SUCCESS
        trial.tick(22)
        trial.nodes["idle"].status = Status.INVALID
        trial.tick(23)
        rows, _ = trial.publish()
        selected = [r["scenarios"][0] for r in rows]
        self.assertEqual(
            selected[1]["observed_cutin_branch"], "observed_idle_30s_success"
        )
        self.assertEqual(
            selected[1]["nodes"]["idle_30s"]["first_success_observation"][
                "world_frame"
            ],
            21,
        )
        self.assertIsNone(selected[2]["observed_cutin_branch"])
        self.assertEqual(
            selected[2]["branch_reason"], "native_winner_unavailable_or_ambiguous"
        )
        self.assertEqual(
            selected[3]["observed_cutin_branch"], "observed_movement_sequence_success"
        )
        self.assertNotIn("success", selected[1])

    def test_dev10_common_observation_scopes_native_actors_without_inferring_outcome(
        self,
    ):
        manifest = json.loads(MANIFEST.read_bytes())
        for route in manifest["sets"]["dev10"]:
            ident, family = route["route"], route["scenario"]
            if ident in ROUTES:
                continue
            with self.subTest(route=ident):
                name = f"{family}_1"
                planned = {
                    name: {"name": name, "scenario_id": "scenario:1", "type": family}
                }
                identity = Identity.for_attempt("1" * 32, ident, "000001-" + "a" * 32)
                journal = CandidateJournal(
                    self.root, self.root / str(ident), identity, "cpu_contract_fixture"
                )
                observer = LevelCObserver(journal, planned, full_dev10=True)
                self.addCleanup(observer.finish, False)
                ego = actor(1)
                native = type(family, (), {})()
                native.config = Obj(name=name, route_var_name="ScenarioRouteNumber0")
                native.ego_vehicles = [ego]
                native.other_actors = [actor(42), actor(99)]
                body = behavior("Behavior", "Observed native body")
                native.behavior_tree = Sequence(family, children=[body])
                manager = Obj(
                    ego_vehicles=[ego],
                    scenario=Obj(list_scenarios=[], map=Obj(get_waypoint=waypoint)),
                )
                recorder = Recorder(
                    identity,
                    lambda _, row: observer.official_event(row)
                    if "event_id" in row
                    else None,
                )
                board = {native.config.route_var_name: False}
                with patch.object(
                    native.behavior_tree,
                    "tick",
                    side_effect=AssertionError("read only"),
                ):
                    for frame in (20, 21, 22):
                        if frame == 21:
                            manager.scenario.list_scenarios = [native]
                        if frame == 22:
                            board[native.config.route_var_name] = True
                            body.status = Status.SUCCESS
                        inputs = input_samples((12, 2, 1))
                        recorder.observe(stamp(frame), {})
                        observer.after_tick(
                            manager,
                            Snapshot(stamp(frame), inputs),
                            stamp(frame),
                            board,
                            game_time_frame=frame,
                        )
                for identifier in (42, 99):
                    recorder.official_event(
                        stamp(22),
                        f"native-{identifier}",
                        event_type="COLLISION_VEHICLE",
                        criterion="CollisionTest",
                        actor_id=identifier,
                        criterion_subject_id=1,
                        occurred_frame=22,
                    )
                if ident == 3514:
                    native.other_actors.extend(
                        actor(number) for number in range(100, 111)
                    )
                    observer.after_tick(
                        manager,
                        Snapshot(stamp(23), inputs),
                        stamp(23),
                        board,
                        game_time_frame=23,
                    )
                observer.finish(True)
                planned_only, inactive, active, *after = read_rows(journal.path)
                if ident == 3514:
                    capped = after.pop(0)["scenarios"][0]
                    self.assertEqual(
                        capped["actor_inventory_reason"],
                        "scenario_actor_inventory_capped",
                    )
                    self.assertEqual(len(capped["actor_roster"]), MAX_ACTORS)
                    status = json.loads((journal.output / "status.json").read_bytes())
                    self.assertEqual(status["state"], "partial")
                    self.assertEqual(
                        status["issues"], {"common_actor_inventory_cap": 1}
                    )
                linked, unavailable = after
                self.assertEqual(
                    planned_only["scenarios"][0]["reason"], "instance_not_seen"
                )
                self.assertFalse(inactive["scenarios"][0]["route_active"])
                details = active["scenarios"][0]
                self.assertEqual(
                    details["first_activation_observation"]["world_frame"], 22
                )
                self.assertEqual(details["native_nodes"][1]["status"], "SUCCESS")
                self.assertIsNone(details["observed_branch"])
                self.assertIsNone(details["ego_exposed"])
                self.assertIsNone(details["scenario_success"])
                visible, missing = details["actor_roster"]
                self.assertEqual(visible["actor_id"], 42)
                self.assertEqual(visible["snapshot"]["lane"]["lane_id"], -2)
                self.assertEqual(
                    visible["snapshot"]["pose"]["origin_xyz_m"], [12, 2, 1]
                )
                self.assertEqual(
                    missing["snapshot"]["reason"], "actor_absent_in_world_snapshot"
                )
                self.assertEqual(linked["instance_id"], details["instance_id"])
                self.assertIsNone(unavailable["scenario_id"])
                self.assertEqual(
                    unavailable["link_reason"],
                    "scenario_actor_and_ego_pair_unconfirmed_at_occurrence",
                )

    def test_changed_actor_and_duplicate_instance_do_not_inherit_evidence(self):
        trial = self.harness()
        parking_walk(trial)
        replacement = actor(77, "walker.pedestrian.replacement")
        trial.native.other_actors[1] = replacement
        trial.tick(25, input_samples(primary=77))
        trial.manager.scenario.list_scenarios.append(trial.native)
        trial.tick(26, input_samples(primary=77))
        rows, _ = trial.publish()
        replaced = rows[-2]["scenarios"][0]
        self.assertEqual(
            (replaced["prior_primary_actor_id"], replaced["actor_id"]), (42, 77)
        )
        self.assertEqual(replaced["instance_id"], "scenario:1/instance:2")
        self.assertIsNone(replaced["movement_between_snapshots"])
        self.assertEqual(
            replaced["node_binding_reason"], "pinned_tree_or_actor_binding_unconfirmed"
        )
        self.assertEqual(rows[-1]["scenarios"][0]["reason"], "ambiguous_instance_name")

    def test_separate_actors_link_the_exact_v01_event_and_finalize_pending_rows(self):
        trial = self.harness(two=True)
        parent = JsonlBundle(
            self.root / "parent-v01", trial.identity, "cpu_contract_fixture"
        )

        def emit(stream, row):
            parent(stream, row)
            if stream == "official_events":
                trial.observer.official_event(row)

        recorder = Recorder(trial.identity, emit)
        samples = input_samples() | {84: ((13, 2, 1), (0, -2, 0))}
        for frame in (20, 21):
            recorder.observe(stamp(frame), {})
            trial.tick(frame, samples)
        recorder.observe(stamp(22), {})
        for other, origin in ((84, 20), (99, 21), (42, 5)):
            recorder.official_event(
                stamp(22),
                f"collision-{other}",
                event_type="COLLISION_PEDESTRIAN",
                criterion="CollisionTest",
                actor_id=other,
                criterion_subject_id=1,
                occurred_frame=origin,
            )
        parent.finish(True)
        with self.assertRaisesRegex(ValueError, "outside existing Attempts"):
            CandidateJournal(
                self.root,
                parent.root / "forbidden",
                trial.identity,
                "cpu_contract_fixture",
            )
        # Finish without a later World sample to exercise the terminal event drain.
        rows, status = trial.publish()
        events = [row for row in rows if row["kind"] == "official_event_link"]
        self.assertEqual(len(events), 3)
        linked, support, stale = events
        self.assertEqual(
            (linked["actor_id"], linked["scenario_id"], linked["instance_id"]),
            (84, "scenario:2", "scenario:2/instance:1"),
        )
        self.assertEqual(
            (linked["occurred"]["world_frame"], linked["first_seen"]["world_frame"]),
            (20, 22),
        )
        self.assertIsNone(support["scenario_id"])
        self.assertEqual(
            support["link_reason"],
            "primary_actor_and_ego_pair_unconfirmed_at_occurrence",
        )
        self.assertIsNone(stale["scenario_id"])
        self.assertIsNotNone(stale["occurrence_reason"])
        self.assertEqual(
            status["journal"]["sha256"],
            hashlib.sha256(trial.journal.path.read_bytes()).hexdigest(),
        )
        original = read_rows(parent.root / "official_events.jsonl")
        for link, raw in zip(events, original, strict=True):
            self.assertEqual(
                link["original"]["canonical_row_sha256"],
                hashlib.sha256(encoded(raw)).hexdigest(),
            )
            self.assertEqual(link["original_event_key"], raw["original_event_key"])

    def test_writes_v01_event_unchanged_and_rejects_foreign_or_unaligned_inputs(self):
        trial = self.harness()
        parent = JsonlBundle(
            self.root / "parent-v01", trial.identity, "cpu_contract_fixture"
        )

        def emit(stream, row):
            parent(stream, row)
            if stream == "official_events":
                trial.observer.official_event(row)
                trial.observer.official_event({**row, "attempt_id": "wrong"})

        recorder = Recorder(trial.identity, emit)
        recorder.observe(stamp(20), {})
        recorder.official_event(
            stamp(20),
            "route-source",
            event_type="COLLISION_PEDESTRIAN",
            criterion="CollisionTest",
            actor_id=42,
            criterion_subject_id=1,
            occurred_frame=20,
        )
        trial.tick(20, true_clock=stamp(20, 9))
        trial.tick(20, game_time_frame=19)
        trial.tick(20)
        trial.tick(19)
        parent.finish(True)
        rows, status = trial.publish()
        self.assertEqual(len(rows), 2)
        self.assertEqual(status["state"], "partial")
        self.assertEqual(
            status["issues"]["snapshot_clock_unaligned_or_nonsequential"], 3
        )
        self.assertEqual(status["issues"]["foreign_official_event"], 1)
        (raw,) = read_rows(parent.root / "official_events.jsonl")
        self.assertEqual(raw["schema"], "phase6/v0.1")
        self.assertEqual(raw["attempt_id"], trial.identity.attempt_id)
        self.assertEqual(
            rows[1]["original"]["canonical_row_sha256"],
            hashlib.sha256(encoded(raw)).hexdigest(),
        )
        self.assertEqual(rows[1]["scenario_id"], "scenario:1")

    def test_duplicated_primary_actor_across_valid_instances_keeps_event_route_scoped(
        self,
    ):
        trial = self.harness()
        duplicate, spec, _ = native_scenario(
            ROUTES[3255], trial.ego, trial.primary, trial.support, 1
        )
        trial.manager.scenario.list_scenarios.append(duplicate)
        trial.specs[spec["name"]] = spec
        trial.observer = LevelCObserver(trial.journal, trial.specs)
        trial.tick(20)
        recorder = Recorder(
            trial.identity,
            lambda stream, row: trial.observer.official_event(row)
            if stream == "official_events"
            else None,
        )
        recorder.observe(stamp(20), {})
        recorder.official_event(
            stamp(20),
            "two-instance-collision",
            event_type="COLLISION_PEDESTRIAN",
            criterion="CollisionTest",
            actor_id=42,
            criterion_subject_id=1,
            occurred_frame=20,
        )
        rows, _ = trial.publish()
        self.assertIsNone(rows[-1]["instance_id"])
        self.assertEqual(rows[-1]["link_reason"], "ambiguous_actor_scope")

    def test_storage_caps_and_incomplete_flush_keep_existing_prefix(self):
        trial = self.harness(byte_cap=6_000, row_cap=1)
        trial.tick(20)
        trial.tick(21)
        trial.tick(22)
        first, status = trial.publish()
        self.assertEqual(
            (len(first), status["accepted_rows"], status["dropped_rows"]), (1, 1, 2)
        )
        self.assertEqual(status["issues"], {"row_cap": 1})
        self.assertLessEqual(status["journal"]["bytes"], 6000)
        self.assertEqual(status["state"], "partial")
        before = (trial.journal.output / "status.json").read_bytes()
        trial.observer.finish(True)
        self.assertEqual((trial.journal.output / "status.json").read_bytes(), before)
        tiny = CandidateJournal(
            self.root,
            self.root / "tiny",
            trial.identity,
            "cpu_contract_fixture",
            byte_cap=30,
        )
        tiny.append({"kind": "x" * 512})
        tiny.finish(False)
        tiny_status = json.loads((tiny.output / "status.json").read_bytes())
        self.assertEqual(tiny_status["issues"], {"byte_cap": 1})
        self.assertEqual(tiny_status["journal"]["bytes"], 0)
        self.assertFalse(tiny_status["upstream_completed"])

    def test_fsync_failure_marks_partial_and_preserves_retained_bytes(self):
        trial = self.harness()
        trial.tick(20)
        with patch(
            "phase6_level_c_observer.os.fsync",
            side_effect=[OSError("fixture flush"), None],
        ):
            rows, status = trial.publish()
        self.assertEqual(len(rows), 1)
        self.assertEqual(status["issues"], {"flush_failed": 1})
        self.assertEqual(status["state"], "partial")
        self.assertEqual(
            status["journal"]["sha256"],
            hashlib.sha256(trial.journal.path.read_bytes()).hexdigest(),
        )

    def test_event_queue_is_bounded_when_no_later_world_frame_arrives(self):
        trial = self.harness()
        recorder = Recorder(
            trial.identity,
            lambda stream, row: trial.observer.official_event(row)
            if stream == "official_events"
            else None,
        )
        recorder.observe(stamp(20), {})
        for index in range(MAX_PENDING_EVENTS + 1):
            recorder.official_event(
                stamp(20),
                f"source-{index}",
                event_type="VEHICLE_BLOCKED",
                criterion="AgentBlockedTest",
                actor_id=None,
                occurred_frame=20,
            )
        rows, status = trial.publish()
        self.assertEqual(len(rows), MAX_PENDING_EVENTS)
        self.assertEqual(status["issues"], {"pending_official_event_cap": 1})
        self.assertTrue(all(row["scenario_id"] is None for row in rows))

    @unittest.skipUnless(
        SET_A.is_file() and ASSET_ROOT is not None, "local native error seals required"
    )
    def test_native_set_a_error_seals_remain_readable_without_candidate_fields(self):
        for route in json.loads(SET_A.read_bytes())["routes"]:
            entry = route["export"]
            seal = Path(entry["path"])
            before = (seal / "manifest.json").read_bytes()
            attempt = SealedAttempt.open(ASSET_ROOT, seal, entry["manifest"]["sha256"])
            self.assertEqual(attempt.outcome["state"], "infrastructure_error")
            self.assertFalse(
                any("level-c-observations" in p for p in attempt.manifest["files"])
            )
            self.assertEqual((seal / "manifest.json").read_bytes(), before)
