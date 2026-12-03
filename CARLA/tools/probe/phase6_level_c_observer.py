"""Opt-in read-only Level C sidecar for pinned LEAD."""

from collections import Counter, OrderedDict, defaultdict
from dataclasses import asdict, dataclass, field
import hashlib
import json
import os
from pathlib import Path

from phase6_records import SCHEMA as PRODUCER_SCHEMA, to_us, vector


SCHEMA = "phase6-level-c-observation/candidate-v1"
ROUTES = {3255: "ParkingCrossingPedestrian", 26405: "StaticCutIn"}
CLOCK_FIELDS = ("world_frame", "simulation_time_us", "route_time_us")
STATES = {"INVALID", "RUNNING", "SUCCESS", "FAILURE"}
IDENTITY_FIELDS = ("evaluation_batch_id", "evaluation_run_id", "attempt_id", "route_id")
MAX_SCENARIOS = 8
MAX_ACTORS = 8
MAX_NODE_CHILDREN = 8
MAX_HISTORY = 512
MAX_PENDING_EVENTS = 64
MAX_EVENT_TEXT = 256
MAX_JOURNAL_BYTES = 32 * 1024**2


def encoded(row):
    return (
        json.dumps(row, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def clock_fields(row, prefix=""):
    return {name: row.get(prefix + name) for name in CLOCK_FIELDS}


def natural(value):
    return type(value) is int and value >= 0


def follows(previous, current):
    return (
        current["world_frame"] > previous["world_frame"]
        and current["simulation_time_us"] > previous["simulation_time_us"]
        and current["route_time_us"] >= previous["route_time_us"]
        and current["monotonic_time_ns"] >= previous["monotonic_time_ns"]
    )


def clock_at_or_before(a, b):
    if not all(natural(value) for value in (*a.values(), *b.values())):
        return False
    return a == b or (
        a["world_frame"] < b["world_frame"]
        and a["simulation_time_us"] < b["simulation_time_us"]
        and a["route_time_us"] <= b["route_time_us"]
    )


class CandidateJournal:
    """Bounded research output in a new directory separate from a Producer or seal."""

    schema = SCHEMA
    retained_frames = MAX_HISTORY
    pending_events = MAX_PENDING_EVENTS

    def __init__(
        self,
        project,
        output,
        identity,
        source_kind,
        *,
        byte_cap=MAX_JOURNAL_BYTES,
        row_cap=8192,
    ):
        project, output = Path(project), Path(output)
        if (
            project.resolve(strict=True) != project
            or output.resolve() != output
            or output == project
            or not output.is_relative_to(project)
            or not output.parent.is_dir()
            or any(
                (p / "manifest.json").exists() or (p / "attempt.json").exists()
                for p in output.parents
                if p.is_relative_to(project) and p != project
            )
        ):
            raise ValueError(
                "candidate path must be new and outside existing Attempts and seals"
            )
        if (
            source_kind not in {"cpu_contract_fixture", "carla_evaluation"}
            or not natural(byte_cap)
            or not natural(row_cap)
            or not 1 <= byte_cap <= MAX_JOURNAL_BYTES
            or not 1 <= row_cap <= 8192
        ):
            raise ValueError("candidate source or journal budget is invalid")
        self.header = {
            "schema": self.schema,
            **asdict(identity),
            "source_kind": source_kind,
            "data_role": "evaluation_only",
            "final_statistics_eligible": False,
        }
        self.output, self.byte_cap, self.row_cap = output, byte_cap, row_cap
        self.issues = Counter()
        self.rows = self.bytes = self.dropped = 0
        self.closed = self.blocked = False
        output.mkdir(mode=0o700)
        self.path = output / "level-c-observations.jsonl"
        (output / "status.json").write_bytes(
            encoded(self.header | {"state": "incomplete"})
        )
        self.stream = self.path.open("xb")

    def append(self, row):
        if self.closed:
            raise ValueError("candidate journal already finished")
        if self.blocked:
            self.dropped += 1
            return
        line = encoded(self.header | row)
        if self.rows == self.row_cap or self.bytes + len(line) > self.byte_cap:
            self.issues["row_cap" if self.rows == self.row_cap else "byte_cap"] += 1
            self.blocked = True
            self.dropped += 1
            return
        try:
            if self.stream.write(line) != len(line):
                raise OSError("short write")
        except OSError:
            self.issues["write_failed"] += 1
            self.blocked = True
            self.dropped += 1
            return
        self.rows += 1
        self.bytes += len(line)

    def finish(self, complete):
        if self.closed:
            return
        self.closed = True
        try:
            self.stream.flush()
            os.fsync(self.stream.fileno())
        except OSError:
            self.issues["flush_failed"] += 1
        finally:
            try:
                self.stream.close()
            except OSError:
                self.issues["close_failed"] += 1
        try:
            digest, size, lines, last = hashlib.sha256(), 0, 0, b""
            with self.path.open("rb") as handle:
                for block in iter(lambda: handle.read(64 * 1024), b""):
                    digest.update(block)
                    size += len(block)
                    lines += block.count(b"\n")
                    last = block[-1:]
            entry = {
                "file": self.path.name,
                "bytes": size,
                "sha256": digest.hexdigest(),
            }
            if size != self.bytes or lines != self.rows or size and last != b"\n":
                self.issues["retained_prefix_uncertain"] += 1
        except OSError:
            entry = None
            self.issues["hash_read_failed"] += 1
        status = self.header | {
            "state": "complete" if complete and not self.issues else "partial",
            "upstream_completed": complete,
            "journal": entry,
            "accepted_rows": self.rows,
            "dropped_rows": self.dropped,
            "limits": {
                "journal_bytes": self.byte_cap,
                "journal_rows": self.row_cap,
                "retained_world_frames": self.retained_frames,
                "pending_official_events": self.pending_events,
            },
            "issues": dict(self.issues),
        }
        try:
            pending = self.output / ".status.partial"
            with pending.open("xb") as handle:
                handle.write(encoded(status))
                handle.flush()
                os.fsync(handle.fileno())
            pending.replace(self.output / "status.json")
        except OSError:
            # The initial incomplete marker remains authoritative.
            self.issues["status_write_failed"] += 1


def actor_id(actor):
    value = getattr(actor, "id", None)
    return value if natural(value) else None


def status_name(node):
    name = getattr(getattr(node, "status", None), "name", None)
    return name if name in STATES else None


def child(parent, cls, name=None):
    matches = [
        node
        for node in getattr(parent, "children", ())
        if type(node).__name__ == cls
        and (name is None or getattr(node, "name", None) == name)
    ]
    return matches[0] if len(matches) == 1 else None


def xyz(point):
    return vector([float(point.x), float(point.y), float(point.z)], 3, "World XYZ")


def snapshot_actor(snapshot, actor, road_map):
    try:
        native = snapshot.find(actor)
        if native is None:
            return {
                "pose": None,
                "lane": None,
                "reason": "actor_absent_in_world_snapshot",
            }
        location = native.get_transform().location
        pose = {"frame": "carla_world", "origin_xyz_m": xyz(location)}
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return {"pose": None, "lane": None, "reason": "actor_snapshot_pose_unreadable"}
    try:
        pose["velocity_xyz_mps"] = xyz(native.get_velocity())
        pose["velocity_missing_reason"] = None
    except (AttributeError, RuntimeError, TypeError, ValueError):
        pose["velocity_xyz_mps"] = None
        pose["velocity_missing_reason"] = "actor_snapshot_velocity_unreadable"
    try:
        waypoint = road_map.get_waypoint(location, project_to_road=False)
        if waypoint is not None:
            lane = {
                "road_id": waypoint.road_id,
                "section_id": waypoint.section_id,
                "lane_id": waypoint.lane_id,
                "lane_type": str(waypoint.lane_type),
                "is_junction": bool(waypoint.is_junction),
            }
            return {"pose": pose, "lane": lane, "reason": None}
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return {"pose": pose, "lane": None, "reason": "native_lane_lookup_failed"}
    return {"pose": pose, "lane": None, "reason": "no_exact_map_waypoint"}


def node_bindings(instance, family, primary, ego):
    """Resolve the exact pinned node paths and check their Actor subjects."""
    wrapper = getattr(instance, "behavior_tree", None)
    pieces = getattr(wrapper, "children", ())
    if len(pieces) != 3 or getattr(pieces[1], "name", None) != family:
        return {}
    body, reset = pieces[1:]
    inner = child(body, "Parallel", "TriggerAdversaryStart")
    arrival = child(inner, "InTimeToArrivalToLocation")
    distance = child(inner, "InTriggerDistanceToLocation")
    if any(actor_id(getattr(n, "_actor", None)) != ego for n in (arrival, distance)):
        return {}
    common = {
        "inner_trigger": inner,
        "ego_arrival_trigger": arrival,
        "ego_distance_trigger": distance,
        "route_reset": reset,
    }
    reset_flag = child(reset, "SetBlackboardVariable")
    if (
        getattr(reset_flag, "variable_name", None) == instance.config.route_var_name
        and getattr(reset_flag, "variable_value", None) is False
    ):
        common["route_reset_flag"] = reset_flag
    if family == "ParkingCrossingPedestrian":
        restore = child(body, "ActorTransformSetter")
        motion = child(body, "KeepVelocity", "AdversaryCrossing")
        end = child(body, "DriveDistance", "EndCondition")
        if (
            any(
                actor_id(getattr(n, "_actor", None)) != primary
                for n in (restore, motion)
            )
            or actor_id(getattr(end, "_actor", None)) != ego
        ):
            return {}
        pre_activation = child(pieces[0], "MovePedestrianWithEgo")
        if (
            actor_id(getattr(pre_activation, "_actor", None)) != primary
            or actor_id(getattr(pre_activation, "_reference_actor", None)) != ego
        ):
            pre_activation = None
        cleanup = child(body, "ActorDestroy", "DestroyAdversary")
        if actor_id(getattr(cleanup, "_actor", None)) != primary:
            cleanup = None
        return common | {
            "restoration": restore,
            "primary_behavior": motion,
            "ego_end_condition": end,
            "cleanup": cleanup,
            "support_cleanup": child(body, "ActorDestroy", "DestroyBlocker"),
            "pre_activation_relocation": pre_activation,
        }
    parallel = child(body, "Parallel", "CutIn")
    sequence = child(parallel, "Sequence")
    motion = child(sequence, "CutIn")
    continuation = child(sequence, "BasicAgentBehavior")
    idle = child(parallel, "Idle")
    if (
        any(
            actor_id(getattr(n, "_actor", None)) != primary
            for n in (motion, continuation)
        )
        or actor_id(getattr(motion, "_reference_actor", None)) != ego
        or getattr(idle, "_duration", None) != 30
    ):
        return {}
    cleanup = [
        node
        for node in getattr(body, "children", ())
        if type(node).__name__ == "ActorDestroy"
        and actor_id(getattr(node, "_actor", None)) == primary
    ]
    restoration = child(body, "BatchActorTransformSetter")
    if (
        sum(
            actor_id(actor) == primary
            for actor, _ in getattr(restoration, "_actor_transform_list", ())
        )
        != 1
    ):
        restoration = None
    return common | {
        "restoration": restoration,
        "primary_behavior": motion,
        "cut_in_continuation": continuation,
        "cut_in_parallel": parallel,
        "movement_sequence": sequence,
        "idle_30s": idle,
        "cleanup": cleanup[0] if len(cleanup) == 1 else None,
    }


@dataclass
class Instance:
    native: object
    actor: int
    episode: int
    first_seen: dict
    nodes: dict = field(default_factory=dict)
    marks: dict = field(default_factory=dict)
    actor_first_seen: dict = field(default_factory=dict)
    previous_snapshot: dict | None = None


class LevelCObserver:
    """Observe existing post-tick state. No registration, monkeypatch or evaluator calls."""

    def __init__(self, journal, planned, *, full_dev10=False):
        family = ROUTES.get(journal.header["route_id"])
        if family is None and not full_dev10:
            raise ValueError(
                "Level C candidate is limited to the two registered Pilot Routes"
            )
        if len(planned) > MAX_SCENARIOS:
            raise ValueError("too many planned scenarios for candidate")
        self.plans = {
            name: (specifier["scenario_id"], specifier["type"])
            for name, specifier in planned.items()
            if (family is None or specifier["type"] == family)
            and specifier["name"] == name
        }
        if not self.plans or len({sid for sid, _ in self.plans.values()}) != len(
            self.plans
        ):
            raise ValueError("candidate requires a unique planned scenario identity")
        self.journal = journal
        self.manager = None
        self.ego = None
        self.last = None
        self.instances = {}
        self.history = OrderedDict()
        self.pending = []
        self.full_dev10 = full_dev10

    def mark(self, instance, key, condition, now):
        if condition and key not in instance.marks:
            instance.marks[key] = now
        return instance.marks.get(key)

    def sample_common(self, name, native, board, snapshot, road_map, now):
        """Record only scoped roster and native tree states for other Dev10 scenarios."""
        scenario_id, family = self.plans[name]
        key = native.config.route_var_name
        ordinal = scenario_id.removeprefix("scenario:")
        if (
            type(native).__name__ != family
            or not ordinal.isdecimal()
            or key != f"ScenarioRouteNumber{int(ordinal) - 1}"
            or [actor_id(actor) for actor in native.ego_vehicles] != [self.ego]
        ):
            return {
                "scenario_id": scenario_id,
                "reason": "native_instance_binding_unconfirmed",
            }, []
        instance = self.instances.get(scenario_id)
        if instance is None or instance.native is not native:
            episode = 1 if instance is None else instance.episode + 1
            instance = Instance(native, None, episode, now)
            self.instances[scenario_id] = instance
        instance_id = f"{scenario_id}/instance:{instance.episode}"
        try:
            flag = board.get(key)
        except (AttributeError, KeyError, RuntimeError):
            flag = None
        active = flag if type(flag) is bool else None
        wrapper = getattr(native, "behavior_tree", None)
        children = getattr(wrapper, "children", ())
        if len(children) > MAX_NODE_CHILDREN:
            self.journal.issues["common_node_inventory_cap"] += 1
        paths = [([], wrapper)] + [
            ([index], node) for index, node in enumerate(children[:MAX_NODE_CHILDREN])
        ]
        nodes = [
            {
                "path": path,
                "native_name": str(getattr(node, "name", ""))[:MAX_EVENT_TEXT],
                "native_class": type(node).__name__,
                "status": status_name(node),
                "missing_reason": None
                if status_name(node)
                else "native_node_status_unreadable",
            }
            for path, node in paths
            if node is not None
        ]
        native_actors = native.other_actors
        capped = len(native_actors) > MAX_ACTORS
        if capped:
            self.journal.issues["common_actor_inventory_cap"] += 1
        handles = native_actors[:MAX_ACTORS]
        ids = Counter(actor_id(actor) for actor in handles)
        roster, refs = [], []
        for handle in handles:
            identifier = actor_id(handle)
            if identifier is None or identifier == self.ego or ids[identifier] != 1:
                continue
            present = snapshot_actor(snapshot, identifier, road_map)
            alive = getattr(handle, "is_alive", None)
            roster.append(
                {
                    "actor_id": identifier,
                    "actor_binding_source": "other_actors",
                    "role": "scenario_actor_unclassified",
                    "alive_post_tick": alive if type(alive) is bool else None,
                    "snapshot": present,
                }
            )
            if not capped and present["pose"] is not None:
                refs.append((scenario_id, instance_id, identifier, self.ego))
        inventory_reason = (
            "scenario_actor_inventory_capped"
            if capped
            else "scenario_actor_inventory_has_unknown_or_duplicate_id"
            if len(roster) != len(handles)
            else "native_other_actors_empty_dynamic_actors_unconfirmed"
            if not roster
            else None
        )
        return {
            "scenario_id": scenario_id,
            "instance_id": instance_id,
            "native_name": name,
            "family": family,
            "route_var": key,
            "ego_actor_id": self.ego,
            "first_instance_observation": instance.first_seen,
            "route_active": active,
            "first_activation_observation": self.mark(
                instance, "route_active", active is True, now
            ),
            "route_activation_reason": "blackboard_flag_unavailable"
            if active is None
            else None,
            "actor_roster": roster,
            "actor_inventory_reason": inventory_reason,
            "native_nodes": nodes,
            "node_binding_reason": "behavior_tree_unavailable" if not nodes else None,
            "native_occurrence": None,
            "occurrence_reason": "post_tick_poll_records_observed_state_only",
            "observed_branch": None,
            "ego_exposed": None,
            "scenario_success": None,
            "interpretation_reason": "scenario_specific_semantics_or_encounter_policy_unverified",
        }, refs

    def sample_instance(self, name, native, board, snapshot, road_map, now, ego_pose):
        scenario_id, family = self.plans[name]
        config = native.config
        key = getattr(config, "route_var_name", None)
        ordinal = scenario_id.removeprefix("scenario:")
        if (
            type(native).__name__ != family
            or not ordinal.isdecimal()
            or key != f"ScenarioRouteNumber{int(ordinal) - 1}"
        ):
            return {
                "scenario_id": scenario_id,
                "reason": "fixed_class_or_route_var_unconfirmed",
            }, None
        actors = native.other_actors
        primary = (
            actors[1]
            if family == "ParkingCrossingPedestrian" and len(actors) > 1
            else getattr(native, "_adversary_actor", None)
        )
        primary_id = actor_id(primary)
        expected_type = (
            "walker." if family == "ParkingCrossingPedestrian" else "vehicle."
        )
        if (
            primary_id is None
            or primary_id == self.ego
            or len(actors) > MAX_ACTORS
            or not str(getattr(primary, "type_id", "")).startswith(expected_type)
            or sum(actor_id(a) == primary_id for a in actors) != 1
        ):
            return {
                "scenario_id": scenario_id,
                "reason": "primary_actor_binding_or_inventory_unconfirmed",
            }, None
        if [actor_id(a) for a in native.ego_vehicles] != [self.ego]:
            return {"scenario_id": scenario_id, "reason": "scenario_ego_mismatch"}, None

        old = self.instances.get(scenario_id)
        current = old
        if old is None or old.native is not native or old.actor != primary_id:
            current = Instance(
                native, primary_id, 1 if old is None else old.episode + 1, now
            )
            current.nodes = node_bindings(native, family, primary_id, self.ego)
            self.instances[scenario_id] = current
        elif not current.nodes:
            current.nodes = node_bindings(native, family, primary_id, self.ego)
        try:
            active = board.get(key)
        except (AttributeError, KeyError, RuntimeError):
            active = None
        if type(active) is not bool:
            active = None
        states = {}
        for node_key, node in current.nodes.items():
            if (status := status_name(node)) is not None:
                states[node_key] = {
                    "native_name": node.name,
                    "native_class": type(node).__name__,
                    "status": status,
                    "first_running_observation": self.mark(
                        current, node_key + ":running", status == "RUNNING", now
                    ),
                    "first_success_observation": self.mark(
                        current, node_key + ":success", status == "SUCCESS", now
                    ),
                    "first_failure_observation": self.mark(
                        current, node_key + ":failure", status == "FAILURE", now
                    ),
                }
                if type(node).__name__ in ("KeepVelocity", "Idle"):
                    started = getattr(node, "_start_time", None)
                    start_us = None
                    if (
                        status in {"RUNNING", "SUCCESS"}
                        and type(started) in (int, float)
                        and started > 0
                    ):
                        try:
                            candidate = to_us(started)
                            if candidate <= now["route_time_us"]:
                                start_us = candidate
                        except ValueError:
                            pass
                    states[node_key]["native_game_time_start_us"] = start_us
                    states[node_key]["native_start_time_reason"] = (
                        "native_GameTime_start_unavailable_or_unaligned"
                        if start_us is None
                        else None
                    )
        pose = snapshot_actor(snapshot, primary_id, road_map)
        actor_pose, ego_native_pose = pose["pose"], ego_pose["pose"]
        relative = None
        if actor_pose is not None and ego_native_pose is not None:
            relative = [
                actor - ego
                for actor, ego in zip(
                    actor_pose["origin_xyz_m"], ego_native_pose["origin_xyz_m"]
                )
            ]
        previous = current.previous_snapshot
        movement = None
        if (
            previous is not None
            and now["world_frame"] == previous["world_frame"] + 1
            and actor_pose is not None
            and previous["pose"] is not None
        ):
            movement = {
                "from_world_frame": previous["world_frame"],
                "delta_xyz_m": [
                    now_xyz - prev_xyz
                    for now_xyz, prev_xyz in zip(
                        actor_pose["origin_xyz_m"], previous["pose"]["origin_xyz_m"]
                    )
                ],
                "prior_post_tick_primary_status": previous["primary_status"],
                "interpretation": (
                    "after_observed_primary_running"
                    if previous["primary_status"] == "RUNNING"
                    and previous["inner_success"]
                    else "no_prior_confirmed_primary_behavior"
                ),
            }
        current.previous_snapshot = {
            "world_frame": now["world_frame"],
            "pose": actor_pose,
            "primary_status": states.get("primary_behavior", {}).get("status"),
            "inner_success": "inner_trigger:success" in current.marks,
        }
        roster = []
        for handle in actors:
            identifier = actor_id(handle)
            if identifier is not None:
                if (
                    identifier not in current.actor_first_seen
                    and len(current.actor_first_seen) < MAX_ACTORS
                ):
                    current.actor_first_seen[identifier] = now
                roster.append(
                    {
                        "actor_id": identifier,
                        "first_seen_in_instance": current.actor_first_seen.get(
                            identifier
                        ),
                        "alive_post_tick": getattr(handle, "is_alive", None),
                        "role": "primary" if identifier == primary_id else "supporting",
                    }
                )
        branch = None
        if (
            family == "StaticCutIn"
            and states.get("cut_in_parallel", {}).get("status") == "SUCCESS"
        ):
            movement_done = (
                states.get("movement_sequence", {}).get("status") == "SUCCESS"
            )
            idle_done = states.get("idle_30s", {}).get("status") == "SUCCESS"
            if movement_done != idle_done:
                branch = (
                    "observed_movement_sequence_success"
                    if movement_done
                    else "observed_idle_30s_success"
                )
        instance_id = f"{scenario_id}/instance:{current.episode}"
        return (
            {
                "scenario_id": scenario_id,
                "instance_id": instance_id,
                "native_name": name,
                "family": family,
                "route_var": key,
                "ego_actor_id": self.ego,
                "first_instance_observation": current.first_seen,
                "actor_id": primary_id,
                "actor_binding_source": "other_actors[1]"
                if family == "ParkingCrossingPedestrian"
                else "_adversary_actor",
                "prior_primary_actor_id": old.actor
                if old is not None and old is not current
                else None,
                "spawn_and_replacement_reason": "native_constructor_calls_not_observed_by_post_tick_poll",
                "actor_roster": roster,
                "route_active": active,
                "first_activation_observation": self.mark(
                    current, "route_active", active is True, now
                ),
                "route_activation_reason": "blackboard_flag_unavailable"
                if active is None
                else None,
                "nodes": states,
                "missing_nodes": sorted(
                    name for name in current.nodes if name not in states
                ),
                "node_binding_reason": None
                if current.nodes
                else "pinned_tree_or_actor_binding_unconfirmed",
                "observed_cutin_branch": branch,
                "branch_reason": (
                    "native_winner_unavailable_or_ambiguous"
                    if family == "StaticCutIn" and branch is None
                    else None
                ),
                "actor_snapshot": pose,
                "ego_to_actor_xyz_m": relative,
                "movement_between_snapshots": movement,
                "movement_reason": "no_consecutive_same_actor_pose"
                if movement is None
                else None,
                "occurrence_reason": "post_tick_poll_records_first_observed_state_only",
                "native_occurrence": None,
            },
            (scenario_id, instance_id, primary_id, self.ego) if actor_pose else None,
        )

    def after_tick(self, manager, snapshot, clock, board, *, game_time_frame):
        if self.journal.closed:
            return
        now = asdict(clock)
        try:
            aligned = (
                snapshot.frame == clock.world_frame == game_time_frame
                and to_us(snapshot.timestamp.elapsed_seconds)
                == clock.simulation_time_us
            )
        except (AttributeError, RuntimeError, TypeError, ValueError):
            aligned = False
        if not aligned or self.last is not None and not follows(self.last, now):
            self.journal.issues["snapshot_clock_unaligned_or_nonsequential"] += 1
            return
        ego_actors = manager.ego_vehicles
        ego = actor_id(ego_actors[0]) if len(ego_actors) == 1 else None
        if (
            ego is None
            or self.manager is not None
            and (manager is not self.manager or ego != self.ego)
        ):
            self.journal.issues["manager_or_ego_identity_changed"] += 1
            return
        self.manager, self.ego, self.last = manager, ego, now
        road_map = manager.scenario.map
        ego_pose = snapshot_actor(snapshot, ego, road_map)
        candidates = defaultdict(list)
        for native in manager.scenario.list_scenarios:
            name = getattr(getattr(native, "config", None), "name", None)
            if name in self.plans and len(candidates[name]) < 2:
                candidates[name].append(native)
        scenarios, refs = [], []
        for name, (identifier, family) in self.plans.items():
            natives = candidates[name]
            if len(natives) != 1:
                scenarios.append(
                    {
                        "scenario_id": identifier,
                        "reason": "instance_not_seen"
                        if not natives
                        else "ambiguous_instance_name",
                    }
                )
                continue
            try:
                if self.full_dev10 and family not in ROUTES.values():
                    sample, references = self.sample_common(
                        name, natives[0], board, snapshot, road_map, now
                    )
                else:
                    sample, ref = self.sample_instance(
                        name, natives[0], board, snapshot, road_map, now, ego_pose
                    )
                    references = [ref] if ref is not None else []
            except (AttributeError, RuntimeError, TypeError, ValueError):
                sample, references = (
                    {"scenario_id": identifier, "reason": "native_sample_unreadable"},
                    [],
                )
            scenarios.append(sample)
            refs.extend(references)
        self.history[clock.world_frame] = (clock_fields(now), refs)
        if len(self.history) > MAX_HISTORY:
            self.history.popitem(last=False)
        self.journal.append(
            {
                "kind": "world_sample",
                **now,
                "ego_actor_id": ego,
                "ego_snapshot": ego_pose,
                "scenarios": scenarios,
                "snapshot_phase": "world_tick_snapshot_before_current_tree_update",
                "behavior_phase": "post_tick_observation",
            }
        )
        self.flush_events()

    def official_event(self, row):
        """Queue the unchanged v0.1 event row from the existing Recorder emission."""
        if self.journal.closed:
            return
        if row.get("schema") != PRODUCER_SCHEMA or any(
            row.get(key) != self.journal.header[key] for key in IDENTITY_FIELDS
        ):
            self.journal.issues["foreign_official_event"] += 1
            return
        strings = ("event_id", "original_event_key", "event_type", "criterion")
        if not all(
            isinstance(row.get(key), str) and 0 < len(row[key]) <= MAX_EVENT_TEXT
            for key in strings
        ):
            self.journal.issues["invalid_official_event_identity"] += 1
            return
        first, occurred = (
            clock_fields(row, "first_seen_"),
            clock_fields(row, "occurred_"),
        )
        emitted_at = clock_fields(row)
        if (
            not clock_at_or_before(first, emitted_at)
            or not natural(row.get("revision"))
            or row["revision"] < 1
        ):
            self.journal.issues["invalid_official_event_clock_or_revision"] += 1
            return
        if len(self.pending) == MAX_PENDING_EVENTS:
            self.journal.issues["pending_official_event_cap"] += 1
            return
        native_id = row.get("native_event_id")
        if not natural(native_id) and not (
            isinstance(native_id, str) and len(native_id) <= MAX_EVENT_TEXT
        ):
            native_id = None
        self.pending.append(
            {
                "kind": "official_event_link",
                **{key: row[key] for key in strings},
                "revision": row["revision"],
                "native_event_id": native_id,
                "actor_id": actor_id_from_row(row, "actor_id"),
                "criterion_subject_id": actor_id_from_row(row, "criterion_subject_id"),
                "occurred": occurred,
                "first_seen": first,
                "emitted_at": emitted_at,
                "emitted_monotonic_time_ns": row.get("monotonic_time_ns"),
                "occurrence_reason": (
                    None
                    if clock_at_or_before(occurred, first)
                    else "native_occurrence_clock_missing_or_later_than_first_seen"
                ),
                "original": {
                    "file": "phase6/official_events.jsonl",
                    "canonical_row_sha256": hashlib.sha256(encoded(row)).hexdigest(),
                },
            }
        )

    def flush_events(self):
        for event in self.pending:
            when = event["occurred"]
            history = self.history.get(when["world_frame"])
            matches = []
            if event["occurrence_reason"] is not None:
                reason = "native_occurrence_clock_unavailable"
            elif history is None:
                reason = "occurrence_frame_not_observed_or_retained"
            elif history[0] != when:
                reason = "occurrence_clock_differs_from_observed_world_snapshot"
            else:
                subjects = (event["actor_id"], event["criterion_subject_id"])
                matches = [ref for ref in history[1] if ref[2:] == subjects]
                reason = (
                    None
                    if len(matches) == 1
                    else "ambiguous_actor_scope"
                    if matches
                    else "scenario_actor_and_ego_pair_unconfirmed_at_occurrence"
                    if self.full_dev10 and self.journal.header["route_id"] not in ROUTES
                    else "primary_actor_and_ego_pair_unconfirmed_at_occurrence"
                )
            event["scenario_id"], event["instance_id"] = (
                matches[0][:2] if len(matches) == 1 else (None, None)
            )
            event["ego_actor_id"] = (
                self.ego if self.ego == event["criterion_subject_id"] else None
            )
            event["link_reason"] = reason
            self.journal.append(event)
        self.pending.clear()

    def finish(self, complete):
        if not self.journal.closed:
            self.flush_events()
            self.journal.finish(complete)


def actor_id_from_row(row, key):
    value = row.get(key)
    return value if natural(value) else None
