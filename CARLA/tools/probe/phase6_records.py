"""Streaming SIM records for the phase6/v0.1 candidate."""

from collections import OrderedDict
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from uuid import UUID, uuid5


SCHEMA = "phase6/v0.1"
ROUTE_TIMEOUT_TYPE = "ROUTE_TIMEOUT"
ROUTE_TIMEOUT_KEY = "route_timeout_node"
ROUTE_TIMEOUT_CRITERION = "RouteTimeoutBehavior"
ROUTE_TIMEOUT_MESSAGE = "Route timeout."
ROUTE_TIMEOUT_SOURCE = "bench2drive_route_timeout_node"
ROUTE_TIMEOUT_CLOCK_MISSING = "route timeout transition clock was not observed"
STREAMS = ("observations", "predictions", "controls", "exposures", "official_events")
SNAPSHOT_VELOCITY_SOURCE = "CARLA WorldSnapshot.find(ego_actor_id).get_velocity()"
FRAMES = {
    "carla_world": {
        "origin": "CARLA map origin",
        "axes": ["map_x", "map_y", "up"],
        "unit": "m",
        "handedness": "left",
        "source": "CARLA world snapshot",
    },
    "carla_ego_actor": {
        "origin": "ego actor origin",
        "axes": ["forward", "right", "up"],
        "unit": "m",
        "handedness": "left",
        "source": "CARLA actor snapshot transform",
    },
    "tfv6_plan_ego": {
        "origin": "TFv6 planning reference",
        "axes": ["forward", "right"],
        "unit": "m",
        "source": "pinned LEAD CARLA-ego planning labels",
        "world_transform": None,
        "world_transform_missing_reason": "estimated model reference pose not observed",
    },
}


@dataclass(frozen=True)
class Identity:
    evaluation_batch_id: str
    evaluation_run_id: str
    attempt_id: str
    route_id: int

    @classmethod
    def for_attempt(cls, batch_id, route_id, attempt_id):
        return cls(
            batch_id,
            uuid5(UUID(batch_id), f"route/{route_id}").hex,
            attempt_id,
            route_id,
        )


@dataclass(frozen=True)
class Clock:
    world_frame: int
    simulation_time_us: int
    route_time_us: int
    monotonic_time_ns: int

    def __post_init__(self):
        if any(type(value) is not int or value < 0 for value in asdict(self).values()):
            raise ValueError("Expected nonnegative integer frame and clock fields")


def to_us(seconds):
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("Invalid source timestamp")
    return round(seconds * 1_000_000)


def vector(value, size, label):
    if len(value) != size or any(
        type(v) not in (int, float) or not math.isfinite(v) for v in value
    ):
        raise ValueError(f"Invalid {label} coordinates")
    return list(value)


def ego_pose(origin, center, pitch_yaw_roll):
    return {
        "frame": "carla_world",
        "actor_frame": "carla_ego_actor",
        "actor_origin_xyz_m": vector(origin, 3, "ego origin"),
        "bbox_center_xyz_m": None
        if center is None
        else vector(center, 3, "ego center"),
        "bbox_center_missing_reason": "bounding box center unavailable"
        if center is None
        else None,
        "pitch_yaw_roll_deg": vector(pitch_yaw_roll, 3, "ego rotation"),
        "provenance": "CARLA actor snapshot and actor bounding box",
    }


def control_values(control):
    fields = (
        "steer",
        "throttle",
        "brake",
        "hand_brake",
        "reverse",
        "gear",
        "manual_gear_shift",
    )
    return {name: getattr(control, name) for name in fields}


