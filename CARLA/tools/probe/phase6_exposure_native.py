"""Observe a bounded set of pinned native ScenarioRunner calls and world samples."""

from collections import Counter, OrderedDict
from dataclasses import asdict
from functools import wraps
from hashlib import sha256
import json
from math import isfinite
from time import monotonic_ns

from phase6_exposure_contract import ROUTES, SCHEMA, selection
from phase6_level_c_observer import (
    CandidateJournal,
    IDENTITY_FIELDS,
    actor_id,
    child,
    clock_at_or_before,
    clock_fields,
    encoded,
    follows,
    natural,
    status_name,
    xyz,
)
from phase6_records import Clock, SCHEMA as PRODUCER_SCHEMA, to_us, vector


HISTORY = 16
MAX_EVENTS = 64
ACTOR_CAP = 8
EVENT_TYPES = {
    25378: {"YIELD_TO_EMERGENCY_VEHICLE"},
    17569: {"COLLISION_VEHICLE"},
    2091: {"SCENARIO_TIMEOUT", "VEHICLE_BLOCKED"},
}
NO_OUTCOME = {
    "ego_exposed": None,
    "scenario_success": None,
    "interpretation_reason": "encounter_conflict_and_outcome_policy_unverified",
}


class ExposureJournal(CandidateJournal):
    schema = SCHEMA
    retained_frames = HISTORY
    pending_events = MAX_EVENTS


def aligned(snapshot, clock, frame):
    return (
        snapshot.frame == clock.world_frame == frame
        and to_us(snapshot.timestamp.elapsed_seconds) == clock.simulation_time_us
    )


def waypoint_facts(waypoint):
    if waypoint is None:
        return None
    fields = {
        key: getattr(waypoint, key) for key in ("road_id", "section_id", "lane_id")
    }
    if any(type(value) is not int for value in fields.values()):
        return None
    if type(waypoint.is_junction) is not bool:
        return None
    junction = waypoint.get_junction() if waypoint.is_junction else None
    junction_id = getattr(junction, "id", None)
    if waypoint.is_junction and not natural(junction_id):
        return None
    return fields | {"junction_id": junction_id, "is_junction": waypoint.is_junction}


def actor_sample(snapshot, identifier, road_map):
    try:
        native = snapshot.find(identifier)
    except (RuntimeError, TypeError, ValueError):
        native = None
    if not natural(identifier) or getattr(native, "id", None) != identifier:
        return {
            "pose": None,
            "lane": None,
            "reason": "snapshot_actor_absent_or_id_mismatch",
        }
    try:
        transform = native.get_transform()
        rotation = transform.rotation
        pose = {
            "frame": "carla_world",
            "origin_xyz_m": xyz(transform.location),
            "pitch_yaw_roll_deg": vector(
                [rotation.pitch, rotation.yaw, rotation.roll], 3, "World rotation"
            ),
        }
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return {"pose": None, "lane": None, "reason": "snapshot_pose_unreadable"}
    try:
        pose["velocity_xyz_mps"] = xyz(native.get_velocity())
        pose["velocity_reason"] = None
    except (AttributeError, RuntimeError, TypeError, ValueError):
        pose["velocity_xyz_mps"] = None
        pose["velocity_reason"] = "snapshot_velocity_unreadable"
    try:
        waypoint = road_map.get_waypoint(transform.location, project_to_road=False)
        lane = waypoint_facts(waypoint)
        if lane is not None:
            lane["s_m"] = waypoint.s if isfinite(waypoint.s) else None
    except (AttributeError, RuntimeError, TypeError, ValueError):
        lane = None
    return {
        "pose": pose,
        "lane": lane,
        "reason": None if lane else "exact_map_lane_unavailable",
    }


def transition(previous, now, lane, *, junction=None, continuous=True):
    """Observed bracketing samples only. Missing or skipped samples break continuity."""
    if not continuous or previous is None or lane is None:
        return None
    old, old_lane = previous
    if old_lane is None or old["world_frame"] + 1 != now["world_frame"]:
        return None
    if junction is None:
        keys = ("road_id", "section_id", "lane_id")
        kind = (
            "map_lane_id_changed"
            if any(old_lane[key] != lane[key] for key in keys)
            else None
        )
    else:
        was_inside = old_lane["junction_id"] == junction
        is_inside = lane["junction_id"] == junction
        kind = (
            ("map_junction_entry" if is_inside else "map_junction_exit")
            if was_inside != is_inside
            else None
        )
    if kind is None:
        return None
    return {
        "kind": kind,
        "from": old,
        "to": now,
        "from_lane": old_lane,
        "to_lane": lane,
    }


