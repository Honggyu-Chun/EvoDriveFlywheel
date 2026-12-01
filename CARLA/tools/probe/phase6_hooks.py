"""Opt-in observers for the pinned evaluator. Upstream return values remain authoritative."""

import atexit
from collections import OrderedDict
from functools import wraps
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic_ns
from xml.etree import ElementTree

from phase6_records import (
    Clock,
    Identity,
    JsonlBundle,
    Recorder,
    ROUTE_TIMEOUT_CLOCK_MISSING,
    ROUTE_TIMEOUT_CRITERION,
    ROUTE_TIMEOUT_KEY,
    ROUTE_TIMEOUT_MESSAGE,
    ROUTE_TIMEOUT_SOURCE,
    ROUTE_TIMEOUT_TYPE,
    SNAPSHOT_VELOCITY_SOURCE,
    control_values,
    ego_pose,
    to_us,
    vector,
)


def xyz(point):
    return [float(point.x), float(point.y), float(point.z)]


def value(tensor, *, batch=False):
    if tensor is None:
        return None
    if not hasattr(tensor, "detach"):
        return tensor
    data = tensor.detach()
    return data[0].float().cpu().tolist() if batch else float(data.item())


def payload_value(original):
    """Translate native CARLA values without retaining handles or array payloads."""
    if original is None or isinstance(original, (str, bool, int, float)):
        return original
    if isinstance(original, dict):
        return {str(key): payload_value(val) for key, val in original.items()}
    if isinstance(original, (list, tuple)):
        return [payload_value(val) for val in original]
    if hasattr(original, "id"):
        return {
            "actor_id": int(original.id),
            "type_id": getattr(original, "type_id", None),
        }
    if all(hasattr(original, axis) for axis in "xyz"):
        return {"frame": "carla_world", "xyz_m": xyz(original)}
    return {
        "value": None,
        "reason": f"unsupported native type {type(original).__name__}",
    }