class JsonlBundle:
    """Write a bounded sidecar without opening any official evaluator files."""

    def __init__(self, root, identity, source_kind, max_bytes=64 * 1024 * 1024):
        self.root = root
        root.mkdir()
        self.identity = identity
        self.source_kind = source_kind
        self.max_bytes = max_bytes
        self.bytes = 0
        self.closed = False
        self.disabled = False
        self.issues = {}
        self.note("incomplete", "capture not finalized")

    def note(self, state, reason):
        try:
            draft = self.root / ".status.partial"
            draft.write_text(
                json.dumps({"state": state, "reason": reason, "issues": self.issues})
                + "\n",
                encoding="utf-8",
            )
            draft.replace(self.root / "status.json")
        except OSError:
            # The earlier incomplete marker remains when writing is unavailable.
            pass

    def fault(self, reason):
        if reason in self.issues or len(self.issues) < 32:
            self.issues[reason] = self.issues.get(reason, 0) + 1

    def __call__(self, stream, row):
        if self.closed or stream not in STREAMS:
            raise ValueError("Unknown or closed phase6 stream")
        if self.disabled:
            return
        line = (
            json.dumps(row, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            + "\n"
        ).encode()
        if self.bytes + len(line) > self.max_bytes:
            self.fault("sidecar_byte_budget_exceeded")
            return
        path = self.root / f"{stream}.jsonl"
        try:
            with path.open("ab") as file:
                file.write(line)
            self.bytes += len(line)
        except OSError:
            self.disabled = True
            self.fault("sidecar_write_failed")

    def finish(self, complete):
        if self.closed:
            return
        self.closed = True
        files = {}
        for stream in STREAMS:
            path = self.root / f"{stream}.jsonl"
            if not path.is_file():
                continue
            digest, size = hashlib.sha256(), 0
            try:
                with path.open("rb") as file:
                    for chunk in iter(lambda: file.read(1024 * 1024), b""):
                        size += len(chunk)
                        digest.update(chunk)
                files[path.name] = {"bytes": size, "sha256": digest.hexdigest()}
            except OSError:
                self.fault("sidecar_hash_read_failed")
                files[path.name] = {
                    "bytes": None,
                    "sha256": None,
                    "missing_reason": "sidecar unreadable",
                }
        state = "complete" if complete and not self.issues else "partial"
        manifest = {
            "schema": SCHEMA,
            "data_role": "evaluation_only",
            "source_kind": self.source_kind,
            **asdict(self.identity),
            "coordinate_frames": FRAMES,
            "capture_state": state,
            "files": files,
        }
        draft = self.root / ".manifest.partial"
        draft.write_text(
            json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        draft.replace(self.root / "manifest.json")
        self.note(
            state,
            None
            if state == "complete"
            else "capture interrupted or incomplete evidence",
        )


class Recorder:
    def __init__(self, identity, emit, planned=(), history_limit=4096):
        self.identity = identity
        self.emit = emit
        self.history_limit = history_limit
        self.frames = OrderedDict()
        self.predictions = OrderedDict()
        self.controls = OrderedDict()
        self.sensor_frames = {}
        self.events = {}
        self.exposures = {item["scenario_id"]: dict(item) for item in planned}
        self.last_clock = None
        self.sequence = 0

    def row(self, stream, **entry):
        row = {"schema": SCHEMA, **asdict(self.identity), **entry}
        self.emit(stream, row)
        return row

    def remember(self, mapping, key, value):
        mapping[key] = value
        if len(mapping) > self.history_limit:
            mapping.popitem(last=False)

    def next_id(self, prefix):
        self.sequence += 1
        return f"{prefix}:{self.sequence}"

    def observe(self, clock, inputs, expected=(), pose=None, lane=None):
        if clock.world_frame in self.frames:
            saved = self.frames[clock.world_frame]
            previous = saved["clock"]
            if (previous.simulation_time_us, previous.route_time_us) != (
                clock.simulation_time_us,
                clock.route_time_us,
            ):
                raise ValueError("Different timestamps for the same world frame")
            return saved["observation_id"]
        if self.last_clock is not None and (
            clock.world_frame <= self.last_clock.world_frame
            or clock.simulation_time_us <= self.last_clock.simulation_time_us
            or clock.route_time_us < self.last_clock.route_time_us
            or clock.monotonic_time_ns < self.last_clock.monotonic_time_ns
        ):
            raise ValueError("Observation frame or clock moved backwards")
        if pose is not None and (
            pose.get("frame") != "carla_world"
            or pose.get("actor_frame") != "carla_ego_actor"
        ):
            raise ValueError("Invalid ego/world coordinate frame")
        observation_id = None if inputs is None else f"obs:{clock.world_frame}"
        sensors = {}
        supplied = {} if inputs is None else inputs
        for tag in sorted(set(expected) | supplied.keys()):
            frame, timestamp = supplied.get(tag, (None, None))
            last = self.sensor_frames.get(tag)
            rematch = frame is not None and frame == last
            age = None if timestamp is None else clock.simulation_time_us - timestamp
            if frame is None:
                issue = "sensor_not_consumed"
            elif frame > clock.world_frame or (
                age is not None
                and (age < -1 or (frame == clock.world_frame and age > 1))
            ):
                issue = "frame_timestamp_mismatch"
            elif rematch:
                issue = "reused_sensor_frame"
            elif frame != clock.world_frame:
                issue = "sensor_frame_differs_from_world_frame"
            else:
                issue = None
            sensors[tag] = {
                "sensor_frame": frame,
                "sensor_time_us": timestamp,
                "sensor_age_us": None
                if age is None or issue == "frame_timestamp_mismatch"
                else max(0, age),
                "sensor_age_missing_reason": "invalid frame/timestamp pairing"
                if issue == "frame_timestamp_mismatch"
                else "native callback timestamp unavailable"
                if age is None
                else None,
                "source": "CARLA callback timestamp"
                if timestamp is not None
                else "leaderboard input frame",
                "sensor_time_missing_reason": None
                if timestamp is not None
                else "native callback timestamp unavailable",
                "status": issue or "aligned_frame",
            }
            if frame is not None and (last is None or frame >= last):
                self.sensor_frames[tag] = frame
        status = "dropped" if inputs is None else "observed"
        if observation_id is not None and sensors:
            states = {value["status"] for value in sensors.values()}
            if states == {"reused_sensor_frame"}:
                status = "reused"
            elif states != {"aligned_frame"}:
                status = "partial"
        skipped = (
            0
            if self.last_clock is None
            else clock.world_frame - self.last_clock.world_frame - 1
        )
        self.row(
            "observations",
            observation_id=observation_id,
            observation_state=status,
            skipped_world_frames=skipped,
            observation_missing_reason="agent did not consume inputs"
            if inputs is None
            else None,
            sensors=sensors,
            ego_pose=pose,
            ego_pose_missing_reason=None if pose else "ego pose not observed",
            lane=lane,
            lane_missing_reason=None if lane else "driving lane not observed",
            **asdict(clock),
        )
        self.remember(
            self.frames,
            clock.world_frame,
            {"clock": clock, "observation_id": observation_id},
        )
        self.last_clock = clock
        return observation_id

    def predict(self, clock, planning):
        saved = self.frames.get(clock.world_frame)
        if saved is None or saved["observation_id"] is None:
            raise ValueError("Prediction has no consumed observation")
        if planning.get("frame") != "tfv6_plan_ego":
            raise ValueError("Wrong plan coordinate frame")
        for field in ("route_xy_m", "waypoints_xy_m"):
            if planning.get(field) is not None:
                for xy in planning[field]:
                    vector(xy, 2, field)
        prediction_id = self.next_id("pred")
        self.remember(self.predictions, prediction_id, clock)
        self.row(
            "predictions",
            prediction_id=prediction_id,
            observation_id=saved["observation_id"],
            generated_simulation_time_us=clock.simulation_time_us,
            generated_route_time_us=clock.route_time_us,
            generated_monotonic_time_ns=clock.monotonic_time_ns,
            planning=planning,
            world_frame=clock.world_frame,
        )
        return prediction_id

    def generate_control(self, clock, values, reference, missing_reason=None):
        control_id = self.next_id("ctl")
        prediction_id = (
            reference.get("prediction_id") if reference is not None else None
        )
        if prediction_id is not None and prediction_id not in self.predictions:
            raise ValueError("Control references an unknown prediction")
        record = {
            "control_id": control_id,
            "world_frame": clock.world_frame,
            "generated": values,
            "generated_simulation_time_us": clock.simulation_time_us,
            "generated_route_time_us": clock.route_time_us,
            "generated_monotonic_time_ns": clock.monotonic_time_ns,
            "reference": reference,
            "reference_missing_reason": None
            if reference is not None
            else missing_reason or "reference not observed",
        }
        self.remember(self.controls, control_id, record)
        self.row("controls", record_kind="generated", **record)
        return control_id

    def apply_control(self, clock, control_id, applied, reason=None):
        generated = self.controls.get(control_id)
        if control_id is not None and generated is None:
            raise ValueError("Applied control ID was not observed")
        reference = generated["reference"] if generated is not None else None
        pred_id = reference.get("prediction_id") if reference is not None else None
        when = self.predictions.get(pred_id)
        age = (
            None if when is None else clock.simulation_time_us - when.simulation_time_us
        )
        if age is not None and age < 0:
            raise ValueError("Control cannot use a future prediction")
        return self.row(
            "controls",
            record_kind="applied",
            control_id=control_id or self.next_id("ctl"),
            **asdict(clock),
            applied=applied,
            applied_simulation_time_us=clock.simulation_time_us,
            applied_route_time_us=clock.route_time_us,
            applied_monotonic_time_ns=clock.monotonic_time_ns,
            generated_simulation_time_us=None
            if generated is None
            else generated["generated_simulation_time_us"],
            generated_route_time_us=None
            if generated is None
            else generated["generated_route_time_us"],
            generated_monotonic_time_ns=None
            if generated is None
            else generated["generated_monotonic_time_ns"],
            generated_time_missing_reason="applied command was not captured at generation"
            if generated is None
            else None,
            reference=reference,
            reference_missing_reason=(
                reason or "applied command has no proven reference"
            )
            if generated is None
            else generated["reference_missing_reason"],
            prediction_id=pred_id,
            prediction_age_us=age,
            prediction_age_missing_reason=None
            if age is not None
            else "no known prediction reference",
            prediction_fresh=None
            if when is None
            else when.world_frame == clock.world_frame,
            applied_provenance="CARLA apply_control returned successfully",
        )

    def exposure(
        self, clock, scenario_id, *, active, exposed, valid, outcome, evidence
    ):
        planned = self.exposures[scenario_id]
        if (
            exposed is True
            and active is not True
            or valid is True
            and exposed is not True
        ):
            raise ValueError("Exposure or validity lacks activation evidence")
        if outcome in ("success", "failure") and (
            exposed is not True or valid is not True
        ):
            raise ValueError("Resolved outcome lacks valid exposure evidence")
        if outcome not in ("success", "failure", "unresolved", "unexposed"):
            raise ValueError("Unknown scenario outcome")
        status = {
            "actual_active": active,
            "exposed": exposed,
            "valid": valid,
            "outcome": outcome,
            "evidence": evidence,
            "missing_reasons": {
                field: reason
                for field, known, reason in (
                    ("actual_active", active, "native activation was not observed"),
                    ("exposed", exposed, "behavioral exposure was not established"),
                    ("valid", valid, "exposure validity was not established"),
                )
                if known is None
            },
        }
        if planned.get("latest") != status:
            planned["latest"] = status
            self.row(
                "exposures",
                scenario_id=scenario_id,
                scenario_name=planned["name"],
                scenario_type=planned["type"],
                planned=True,
                **status,
                **asdict(clock),
            )

    def official_event(
        self,
        clock,
        source_key,
        *,
        event_type,
        criterion,
        occurred_frame,
        actor_id,
        native_id=None,
        payload=None,
        criterion_subject_id=None,
    ):
        prior = self.events.get(source_key)
        if prior is None and len(self.events) >= self.history_limit:
            raise ValueError("Official event capacity exceeded")
        first = clock if prior is None else prior["first"]
        occurrence = self.frames.get(occurred_frame)
        occurred = None if occurrence is None else occurrence["clock"]
        contents = {
            "event_type": event_type,
            "criterion": criterion,
            "actor_id": actor_id,
            "criterion_subject_id": criterion_subject_id,
            "native_event_id": native_id,
            "occurred_world_frame": occurred_frame,
            "payload": payload,
        }
        if prior is not None and prior["contents"] == contents:
            return prior["id"]
        event_id = f"off:{source_key}"
        revision = 1 if prior is None else prior["revision"] + 1
        self.events[source_key] = {
            "id": event_id,
            "first": first,
            "contents": contents,
            "revision": revision,
        }
        self.row(
            "official_events",
            event_id=event_id,
            original_event_key=source_key,
            revision=revision,
            native_event_id_missing_reason=None
            if native_id is not None
            else "route timeout node has no TrafficEvent ID"
            if event_type == ROUTE_TIMEOUT_TYPE
            else "TrafficEvent has no native ID",
            actor_missing_reason=None
            if actor_id is not None
            else "no explicit actor in event payload",
            first_seen_world_frame=first.world_frame,
            first_seen_simulation_time_us=first.simulation_time_us,
            first_seen_route_time_us=first.route_time_us,
            **asdict(clock),
            **contents,
            occurred_simulation_time_us=None
            if occurred is None
            else occurred.simulation_time_us,
            occurred_route_time_us=None if occurred is None else occurred.route_time_us,
            occurred_time_missing_reason=None
            if occurred is not None
            else ROUTE_TIMEOUT_CLOCK_MISSING
            if event_type == ROUTE_TIMEOUT_TYPE
            else "source event frame or its clock unavailable",
        )
        return event_id