def one(nodes):
    return nodes[0] if len(nodes) == 1 else None


class ExposureRuntime:
    def __init__(self, journal, plan):
        self.journal = journal
        self.route = journal.header["route_id"]
        self.family = ROUTES[self.route]
        self.plan = plan
        self.manager = self.phase = self.instance = self.ego = None
        self.last = self.previous_ego = self.last_sample = None
        self.previous_flow = {}
        self.destroyed = set()
        self.history = OrderedDict()
        self.pending = []
        self.sequence = 0

    def guarded(self, action, *args):
        try:
            return action(*args)
        except Exception as error:
            self.journal.issues[f"{action.__name__}:{type(error).__name__}"] += 1
            return None

    def bind(self, manager):
        egos = manager.ego_vehicles
        ego = actor_id(egos[0]) if len(egos) == 1 else None
        scenario_id = self.plan["scenario_id"]
        native = one(
            [
                native
                for native in manager.scenario.list_scenarios
                if getattr(getattr(native, "config", None), "name", None)
                == self.plan["name"]
            ]
        )
        if (
            ego is None
            or native is None
            or type(native).__name__ != self.family
            or [actor_id(handle) for handle in native.ego_vehicles] != [ego]
            or native.config.route_var_name
            != f"ScenarioRouteNumber{int(scenario_id.split(':')[1]) - 1}"
            or self.instance is not None
            and (self.instance is not native or self.ego != ego)
        ):
            return None
        self.instance, self.ego = native, ego
        return native

    def native_ref(self):
        return {
            "scenario_id": self.plan["scenario_id"],
            "instance_id": self.plan["scenario_id"] + "/instance:1",
            "native_name": self.plan["name"],
            "family": self.family,
            "ego_actor_id": self.ego,
        }

    def body(self, native):
        return one(
            [
                node
                for node in native.behavior_tree.children
                if getattr(node, "name", None) == self.family
            ]
        )

    def junction(self, native):
        identifier = getattr(getattr(native, "_junction", None), "id", None)
        return identifier if natural(identifier) else None

    def flow_node(self, native):
        return child(child(self.body(native), "Parallel"), "ActorFlow")

    def before_native(self, node, method, provider, game_time):
        if self.manager is None or self.journal.closed or self.journal.blocked:
            return None
        native = self.bind(self.manager)
        if native is None:
            return None
        name = type(node).__name__
        roster = native.other_actors
        if name == "YieldToEmergencyVehicleTest":
            if not any(candidate is node for candidate in native.get_criteria()):
                return None
            subject = actor_id(node.actor)
            peer = actor_id(node._ev)
            if (
                subject != self.ego
                or node.actor is not native.ego_vehicles[0]
                or peer is None
                or peer == subject
                or len(roster) != 1
                or node._ev is not roster[0]
            ):
                return {"binding_reason": "criterion_subject_or_native_peer_mismatch"}
        elif name == "ActorDestroy":
            if (
                node is not child(self.body(native), "ActorDestroy")
                or node._actor is None
            ):
                return None
            subject, peer = self.ego, actor_id(node._actor)
            if (
                peer is None
                or peer == subject
                or len(roster) != 1
                or node._actor is not roster[0]
            ):
                return {"binding_reason": "cleanup_actor_or_native_peer_mismatch"}
        elif name == "ActorFlow":
            if node is not self.flow_node(native):
                return None
            subject, peer = self.ego, None
        else:
            return None

        previously_destroyed = peer in self.destroyed
        if name == "ActorDestroy":
            self.destroyed.add(peer)

        snapshot = provider.get_world().get_snapshot()
        clock = Clock(
            snapshot.frame,
            to_us(snapshot.timestamp.elapsed_seconds),
            to_us(game_time.get_time()),
            monotonic_ns(),
        )
        if (
            not aligned(snapshot, clock, game_time.get_frame())
            or snapshot.timestamp.elapsed_seconds != self.manager._timestamp_last_run
            or self.last is not None
            and not clock_at_or_before(self.last, clock_fields(asdict(clock)))
            or self.phase == "manager_tick"
            and self.last == clock_fields(asdict(clock))
        ):
            return {"binding_reason": "native_callback_clock_unaligned_or_stale"}

        self.sequence += 1
        row = {
            "kind": "native_call",
            **self.native_ref(),
            **asdict(clock),
            "sequence": self.sequence,
            "scope": self.phase,
            "native_class": name,
            "native_method": method,
            "criterion_actor_id": subject
            if name == "YieldToEmergencyVehicleTest"
            else None,
            "native_peer_actor_id": peer,
            "native_status_before": status_name(node),
            "test_status_before": getattr(node, "test_status", None),
            "terminated_before": getattr(node, "_terminated", None),
            **NO_OUTCOME,
        }
        if name == "ActorFlow":
            row.update(
                self.flow_sample(
                    native, node, snapshot, clock, update=method == "update"
                )
            )
        else:
            alive = getattr(roster[0], "is_alive", None)
            row["peer_alive_at_entry"] = alive if type(alive) is bool else None
            row["pair_snapshot"] = None
            if previously_destroyed or alive is not True:
                row["pair_reason"] = "peer_already_cleaned_or_liveness_unconfirmed"
            else:
                row.update(
                    self.pair(snapshot, self.manager.scenario.map, peer, subject)
                )
            if name == "YieldToEmergencyVehicleTest":
                row["criterion_event_count_before"] = len(node.events)
        return row

    def flow_inventory(self, node):
        handles = node._actor_list
        if len(handles) > ACTOR_CAP:
            self.journal.issues["native_flow_actor_cap"] += 1
            return None, len(handles), "native_flow_actor_cap"
        identifiers = [actor_id(handle) for handle in handles]
        distinct = Counter(identifiers)
        if (
            None in distinct
            or self.ego in distinct
            or any(count != 1 for count in distinct.values())
        ):
            return None, len(handles), "native_flow_actor_ids_ambiguous"
        return identifiers, len(handles), None

    def flow_sample(self, native, node, snapshot, clock, *, update):
        now = clock_fields(asdict(clock))
        ids, count, reason = self.flow_inventory(node)
        road_map = self.manager.scenario.map
        junction = self.junction(native)
        endpoints = {}
        for key in ("_source_wp", "_sink_wp"):
            waypoint = getattr(native, key, None)
            node_waypoint = getattr(node, key, None)
            endpoints[key] = (
                waypoint_facts(waypoint) if waypoint is node_waypoint else None
            )
        roster, current = None if ids is None else [], {}
        for handle, identifier in zip(node._actor_list, ids or ()):
            alive = getattr(handle, "is_alive", None)
            sample = (
                actor_sample(snapshot, identifier, road_map)
                if alive is True
                else {
                    "pose": None,
                    "lane": None,
                    "reason": "native_flow_actor_liveness_unconfirmed",
                }
            )
            lane = sample["lane"]
            previous = self.previous_flow.get(identifier)
            before = (
                previous[1:] if previous is not None and previous[0] is handle else None
            )
            roster.append(
                {
                    "actor_id": identifier,
                    "snapshot": sample,
                    "junction_transition": transition(
                        before, now, lane, junction=junction
                    )
                    if update and junction is not None
                    else None,
                }
            )
            current[identifier] = (handle, now, lane)
        self.previous_flow = current if update else {}
        return {
            "flow_actor_ids_before": ids,
            "flow_actor_count_before": count,
            "flow_roster_before": roster,
            "flow_inventory_reason": reason,
            "flow_source": "ActorFlow._actor_list at native call entry",
            "waypoints": endpoints,
            "native_flow_direction": "opposite"
            if getattr(native, "_direction", None) == "opposite"
            and all(endpoints.values())
            else None,
            "flow_waypoint_reason": None
            if all(endpoints.values())
            else "native_flow_waypoint_pair_unconfirmed",
            "native_junction_id": junction,
            "junction_reason": None
            if junction is not None
            else "native_junction_unavailable",
        }

    def after_native(self, row, node, result, completed, game_time):
        if row is None:
            return
        if "binding_reason" in row:
            self.journal.issues[row["binding_reason"]] += 1
            return
        if row["world_frame"] != game_time.get_frame() or row["route_time_us"] != to_us(
            game_time.get_time()
        ):
            self.journal.issues["native_callback_exit_clock_changed"] += 1
            return
        if not completed:
            self.journal.issues["native_call_incomplete"] += 1
        row.update(
            result_status=getattr(result, "name", None) if completed else None,
            call_completed=completed,
            monotonic_exit_time_ns=monotonic_ns(),
            test_status_after=getattr(node, "test_status", None),
            terminated_after=getattr(node, "_terminated", None),
        )
        if row["native_class"] == "ActorFlow":
            ids, count, reason = self.flow_inventory(node)
            row.update(
                flow_actor_ids_after=ids,
                flow_actor_count_after=count,
                flow_inventory_after_reason=reason,
            )
            if ids is None:
                self.previous_flow.clear()
            else:
                self.previous_flow = {
                    key: value
                    for key, value in self.previous_flow.items()
                    if key in ids
                }
        elif row["native_class"] == "ActorDestroy":
            row["cleanup_handle_cleared"] = completed and node._actor is None
        else:
            start = row["criterion_event_count_before"]
            added = len(node.events) - start
            row["criterion_event_count_after"] = len(node.events)
            row["new_native_event"] = None
            row["new_native_event_reason"] = "no_event_appended"
            if completed and added == 1:
                event = node.events[start]
                if (
                    event.get_frame() == row["world_frame"]
                    and event.get_type().name == "YIELD_TO_EMERGENCY_VEHICLE"
                ):
                    row["new_native_event"] = {
                        "index_in_criterion": start,
                        "world_frame": event.get_frame(),
                        "type": event.get_type().name,
                        "message": event.get_message()[:256],
                    }
                    row["new_native_event_reason"] = None
                else:
                    row["new_native_event_reason"] = (
                        "native_event_type_or_frame_mismatch"
                    )
            elif not completed or added != 0:
                row["new_native_event_reason"] = "native_event_change_unconfirmed"
        self.journal.append(row)

    def pair(self, snapshot, road_map, peer, subject):
        if not natural(peer) or peer == subject or self.ego != subject:
            return {
                "pair_snapshot": None,
                "pair_reason": "event_subject_or_peer_mismatch",
            }
        ego = actor_sample(snapshot, subject, road_map)
        actor = actor_sample(snapshot, peer, road_map)
        if ego["pose"] is None or actor["pose"] is None:
            return {
                "pair_snapshot": None,
                "pair_reason": "exact_actor_pair_pose_unavailable",
            }
        return {
            "pair_snapshot": {
                "ego_actor_id": subject,
                "actor_id": peer,
                "ego": ego,
                "actor": actor,
            },
            "pair_reason": None,
        }

    def emit(self, upstream):
        def writer(stream, row):
            upstream(stream, row)
            if (
                stream == "official_events"
                and row.get("event_type") in EVENT_TYPES[self.route]
            ):
                self.guarded(self.queue_event, row)

        return writer

    def queue_event(self, row):
        if row.get("schema") != PRODUCER_SCHEMA or any(
            row.get(key) != self.journal.header[key] for key in IDENTITY_FIELDS
        ):
            self.journal.issues["foreign_official_event"] += 1
            return
        if (
            any(
                not isinstance(row.get(key), str) or not 0 < len(row[key]) <= 256
                for key in ("event_id", "event_type", "original_event_key", "criterion")
            )
            or not natural(row.get("revision"))
            or row["revision"] < 1
        ):
            self.journal.issues["invalid_official_event_identity"] += 1
            return
        if len(self.pending) == MAX_EVENTS:
            self.journal.issues["pending_official_event_cap"] += 1
            return
        self.pending.append(
            {
                **{
                    key: row.get(key)
                    for key in (
                        "event_id",
                        "revision",
                        "original_event_key",
                        "native_event_id",
                        "event_type",
                        "criterion",
                        "criterion_subject_id",
                        "actor_id",
                    )
                },
                "occurred": clock_fields(row, "occurred_"),
                "first_seen": clock_fields(row, "first_seen_"),
                "emitted": clock_fields(row),
                "original": {
                    "file": "phase6/official_events.jsonl",
                    "canonical_row_sha256": sha256(encoded(row)).hexdigest(),
                },
            }
        )

    def flush_events(self):
        for event in self.pending:
            when = event["occurred"]
            saved = self.history.get(when["world_frame"])
            match = {
                "pair_snapshot": None,
                "pair_reason": "official_counterpart_or_scope_unconfirmed",
            }
            label = None
            if (
                not (
                    clock_at_or_before(when, event["first_seen"])
                    and clock_at_or_before(event["first_seen"], event["emitted"])
                )
                or saved is None
                or saved[0] != when
            ):
                match["pair_reason"] = "exact_occurrence_snapshot_clock_unavailable"
            elif self.route == 17569 and event["criterion"] == "CollisionTest":
                _, snapshot, road_map = saved
                match = self.pair(
                    snapshot, road_map, event["actor_id"], event["criterion_subject_id"]
                )
                if match["pair_snapshot"] is not None:
                    label = "route_collision_pair_at_source_recorded_occurrence_frame"
            self.journal.append(
                {
                    "kind": "official_event_observation",
                    **event,
                    **match,
                    "pair_source": label,
                    "scenario_membership": None,
                    **NO_OUTCOME,
                }
            )
        self.pending.clear()

    def after_tick(self, manager, snapshot, clock, game_time, blackboard):
        self.guarded(self.world_sample, manager, snapshot, clock, game_time)

    def world_sample(self, manager, snapshot, clock, game_time):
        if self.journal.closed:
            return
        if self.journal.blocked:
            self.journal.dropped += 1
            return
        now = clock_fields(asdict(clock))
        if not aligned(snapshot, clock, game_time.get_frame()) or (
            self.last_sample is not None
            and not follows(self.last_sample, asdict(clock))
        ):
            self.journal.issues["post_tick_clock_unaligned_or_stale"] += 1
            return
        self.last, self.last_sample = now, asdict(clock)
        native = self.bind(manager)
        if native is None:
            self.previous_ego = None
            self.journal.append(
                {
                    "kind": "world_sample",
                    **asdict(clock),
                    "native": None,
                    "reason": "unique_planned_native_instance_and_ego_unavailable",
                    **NO_OUTCOME,
                }
            )
            self.flush_events()
            return
        road_map = manager.scenario.map
        ego = actor_sample(snapshot, self.ego, road_map)
        junction = self.junction(native) if self.route == 2091 else None
        current_transition = (
            transition(self.previous_ego, now, ego["lane"], junction=junction)
            if (self.route == 17569 or junction is not None)
            else None
        )
        self.previous_ego = (now, ego["lane"])
        previous = {
            "ego_transition": current_transition,
            "native_junction_id": junction,
        }
        path = child(self.body(native), "Parallel")
        if self.route == 2091:
            end = child(path, "Sequence")
            wait = child(end, "WaitEndIntersection")
            dist = child(end, "DriveDistance")
            verified = actor_id(getattr(wait, "actor", None)) == self.ego and (
                actor_id(getattr(dist, "_actor", None)) == self.ego
            )
            previous.update(
                wait_end_intersection=status_name(wait) if verified else None,
                native_inside_junction_latch=getattr(wait, "_inside_junction", None)
                if verified
                else None,
                ego_drive_distance=status_name(dist) if verified else None,
                scenario_timeout=status_name(child(path, "ScenarioTimeout")),
                native_end_node_reason=None
                if verified
                else "native_end_branch_or_ego_binding_unconfirmed",
            )
        elif self.route == 17569:
            dist = child(path, "DriveDistance")
            previous.update(
                ego_drive_distance=status_name(dist)
                if actor_id(getattr(dist, "_actor", None)) == self.ego
                else None,
                scenario_timeout=status_name(child(path, "ScenarioTimeout")),
                target_lane_sequence=None,
                target_lane_sequence_reason="pinned_scenario_defines_no_target_lane_sequence",
            )
        self.history[clock.world_frame] = (
            (now, snapshot, road_map) if self.route == 17569 else (now, None, None)
        )
        if len(self.history) > HISTORY:
            self.history.popitem(last=False)
        self.journal.append(
            {
                "kind": "world_sample",
                **asdict(clock),
                **self.native_ref(),
                "ego_snapshot": ego,
                "snapshot_phase": "world_tick_before_behavior_update",
                "tree_phase": "post_tick_poll",
                **previous,
                **NO_OUTCOME,
            }
        )
        self.flush_events()

    def finish(self, complete):
        self.guarded(self.flush_events)
        self.journal.finish(complete)