class Observers:
    def __init__(
        self,
        recorder,
        bundle,
        planned,
        world,
        game_time,
        blackboard,
        evidence=None,
        tiers=None,
        *,
        record_snapshot_velocity=False,
        level_c=None,
    ):
        self.recorder = recorder
        self.bundle = bundle
        self.planned = planned
        self.world = world
        self.game_time = game_time
        self.blackboard = blackboard
        self.evidence = evidence
        self.tiers = tiers
        self.record_snapshot_velocity = record_snapshot_velocity
        self.level_c = level_c
        self.observed_lane = None
        if evidence is not None and tiers is not None and tiers.cameras:
            evidence.tier_events = lambda clip, signal: self.tier(
                "request", clip, signal
            )
        self.manager = None
        self.agent = None
        self.ego = None
        self.clock = None
        self.sensor_clocks = OrderedDict()
        self.sensor_lock = Lock()
        self.prediction_handles = OrderedDict()
        self.control_handles = OrderedDict()
        self.criterion_handles = {}
        self.event_handles = {}
        self.activation = {}
        self.unknown_activation = set()
        self.complete = False

    def guard(self, label, action, *args):
        try:
            return action(*args)
        except Exception as error:
            self.bundle.fault(f"{label}:{type(error).__name__}")
            return None

    def capture(self, method, *args):
        try:
            return getattr(self.evidence, method)(*args)
        except Exception as error:
            issue = f"{method}:{type(error).__name__}"
            self.evidence.issues[issue] += 1
            self.bundle.fault(f"evidence:{issue}")
            return None

    def tier(self, method, *args):
        if self.tiers is None:
            return None
        try:
            return getattr(self.tiers, method)(*args)
        except Exception as error:
            issue = f"{method}:{type(error).__name__}"
            self.tiers.issues[issue] += 1
            if self.tiers.overview and method in ("stage", "tick", "finish"):
                self.tiers.route_issues.add(issue)
            if self.tiers.cameras:
                self.tiers.camera_issues.add(issue)
            self.bundle.fault(f"video_tiers:{issue}")
            return None

    def snapshot(self):
        snapshot = self.world().get_snapshot()
        return snapshot, Clock(
            int(snapshot.frame),
            to_us(snapshot.timestamp.elapsed_seconds),
            to_us(self.game_time.get_time()),
            monotonic_ns(),
        )

    def position(self, snapshot, clock):
        ego = snapshot.find(self.ego.id)
        if ego is None:
            return None, None
        transform = ego.get_transform()
        location, rotation = transform.location, transform.rotation
        box = self.ego.bounding_box.location
        offset = type(location)(x=box.x, y=box.y, z=box.z)
        center = transform.transform(offset) or offset
        pose = ego_pose(
            xyz(location), xyz(center), [rotation.pitch, rotation.yaw, rotation.roll]
        )
        if self.record_snapshot_velocity:
            try:
                velocity = vector(xyz(ego.get_velocity()), 3, "ego snapshot velocity")
            except (AttributeError, RuntimeError, TypeError, ValueError):
                velocity = None
            pose["snapshot_velocity"] = {
                "ego_actor_id": int(self.ego.id),
                "world_frame": clock.world_frame,
                "simulation_time_us": clock.simulation_time_us,
                "route_time_us": clock.route_time_us,
                "coordinate_frame": "carla_world",
                "unit": "m/s",
                "xyz_mps": velocity,
                "missing_reason": "Ego ActorSnapshot velocity unavailable or invalid"
                if velocity is None
                else None,
                "source": SNAPSHOT_VELOCITY_SOURCE,
            }
        waypoint = self.manager.scenario.map.get_waypoint(
            location, project_to_road=False
        )
        lane = (
            None
            if waypoint is None
            else {
                "road_id": int(waypoint.road_id),
                "section_id": int(waypoint.section_id),
                "lane_id": int(waypoint.lane_id),
                "lane_type": str(waypoint.lane_type),
                "is_junction": bool(waypoint.is_junction),
                "source": "CARLA Map.get_waypoint(project_to_road=False)",
            }
        )
        return pose, lane

    @staticmethod
    def remember(handles, native, identifier):
        handles[id(native)] = (native, identifier)
        if len(handles) > 32:
            handles.popitem(last=False)

    @staticmethod
    def lookup(handles, native):
        pair = handles.get(id(native))
        return pair[1] if pair is not None and pair[0] is native else None

    def on_load(self, manager, agent):
        self.manager, self.agent = manager, agent
        self.ego = manager.ego_vehicles[0]
        self.tier("load", agent)

    def on_sensor(self, callback, measurement):
        timestamp = getattr(measurement, "timestamp", None)
        frame = getattr(measurement, "frame", None)
        if timestamp is None or frame is None:
            return
        key = (callback._tag, int(frame))
        with self.sensor_lock:
            self.sensor_clocks[key] = to_us(timestamp)
            if len(self.sensor_clocks) > 1024:
                self.sensor_clocks.popitem(last=False)

    def observe(self, snapshot, clock, inputs):
        expected = self.agent.sensor_interface._sensors_objects.keys()
        if inputs is None:
            used = None
        else:
            with self.sensor_lock:
                used = {
                    tag: (int(entry[0]), self.sensor_clocks.get((tag, int(entry[0]))))
                    for tag, entry in inputs.items()
                }
        pose, lane = self.position(snapshot, clock)
        self.observed_lane = lane
        return self.recorder.observe(clock, used, expected, pose, lane)

    def before_step(self, agent, inputs, stamp):
        self.clock = None
        if agent is not self.agent:
            return
        snap, clock = self.snapshot()
        if abs(clock.route_time_us - to_us(stamp)) > 1:
            self.bundle.fault("agent_timestamp_differs_from_route_clock")
        observation_id = self.observe(snap, clock, inputs)
        self.clock = clock
        if self.evidence is not None:
            from phase6_live import SENSOR

            entry = inputs.get(SENSOR) if inputs is not None else None
            with self.sensor_lock:
                stamp = (
                    self.sensor_clocks.get((SENSOR, int(entry[0]))) if entry else None
                )
            self.capture("stage", clock, observation_id, entry, stamp)
        if self.tiers is not None and self.tiers.due(clock):
            from phase6_tier_context import CAMERAS

            with self.sensor_lock:
                cameras = {
                    tag: (int(frame), image, self.sensor_clocks.get((tag, int(frame))))
                    for tag, (frame, image) in (inputs or {}).items()
                    if tag in CAMERAS
                }
            self.tier("stage", clock, observation_id, cameras)
            if self.tiers.cameras:
                self.tier(
                    "context",
                    snap,
                    self.world(),
                    self.ego.id,
                    self.observed_lane,
                    getattr(self.manager.scenario.map, "name", None),
                )

    def on_prediction(self, prediction):
        if self.clock is None:
            return
        data = {
            "frame": "tfv6_plan_ego",
            "route_xy_m": value(prediction.route, batch=True),
            "waypoints_xy_m": value(prediction.future_waypoints, batch=True),
            "raw_target_speed_mps": value(prediction.target_speed_scalar),
        }
        data["missing_reasons"] = {
            key: "model output absent" for key, val in data.items() if val is None
        }
        key = self.recorder.predict(self.at_now(), data)
        self.remember(self.prediction_handles, prediction, key)
        self.tier("prediction", key, prediction, self.agent)

    def at_now(self):
        return Clock(
            self.clock.world_frame,
            self.clock.simulation_time_us,
            self.clock.route_time_us,
            monotonic_ns(),
        )

    def on_control(self, agent, prediction, control):
        if self.clock is None or agent is not self.agent:
            return
        key = self.lookup(self.prediction_handles, prediction)
        inference = agent.lead_config.evaluation.inference
        reference = {
            "prediction_id": key,
            "prediction_missing_reason": None
            if key
            else "input prediction object was not observed",
            "steer_modality": inference.steer_modality,
            "throttle_modality": inference.throttle_modality,
            "brake_modality": inference.brake_modality,
            "target_speed_mps": value(agent.agent_prediction.target_speed),
            "provenance": "TransfuserAgent.compute_control prediction argument and selected modalities",
        }
        if reference["target_speed_mps"] is None:
            reference["target_speed_missing_reason"] = (
                "postprocessed target speed absent"
            )
        control_id = self.recorder.generate_control(
            self.at_now(), control_values(control), reference
        )
        self.remember(self.control_handles, control, control_id)

    def on_return(self, agent, control):
        if (
            self.clock is None
            or agent is not self.agent
            or self.lookup(self.control_handles, control) is not None
        ):
            return
        # A new VehicleControl, including the initial brake override, has no observed controller reference.
        identifier = self.recorder.generate_control(
            self.at_now(),
            control_values(control),
            None,
            "agent returned a command without a traced controller reference",
        )
        self.remember(self.control_handles, control, identifier)

    def on_apply(self, vehicle, control):
        if self.ego is None or vehicle.id != self.ego.id:
            return
        _, clock = self.snapshot()
        identifier = self.lookup(self.control_handles, control)
        row = self.recorder.apply_control(clock, identifier, control_values(control))
        if self.evidence is not None:
            self.capture("applied", clock, row)

    def after_tick(self, manager, *, completed=False, unexpired_timeout=None):
        if manager is not self.manager:
            return
        snap, clock = self.snapshot()
        if self.evidence is not None:
            self.capture("tick", clock)
        if self.tiers is not None:
            applied, reason = (
                self.evidence.applied_for(clock)
                if self.evidence is not None
                else (None, "detailed control reference was not requested")
            )
            self.tier("tick", clock, applied, reason)
        if clock.world_frame not in self.recorder.frames:
            self.observe(snap, clock, None)
        self.sample_events(clock)
        if completed:
            node = self.terminal_route_timeout(manager)
            self.sample_route_timeout(
                manager,
                clock,
                node,
                phase="after_tick",
                transition=node is unexpired_timeout,
            )
        active_actors = self.sample_exposure(clock)
        if self.evidence is not None and self.evidence.details:
            self.guard("actor_risks", self.sample_risks, snap, clock, active_actors)
            self.capture("progress")
        self.tier("progress")
        if self.level_c is not None:
            self.level_c.after_tick(
                manager, snap, clock, self.game_time, self.blackboard
            )
        self.clock = None

    def sample_exposure(self, clock, final=False):
        active_actors = {}
        native = {
            item.config.name: item
            for item in list(self.manager.scenario.list_scenarios)
        }
        board = self.blackboard()
        for scenario_id, planned in self.planned.items():
            current = native.get(planned["name"])
            active, state, actors = None, None, []
            if current is not None:
                key = current.config.route_var_name
                try:
                    flag = board.get(key) if key else None
                except KeyError:
                    flag = None
                active = flag if isinstance(flag, bool) else None
                state = current.scenario_tree.status.name
                live = [
                    actor
                    for actor in current.other_actors
                    if actor is not None and actor.is_alive
                ]
                actors = sorted(int(actor.id) for actor in live)
                if (
                    active is True
                    and self.evidence is not None
                    and self.evidence.details
                ):
                    for actor in live:
                        active_actors.setdefault(int(actor.id), (scenario_id, actor))
            previous = self.activation.get(scenario_id)
            if active is True or previous is not True:
                self.activation[scenario_id] = active
            if active is None:
                self.unknown_activation.add(scenario_id)
            proven_unexposed = (
                final
                and active is False
                and self.activation.get(scenario_id) is False
                and scenario_id not in self.unknown_activation
            )
            self.recorder.exposure(
                clock,
                scenario_id,
                active=active,
                exposed=False if proven_unexposed else None,
                valid=None,
                outcome="unexposed" if proven_unexposed else "unresolved",
                evidence={
                    "scenario_runner_status": state,
                    "actor_ids_alive": actors,
                    "activation_seen": self.activation.get(scenario_id) is True,
                    "activation_source": "ScenarioRunner route_var blackboard",
                    "validity_missing_reason": "scenario-specific exposure and outcome need Pilot validation",
                },
            )
        return active_actors

    def sample_risks(self, snapshot, clock, active_actors):
        from phase6_live import RISK_POLICY, longitudinal_risk

        samples = {}
        if len(active_actors) > RISK_POLICY.actor_limit:
            self.evidence.issues["active_risk_actor_budget"] += 1
        for actor_id in sorted(active_actors)[: RISK_POLICY.actor_limit]:
            scenario_id, actor = active_actors[actor_id]
            if actor_id != self.ego.id:
                try:
                    args, context = longitudinal_risk(
                        snapshot, self.manager.scenario.map, self.ego, actor
                    )
                except Exception as error:
                    self.evidence.issues[f"risk_source:{type(error).__name__}"] += 1
                    continue
                samples[actor_id] = (
                    args,
                    {
                        "scenario_id": scenario_id,
                        "actor_type_id": actor.type_id,
                        **context,
                    },
                )
        self.capture("risks", clock, samples)

    def sample_events(self, clock):
        for criterion in self.manager.scenario.get_criteria():
            handle = self.criterion_handles.get(id(criterion))
            if handle is None:
                if len(self.criterion_handles) >= 1024:
                    raise ValueError("Criterion registry capacity exceeded")
                handle = (criterion, len(self.criterion_handles) + 1)
                self.criterion_handles[id(criterion)] = handle
            subject = getattr(criterion, "actor", None)
            for index, event in enumerate(tuple(criterion.events)):
                event_handle = self.event_handles.get(id(event))
                if event_handle is None:
                    if len(self.event_handles) >= self.recorder.history_limit:
                        raise ValueError("Official event registry capacity exceeded")
                    source_key = (
                        f"criterion:{handle[1]}/event:{len(self.event_handles) + 1}"
                    )
                    event_handle = (event, source_key, index)
                    self.event_handles[id(event)] = event_handle
                frame = event.get_frame()
                frame = int(frame) if frame is not None and frame > 0 else None
                raw = event.get_dict() or {}
                other_actor = raw.get("other_actor")
                actor = getattr(other_actor, "id", raw.get("actor_id"))
                event_type = event.get_type().name
                native_id = getattr(event, "id", None)
                message = event.get_message()
                event_id = self.recorder.official_event(
                    clock,
                    event_handle[1],
                    occurred_frame=frame,
                    event_type=event_type,
                    criterion=criterion.name,
                    actor_id=actor,
                    criterion_subject_id=getattr(subject, "id", None),
                    native_id=native_id,
                    payload={
                        "message": message,
                        "values": payload_value(raw),
                        "source_event_index_at_first_seen": event_handle[2],
                    },
                )
                if self.evidence is not None and self.evidence.details:
                    tracked = self.recorder.events[event_handle[1]]
                    if tracked["first"] == clock and tracked["revision"] == 1:
                        occurrence = self.recorder.frames.get(frame, {}).get("clock")
                        self.capture(
                            "official",
                            clock,
                            event_id,
                            actor,
                            event_type,
                            {
                                "original_event_key": event_handle[1],
                                "criterion": criterion.name,
                                "native_event_id": native_id,
                                "message": message,
                                "occurred_world_frame": frame,
                                "occurred_simulation_time_us": occurrence.simulation_time_us
                                if occurrence
                                else None,
                                "occurred_route_time_us": occurrence.route_time_us
                                if occurrence
                                else None,
                                "occurred_time_missing_reason": None
                                if occurrence
                                else "source event frame or its clock unavailable",
                            },
                        )

    def route_timeout_node(self, manager):
        """Identify the native root timeout used by StatisticsManager."""
        if manager is not self.manager or ROUTE_TIMEOUT_KEY in self.recorder.events:
            return None
        scene = getattr(manager, "scenario", None)
        tree = getattr(scene, "scenario_tree", None)
        node = getattr(scene, "timeout_node", None)
        if (
            type(node).__name__ == ROUTE_TIMEOUT_CRITERION
            and getattr(node, "_ego_vehicle", None) is self.ego
            and tree is getattr(manager, "scenario_tree", None)
            and any(child is node for child in getattr(tree, "children", ()))
        ):
            return node
        return None

    def unexpired_route_timeout(self, manager):
        node = self.route_timeout_node(manager)
        return node if getattr(node, "timeout", None) is False else None

    def terminal_route_timeout(self, manager):
        node = self.route_timeout_node(manager)
        if (
            node is not None
            and node.timeout is True
            and node.status.name == "SUCCESS"
            and manager.scenario_tree.status.name in ("SUCCESS", "FAILURE")
            and manager._running is False
        ):
            return node
        return None

    def sample_route_timeout(self, manager, clock, node, *, phase, transition=False):
        if (
            node is None
            or node.timeout is not True
            or self.route_timeout_node(manager) is not node
            or (frame := self.recorder.frames.get(clock.world_frame)) is None
            or self.game_time.get_frame() != clock.world_frame
            or to_us(manager._timestamp_last_run) != clock.simulation_time_us
            or frame["clock"].simulation_time_us != clock.simulation_time_us
            or frame["clock"].route_time_us != clock.route_time_us
        ):
            return
        event = self.recorder.official_event(
            clock,
            ROUTE_TIMEOUT_KEY,
            event_type=ROUTE_TIMEOUT_TYPE,
            criterion=ROUTE_TIMEOUT_CRITERION,
            occurred_frame=clock.world_frame if transition else None,
            actor_id=None,
            criterion_subject_id=self.ego.id,
            payload={
                "message": ROUTE_TIMEOUT_MESSAGE,
                "values": {
                    "source": ROUTE_TIMEOUT_SOURCE,
                    "phase": phase,
                    "native_timeout": True,
                    "transition_observed": transition,
                },
            },
        )
        if self.evidence is not None and self.evidence.details:
            self.capture(
                "official",
                clock,
                event,
                None,
                ROUTE_TIMEOUT_TYPE,
                {
                    "kind": ROUTE_TIMEOUT_SOURCE,
                    "original_event_key": ROUTE_TIMEOUT_KEY,
                    "criterion": ROUTE_TIMEOUT_CRITERION,
                    "native_event_id": None,
                    "message": ROUTE_TIMEOUT_MESSAGE,
                    "occurred_world_frame": clock.world_frame if transition else None,
                    "occurred_simulation_time_us": clock.simulation_time_us
                    if transition
                    else None,
                    "occurred_route_time_us": clock.route_time_us
                    if transition
                    else None,
                    "occurred_time_missing_reason": None
                    if transition
                    else ROUTE_TIMEOUT_CLOCK_MISSING,
                },
            )

    def stop(self, manager, completed, timeout_at_stop=None):
        if manager is self.manager:
            _, clock = self.snapshot()
            self.sample_events(clock)
            if completed:
                self.sample_route_timeout(
                    manager, clock, timeout_at_stop, phase="after_stop"
                )
            self.sample_exposure(clock, final=completed and not self.bundle.issues)
            self.complete = completed

    def finish(self):
        self.guard("finish", self.bundle.finish, self.complete)
        if self.evidence is not None:
            self.capture("finish", self.complete)
        self.tier("finish", self.complete)
        if self.level_c is not None:
            self.level_c.finish(self.complete)


def install_wrappers(
    hooks, *, manager_cls, agent_cls, policy_cls, sensor_callback_cls, vehicle_cls
):
    """Install hooks only in the evaluator process for this explicitly selected Attempt."""
    load, tick, stop = (
        manager_cls.load_scenario,
        manager_cls._tick_scenario,
        manager_cls.stop_scenario,
    )
    step, compute = agent_cls.run_step, agent_cls.compute_control
    forward, receive, apply = (
        policy_cls.forward,
        sensor_callback_cls.__call__,
        vehicle_cls.apply_control,
    )

    @wraps(load)
    def on_load(self, scenario, agent, *args, **kwargs):
        result = load(self, scenario, agent, *args, **kwargs)
        hooks.guard("load", hooks.on_load, self, agent)
        return result

    @wraps(tick)
    def on_tick(self, *args, **kwargs):
        unexpired = hooks.guard(
            "timeout_before_tick", hooks.unexpired_route_timeout, self
        )
        completed = False
        try:
            result = tick(self, *args, **kwargs)
            completed = True
            return result
        except Exception:
            hooks.bundle.fault("upstream_tick_failed")
            raise
        finally:
            hooks.guard(
                "tick",
                lambda: hooks.after_tick(
                    self,
                    completed=completed,
                    unexpired_timeout=unexpired,
                ),
            )

    @wraps(stop)
    def on_stop(self, *args, **kwargs):
        terminal = hooks.guard(
            "stop_status",
            lambda: self.scenario_tree.status.name in ("SUCCESS", "FAILURE"),
        )
        timeout_at_stop = hooks.guard(
            "timeout_before_stop", hooks.terminal_route_timeout, self
        )
        completed = False
        try:
            result = stop(self, *args, **kwargs)
            completed = bool(terminal)
            return result
        finally:
            hooks.guard("stop", hooks.stop, self, completed, timeout_at_stop)

    @wraps(step)
    def on_step(self, inputs, timestamp, *args, **kwargs):
        hooks.guard("observation", hooks.before_step, self, inputs, timestamp)
        result = step(self, inputs, timestamp, *args, **kwargs)
        hooks.guard("returned_control", hooks.on_return, self, result)
        return result

    @wraps(compute)
    def on_compute(self, prediction, features):
        result = compute(self, prediction, features)
        hooks.guard("generated_control", hooks.on_control, self, prediction, result)
        return result

    @wraps(forward)
    def on_forward(self, *args, **kwargs):
        if hooks.tiers is not None and hooks.tiers.cameras:
            hooks.tier("model", args[0] if args else kwargs.get("data"))
        result = forward(self, *args, **kwargs)
        hooks.guard("generated_prediction", hooks.on_prediction, result)
        return result

    @wraps(receive)
    def on_sensor(self, data):
        hooks.guard("sensor_clock", hooks.on_sensor, self, data)
        return receive(self, data)

    @wraps(apply)
    def on_apply(self, command, *args, **kwargs):
        result = apply(self, command, *args, **kwargs)
        hooks.guard("applied_control", hooks.on_apply, self, command)
        return result

    bindings = (
        (manager_cls, "load_scenario", load, on_load),
        (manager_cls, "_tick_scenario", tick, on_tick),
        (manager_cls, "stop_scenario", stop, on_stop),
        (agent_cls, "run_step", step, on_step),
        (agent_cls, "compute_control", compute, on_compute),
        (policy_cls, "forward", forward, on_forward),
        (sensor_callback_cls, "__call__", receive, on_sensor),
        (vehicle_cls, "apply_control", apply, on_apply),
    )
    installed = []
    try:
        for cls, method, original, observer in bindings:
            setattr(cls, method, observer)
            installed.append((cls, method, original))
    except Exception:
        for cls, method, original in reversed(installed):
            setattr(cls, method, original)
        raise