def install_native(runtime, manager_cls, atomics, provider, game_time):
    """Wrap real call boundaries only in an explicitly selected evaluator process."""

    def scope(original, phase):
        @wraps(original)
        def around(manager, *args, **kwargs):
            runtime.manager, runtime.phase = manager, phase
            try:
                return original(manager, *args, **kwargs)
            finally:
                runtime.manager = runtime.phase = None

        return around

    def call(original, method):
        @wraps(original)
        def around(node, *args, **kwargs):
            before = runtime.guarded(
                runtime.before_native, node, method, provider, game_time
            )
            completed, result = False, None
            try:
                result = original(node, *args, **kwargs)
                completed = True
                return result
            finally:
                runtime.guarded(
                    runtime.after_native, before, node, result, completed, game_time
                )

        return around

    bindings = (
        [
            (manager_cls, "_tick_scenario", scope, "manager_tick"),
            (manager_cls, "stop_scenario", scope, "manager_stop"),
        ]
        if atomics
        else []
    )
    bindings.extend((cls, name, call, name) for cls, names in atomics for name in names)
    installed = []
    try:
        for owner, name, wrap, argument in bindings:
            original = getattr(owner, name)
            inherited = name not in vars(owner)
            setattr(owner, name, wrap(original, argument))
            installed.append((owner, name, original, inherited))
    except Exception:
        for owner, name, original, inherited in reversed(installed):
            if inherited:
                delattr(owner, name)
            else:
                setattr(owner, name, original)
        raise