def install(module, context_path, route_xml):
    import carla
    from leaderboard.envs.sensor_interface import CallBack
    from leaderboard.scenarios.scenario_manager import ScenarioManager
    from lead.evaluation.inference.policy_runner import PolicyRunner
    from py_trees.blackboard import Blackboard
    from srunner.scenariomanager.carla_data_provider import CarlaDataProvider
    from srunner.scenariomanager.timer import GameTime

    attempt = json.loads(context_path.read_bytes())
    identity = Identity.for_attempt(
        attempt["run_id"], attempt["route"], attempt["attempt_id"]
    )
    if identity.evaluation_run_id != attempt["evaluation_run_id"]:
        raise ValueError("Attempt evaluation run identity mismatch")
    declared = (
        ElementTree.parse(route_xml).getroot().findall("route/scenarios/scenario")
    )
    planned = {
        f"scenario:{index}": {
            "scenario_id": f"scenario:{index}",
            "name": scenario.attrib["name"],
            "type": scenario.attrib["type"],
        }
        for index, scenario in enumerate(declared, 1)
    }
    bundle = JsonlBundle(
        Path(context_path.parent) / "phase6", identity, "carla_evaluation"
    )
    level_c = None
    if "EVO_PHASE6_LEVEL_C_OUTPUT" in os.environ:
        from phase6_level_c_runtime import selected

        level_c = selected(context_path, identity, planned)
    recorder = Recorder(
        identity,
        level_c.emit(bundle) if level_c is not None else bundle,
        planned=planned.values(),
    )
    evidence = None
    tiers = None
    details = os.environ.get("EVO_PHASE6_DETAILS") == "1"
    full_reference = os.environ.get("EVO_PHASE6_FULL_REFERENCE") == "1"
    overview = os.environ.get("EVO_PHASE6_ROUTE_VIDEO") == "1"
    camera_tier = os.environ.get("EVO_PHASE6_SIX_CAMERAS") == "1"
    if overview or camera_tier:
        try:
            from phase6_tiers import TierRecorder

            tiers = TierRecorder(
                context_path.parent / "phase6-tiers",
                identity,
                overview=overview,
                cameras=camera_tier,
            )
        except Exception as error:
            bundle.fault(f"video_tiers_install:{type(error).__name__}")
    if details or full_reference:
        try:
            from phase6_live import EvidenceAdapter

            evidence = EvidenceAdapter(
                context_path.parent / "phase6-evidence",
                identity,
                details=details,
                full_reference=full_reference,
            )
        except Exception as error:
            bundle.fault(f"evidence_install:{type(error).__name__}")
    hooks = Observers(
        recorder,
        bundle,
        planned,
        CarlaDataProvider.get_world,
        GameTime,
        Blackboard,
        evidence,
        tiers,
        record_snapshot_velocity=True,
        level_c=level_c,
    )
    try:
        install_wrappers(
            hooks,
            manager_cls=ScenarioManager,
            agent_cls=module.TransfuserAgent,
            policy_cls=PolicyRunner,
            sensor_callback_cls=CallBack,
            vehicle_cls=carla.Vehicle,
        )
    except Exception:
        bundle.fault("observer_install_failed")
        hooks.finish()
        raise
    atexit.register(hooks.finish)