def selected_exposure(root, output, context, identity, planned, source_kind):
    run = context.parents[3]
    route = identity.route_id
    expected = run / "exposure-observations" / str(route) / identity.attempt_id
    if (
        root.resolve(strict=True) != root
        or context.resolve(strict=True) != context
        or not context.is_relative_to(root)
        or output != expected
        or route not in ROUTES
        or len(planned) != 1
    ):
        raise ValueError("exposure candidate path, route or native plan differs")
    manifest = run / "run.json"
    if manifest.resolve(strict=True) != manifest:
        raise ValueError("exposure candidate requires a local physical Run manifest")
    plan = json.loads(manifest.read_bytes())
    (native_plan,) = planned.values()
    if (
        plan.get("run_id") != identity.evaluation_batch_id
        or plan.get("set") != "dev10"
        or not plan.get("route_ids")
        or route not in plan["route_ids"]
        or not set(plan["route_ids"]) <= ROUTES.keys()
        or plan.get("phase6_exposure_preflight") != selection()
        or not plan.get("phase6_observer")
        or any(
            key in plan
            for key in (
                "phase6_level_c_observer",
                "phase6_evidence",
                "phase6_video_tiers",
            )
        )
        or native_plan["type"] != ROUTES[route]
    ):
        raise ValueError("exposure candidate requires frozen technical light selection")
    journal = ExposureJournal(root, output, identity, source_kind)
    runtime = ExposureRuntime(journal, native_plan)
    if source_kind == "carla_evaluation":
        try:
            from leaderboard.scenarios.scenario_manager import ScenarioManager
            from srunner.scenariomanager.carla_data_provider import CarlaDataProvider
            from srunner.scenariomanager.scenarioatomics.atomic_behaviors import (
                ActorDestroy,
                ActorFlow,
            )
            from srunner.scenariomanager.scenarioatomics.atomic_criteria import (
                YieldToEmergencyVehicleTest,
            )
            from srunner.scenariomanager.timer import GameTime

            atomics = {
                25378: [
                    (YieldToEmergencyVehicleTest, ("update", "terminate")),
                    (ActorDestroy, ("update",)),
                ],
                2091: [(ActorFlow, ("update", "terminate"))],
                17569: [],
            }
            install_native(
                runtime, ScenarioManager, atomics[route], CarlaDataProvider, GameTime
            )
        except Exception:
            journal.issues["native_hook_install_failed"] += 1
            journal.finish(False)
            raise
    return runtime
