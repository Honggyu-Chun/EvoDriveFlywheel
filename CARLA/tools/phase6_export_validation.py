"""Streaming semantic checks for sealed SIM evaluation artifacts."""

from bisect import bisect_right
from fractions import Fraction
import hashlib
from itertools import zip_longest
import json
import math
import os
import re
import stat
import sys

from probe.phase6_records import (
    ROUTE_TIMEOUT_CLOCK_MISSING,
    ROUTE_TIMEOUT_CRITERION,
    ROUTE_TIMEOUT_KEY,
    ROUTE_TIMEOUT_MESSAGE,
    ROUTE_TIMEOUT_SOURCE,
    ROUTE_TIMEOUT_TYPE,
    SNAPSHOT_VELOCITY_SOURCE,
)


LINE_LIMIT = 2 * 1024**2
RECORD_LIMIT = 100_000
SCHEMA = "phase6/v0.1"
STREAMS = ("observations", "predictions", "controls", "exposures", "official_events")
IDENTITY = ("evaluation_batch_id", "evaluation_run_id", "attempt_id", "route_id")
HEX = re.compile(r"[a-f0-9]{64}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def integer(value):
    return type(value) is int and value >= 0


def digest(value):
    require(isinstance(value, str) and HEX.fullmatch(value), "invalid SHA-256")
    return value


def json_object(data):
    def pairs(items):
        result = {}
        for name, value in items:
            require(name not in result, f"duplicate JSON key {name}")
            result[name] = value
        return result

    def finite(value):
        number = float(value)
        require(math.isfinite(number), f"invalid JSON number {value}")
        return number

    result = json.loads(
        data, object_pairs_hook=pairs, parse_float=finite, parse_constant=finite
    )
    require(isinstance(result, dict), "expected JSON object")
    return result


def rows(path):
    require(path.resolve() == path.absolute(), f"invalid JSONL path: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        require(
            stat.S_ISREG(os.fstat(handle.fileno()).st_mode),
            f"invalid JSONL type: {path}",
        )
        for count in range(RECORD_LIMIT + 1):
            line = handle.readline(LINE_LIMIT + 1)
            if not line:
                return
            require(count < RECORD_LIMIT, f"too many records: {path.name}")
            require(
                len(line) <= LINE_LIMIT and line.endswith(b"\n"),
                f"oversized or unfinished JSONL row: {path.name}",
            )
            yield json_object(line)


def clock(row, prefix=""):
    values = tuple(
        row.get(prefix + key) for key in ("simulation_time_us", "route_time_us")
    )
    require(all(integer(value) for value in values), f"invalid {prefix}clock")
    return values


def key(value):
    require(isinstance(value, str) and 0 < len(value) <= 256, "invalid record ID")
    return value


def vector(value, n):
    return (
        isinstance(value, list)
        and len(value) == n
        and all(type(x) in (int, float) for x in value)
    )


def message_sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def check_snapshot_velocity(value, frame, when):
    require(
        isinstance(value, dict)
        and integer(value.get("ego_actor_id"))
        and integer(value.get("world_frame"))
        and value["world_frame"] == frame
        and clock(value) == when
        and value.get("coordinate_frame") == "carla_world"
        and value.get("unit") == "m/s"
        and value.get("source") == SNAPSHOT_VELOCITY_SOURCE,
        "Ego snapshot velocity clock, coordinates or source mismatch",
    )
    sample, reason = value.get("xyz_mps"), value.get("missing_reason")
    require(
        "xyz_mps" in value
        and (
            (sample is None and isinstance(reason, str) and bool(reason.strip()))
            or (
                vector(sample, 3)
                and all(abs(component) <= sys.float_info.max for component in sample)
                and math.isfinite(math.hypot(*sample))
                and reason is None
            )
        ),
        "invalid Ego snapshot velocity or missing reason",
    )


class References:
    def __init__(self, bundle, files, identity):
        self.bundle, self.files, self.identity = bundle, files, identity
        self.frames, self.observations, self.predictions = {}, {}, {}
        self.generated, self.applied, self.events, self.exposures = {}, {}, {}, {}
        self.first_events = {}
        self.counts = dict.fromkeys(STREAMS, 0)
        self.terminal_event_without_observation = None
        self.route_timeout = False

    def stream(self, name):
        path = f"phase6/{name}.jsonl"
        if path in self.files:
            for row in rows(self.bundle / path):
                require(
                    row.get("schema") == SCHEMA
                    and all(row.get(k) == self.identity[k] for k in IDENTITY),
                    f"{name} crosses evaluation identity",
                )
                self.counts[name] += 1
                yield row

    def frame(self, row, prefix="", field="world_frame"):
        frame = row.get(field)
        require(
            integer(frame) and frame in self.frames, f"unrecorded world frame: {frame}"
        )
        require(
            clock(row, prefix) == self.frames[frame]["clock"],
            f"{prefix}clock disagrees with world frame",
        )
        return frame

    def terminal_min_speed(self, row, last, ego_actor_id, official_messages):
        """Recognize pinned MinSpeedTest.terminate bookkeeping after the last agent tick."""
        if (
            last is None
            or self.terminal_event_without_observation is not None
            or row.get("criterion") != "MinSpeedTest"
            or row.get("event_type") != "MIN_SPEED_INFRACTION"
            or row.get("revision") != 1
            or row.get("occurred_world_frame") != last
            or row.get("world_frame") != last + 1
            or row.get("first_seen_world_frame") != row["world_frame"]
            or row.get("actor_id") is not None
            or ego_actor_id is None
            or row.get("criterion_subject_id") != ego_actor_id
        ):
            return False
        sim, route = clock(row)
        last_sim, last_route = self.frames[last]["clock"]
        payload = row.get("payload")
        message = payload.get("message") if isinstance(payload, dict) else None
        return (
            isinstance(message, str)
            and message in official_messages
            and abs(sim - last_sim - 50_000) <= 1
            and route == last_route
            and clock(row, "first_seen_") == (sim, route)
        )

    def check_lightweight(self, final_min_speed_messages=()):
        prior_frame, prior_sim, prior_route = -1, -1, -1
        ego_actor_id = None
        for row in self.stream("observations"):
            frame = row.get("world_frame")
            when = clock(row)
            require(
                integer(frame)
                and frame > prior_frame
                and when[0] > prior_sim
                and when[1] >= prior_route,
                "observed frame or timestamp out of order",
            )
            prior_frame, (prior_sim, prior_route) = frame, when
            obs = row.get("observation_id")
            state = row.get("observation_state")
            require(
                state in ("observed", "reused", "partial", "dropped"),
                "invalid observation state",
            )
            if obs is None:
                require(
                    state == "dropped" and row.get("observation_missing_reason"),
                    "missing observation disposition",
                )
            else:
                require(
                    key(obs) not in self.observations and state != "dropped",
                    "duplicate or invalid observation ID",
                )
                self.observations[obs] = frame
            self.frames[frame] = {
                "clock": when,
                "obs": obs,
                "camera": None,
                "cameras": {},
            }
            require(
                integer(row.get("monotonic_time_ns")),
                "invalid observation monotonic time",
            )
            pose = row.get("ego_pose")
            require(
                (pose is None and row.get("ego_pose_missing_reason"))
                or (
                    isinstance(pose, dict)
                    and pose.get("frame") == "carla_world"
                    and pose.get("actor_frame") == "carla_ego_actor"
                    and pose.get("provenance")
                    and vector(pose.get("actor_origin_xyz_m"), 3)
                    and vector(pose.get("pitch_yaw_roll_deg"), 3)
                    and (
                        vector(pose.get("bbox_center_xyz_m"), 3)
                        or (
                            pose.get("bbox_center_xyz_m") is None
                            and pose.get("bbox_center_missing_reason")
                        )
                    )
                ),
                "invalid ego coordinates or provenance",
            )
            if pose is not None and "snapshot_velocity" in pose:
                sample = pose["snapshot_velocity"]
                check_snapshot_velocity(sample, frame, when)
                require(
                    ego_actor_id is None or sample["ego_actor_id"] == ego_actor_id,
                    "Ego snapshot velocity Actor changed within an Attempt",
                )
                ego_actor_id = sample["ego_actor_id"]
            require(isinstance(row.get("sensors"), dict), "sensor evidence required")
            for tag, sensor in row["sensors"].items():
                require(
                    isinstance(sensor, dict) and sensor.get("source"),
                    "missing sensor provenance",
                )
                source_frame, stamp, age = (
                    sensor.get(k)
                    for k in ("sensor_frame", "sensor_time_us", "sensor_age_us")
                )
                state = sensor.get("status")
                if stamp is None:
                    require(
                        (source_frame is None or integer(source_frame))
                        and age is None
                        and sensor.get("sensor_time_missing_reason")
                        and sensor.get("sensor_age_missing_reason"),
                        "missing native sensor clock disposition",
                    )
                elif state in (
                    "aligned_frame",
                    "reused_sensor_frame",
                    "sensor_frame_differs_from_world_frame",
                ):
                    require(
                        integer(stamp)
                        and integer(source_frame)
                        and source_frame <= frame
                        and (state == "aligned_frame") == (source_frame == frame)
                        and integer(age)
                        and age == max(0, when[0] - stamp),
                        "sensor frame/age mismatch",
                    )
                    if state in ("aligned_frame", "reused_sensor_frame"):
                        require(
                            source_frame in self.frames,
                            "sensor lacks observed reference frame",
                        )
                    if source_frame in self.frames:
                        require(
                            abs(self.frames[source_frame]["clock"][0] - stamp) <= 1,
                            "sensor clock disagrees with source frame",
                        )
                else:
                    require(
                        state == "frame_timestamp_mismatch"
                        and age is None
                        and sensor.get("sensor_age_missing_reason"),
                        "invalid sensor clock lacks reason",
                    )
                if tag == "rgb_2":
                    self.frames[frame]["camera"] = (source_frame, stamp)
                if re.fullmatch(r"rgb_[1-6]", tag):
                    self.frames[frame]["cameras"][tag] = (source_frame, stamp)

        for row in self.stream("predictions"):
            frame = self.frame(row, "generated_")
            identifier, obs = (
                key(row.get("prediction_id")),
                key(row.get("observation_id")),
            )
            require(
                identifier not in self.predictions
                and self.observations.get(obs) == frame,
                "prediction identity or observation reference mismatch",
            )
            require(
                integer(row.get("generated_monotonic_time_ns")),
                "invalid generated prediction time",
            )
            require(
                isinstance(row.get("planning"), dict)
                and row["planning"].get("frame") == "tfv6_plan_ego",
                "invalid prediction coordinate frame",
            )
            self.predictions[identifier] = frame

        for row in self.stream("controls"):
            control_id, kind = key(row.get("control_id")), row.get("record_kind")
            ref = row.get("reference")
            require(
                (ref is None and row.get("reference_missing_reason"))
                or isinstance(ref, dict),
                "control reference lacks provenance",
            )
            pred = ref.get("prediction_id") if ref else None
            if kind == "generated":
                frame = self.frame(row, "generated_")
                require(
                    control_id not in self.generated
                    and integer(row.get("generated_monotonic_time_ns")),
                    "duplicate generated control or invalid time",
                )
                if pred is not None:
                    require(
                        key(pred) in self.predictions
                        and self.predictions[pred] <= frame,
                        "invalid generated control prediction",
                    )
                self.generated[control_id] = (
                    frame,
                    ref,
                    row["generated_monotonic_time_ns"],
                )
            else:
                require(kind == "applied", "invalid control kind")
                frame = self.frame(row, "applied_")
                self.frame(row)
                require(
                    integer(row.get("applied_monotonic_time_ns"))
                    and row.get("applied_provenance"),
                    "missing actual control application proof",
                )
                generated = self.generated.get(control_id)
                if generated is None:
                    require(
                        row.get("generated_time_missing_reason")
                        and ref is None
                        and all(
                            row.get(f"generated_{k}") is None
                            for k in (
                                "simulation_time_us",
                                "route_time_us",
                                "monotonic_time_ns",
                            )
                        ),
                        "unproven generated control reference",
                    )
                else:
                    source_frame, source_ref, source_time = generated
                    require(
                        source_frame <= frame
                        and ref == source_ref
                        and clock(row, "generated_")
                        == self.frames[source_frame]["clock"]
                        and row.get("generated_monotonic_time_ns") == source_time,
                        "applied control differs from its generated reference",
                    )
                require(
                    row.get("prediction_id") == pred,
                    "applied prediction reference mismatch",
                )
                if pred is not None:
                    pred_frame = self.predictions[pred]
                    require(
                        pred_frame <= frame
                        and row.get("prediction_age_us")
                        == self.frames[frame]["clock"][0]
                        - self.frames[pred_frame]["clock"][0]
                        and row.get("prediction_fresh") is (pred_frame == frame),
                        "applied prediction clock mismatch",
                    )
                else:
                    require(
                        row.get("prediction_age_us") is None
                        and row.get("prediction_fresh") is None
                        and row.get("prediction_age_missing_reason"),
                        "unknown applied prediction lacks reason",
                    )
                # The runtime may observe multiple calls. Ambiguous frames cannot claim one video reference.
                self.applied.setdefault(frame, []).append(row)

        for row in self.stream("exposures"):
            frame = self.frame(row)
            identifier = key(row.get("scenario_id"))
            trace = self.exposures.setdefault(identifier, [])
            prior = trace[-1][0] if trace else -1
            require(
                frame > prior
                and type(row.get("planned")) is bool
                and all(
                    k in row and (row[k] is None or type(row[k]) is bool)
                    for k in ("actual_active", "exposed", "valid")
                )
                and isinstance(row.get("missing_reasons"), dict)
                and row.get("outcome")
                in ("success", "failure", "unresolved", "unexposed"),
                "invalid exposure",
            )
            if row["outcome"] in ("success", "failure"):
                require(
                    all(row[k] is True for k in ("actual_active", "exposed", "valid")),
                    "resolved event lacks active valid exposure",
                )
            evidence = row.get("evidence")
            actors = (
                evidence.get("actor_ids_alive", [])
                if isinstance(evidence, dict)
                else []
            )
            require(
                isinstance(actors, list) and all(integer(a) for a in actors),
                "invalid exposure actor inventory",
            )
            trace.append((frame, row["actual_active"], frozenset(actors)))

        for row in self.stream("official_events"):
            terminal = row.get(
                "world_frame"
            ) not in self.frames and self.terminal_min_speed(
                row,
                prior_frame if prior_frame >= 0 else None,
                ego_actor_id,
                final_min_speed_messages,
            )
            if terminal:
                frame = first = row["world_frame"]
            else:
                frame = self.frame(row)
                first = self.frame(row, "first_seen_", "first_seen_world_frame")
            identifier, original = (
                key(row.get("event_id")),
                key(row.get("original_event_key")),
            )
            prior = self.events.get(identifier)
            require(
                integer(row.get("revision"))
                and row["revision"] == (prior["revision"] + 1 if prior else 1)
                and first <= frame
                and (
                    prior is None
                    or original == prior["original_event_key"]
                    and first == prior["first_seen_world_frame"]
                )
                and row.get("event_type")
                and row.get("criterion"),
                "invalid official event identity or revision",
            )
            occurred = row.get("occurred_world_frame")
            if row.get("event_type") == ROUTE_TIMEOUT_TYPE:
                payload = row.get("payload")
                values = payload.get("values") if isinstance(payload, dict) else None
                transition = (
                    values.get("transition_observed")
                    if isinstance(values, dict)
                    else None
                )
                require(
                    original == ROUTE_TIMEOUT_KEY
                    and identifier == f"off:{ROUTE_TIMEOUT_KEY}"
                    and not self.route_timeout
                    and row.get("criterion") == ROUTE_TIMEOUT_CRITERION
                    and row.get("actor_id") is None
                    and row.get("native_event_id") is None
                    and integer(row.get("criterion_subject_id"))
                    and (
                        ego_actor_id is None
                        or row["criterion_subject_id"] == ego_actor_id
                    )
                    and frame == first == prior_frame
                    and isinstance(payload, dict)
                    and payload.get("message") == ROUTE_TIMEOUT_MESSAGE
                    and isinstance(values, dict)
                    and values.get("source") == ROUTE_TIMEOUT_SOURCE
                    and values.get("native_timeout") is True
                    and type(transition) is bool
                    and values.get("phase") in ("after_tick", "after_stop")
                    and (
                        values["phase"] == "after_tick"
                        and occurred == frame
                        and row.get("occurred_simulation_time_us") is not None
                        and row.get("occurred_time_missing_reason") is None
                        if transition
                        else (
                            occurred is None
                            and row.get("occurred_simulation_time_us") is None
                            and row.get("occurred_route_time_us") is None
                            and row.get("occurred_time_missing_reason")
                            == ROUTE_TIMEOUT_CLOCK_MISSING
                        )
                    ),
                    "invalid pinned route timeout node observation",
                )
                self.route_timeout = True
            else:
                require(
                    original != ROUTE_TIMEOUT_KEY
                    and identifier != f"off:{ROUTE_TIMEOUT_KEY}",
                    "route timeout key used by another official event",
                )
            if row.get("occurred_simulation_time_us") is None:
                require(
                    row.get("occurred_route_time_us") is None
                    and row.get("occurred_time_missing_reason")
                    and (occurred is None or integer(occurred) and occurred <= first),
                    "unknown event occurrence lacks disposition",
                )
            else:
                require(
                    self.frame(row, "occurred_", "occurred_world_frame") <= first,
                    "official event occurs after first seen",
                )
            if terminal:
                require(
                    row.get("occurred_simulation_time_us") is not None,
                    "terminal MinSpeedTest occurrence must name the last recorded World Frame",
                )
                self.terminal_event_without_observation = {
                    "event_id": identifier,
                    "criterion": row["criterion"],
                    "occurred_world_frame": occurred,
                    "first_seen_world_frame": first,
                    "reason": "terminal_min_speed_bookkeeping_after_last_agent_observation",
                }
            summary = {
                k: row.get(k)
                for k in (
                    "revision",
                    "original_event_key",
                    "criterion",
                    "actor_id",
                    "event_type",
                    "native_event_id",
                    "first_seen_world_frame",
                    "occurred_world_frame",
                    "occurred_simulation_time_us",
                    "occurred_route_time_us",
                )
            }
            payload = row.get("payload")
            summary["message_sha256"] = message_sha(
                payload.get("message") if isinstance(payload, dict) else None
            )
            if row.get("event_type") == ROUTE_TIMEOUT_TYPE:
                summary["occurred_time_missing_reason"] = row.get(
                    "occurred_time_missing_reason"
                )
            if prior is None:
                self.first_events[identifier] = summary
            self.events[identifier] = summary

    def active_actor(self, scenario, frame, actor):
        trace = self.exposures.get(scenario, [])
        index = bisect_right(trace, frame, key=lambda sample: sample[0])
        return bool(
            index and trace[index - 1][1] is True and actor in trace[index - 1][2]
        )

    def capture(self, row):
        frame = self.frame(row)
        capture = row.get("capture")
        require(
            isinstance(capture, dict)
            and capture.get("sensor_tag") == "rgb_2"
            and capture.get("sensor_source")
            and capture.get("observation_id") == self.frames[frame]["obs"]
            and self.frames[frame]["obs"] is not None
            and (capture.get("sensor_frame"), capture.get("sensor_time_us"))
            == self.frames[frame]["camera"]
            and capture["sensor_frame"] == frame
            and integer(capture["sensor_time_us"])
            and abs(capture["sensor_time_us"] - clock(row)[0]) <= 1,
            "evidence camera frame/observation mismatch",
        )
        self.applied_capture(frame, capture)
        return frame

    def applied_capture(self, frame, capture):
        actual = capture.get("applied_control")
        if actual is None:
            require(
                capture.get("applied_control_missing_reason"),
                "evidence missing applied reference reason",
            )
        else:
            applies = self.applied.get(frame, [])
            require(
                isinstance(actual, dict)
                and len(applies) == 1
                and all(
                    k in actual and actual[k] == applies[0].get(k)
                    for k in (
                        "control_id",
                        "prediction_id",
                        "reference",
                        "applied",
                        "applied_simulation_time_us",
                        "applied_route_time_us",
                        "applied_monotonic_time_ns",
                        "prediction_age_us",
                        "prediction_fresh",
                    )
                ),
                "evidence does not match actual applied control",
            )


def video_packets(path, mapping, spec):
    """Check the container itself, one packet and one PTS row at a time."""
    import av

    require(
        spec.get("codec") == "mjpeg"
        and spec.get("container") == "matroska"
        and integer(spec.get("simulation_origin_us"))
        and integer(spec.get("frames"))
        and spec["frames"] > 0,
        "invalid video declaration",
    )
    count = 0
    previous = -1
    with av.open(str(path), "r") as source:
        require(
            len(source.streams) == 1
            and len(source.streams.video) == 1
            and source.streams.video[0].codec_context.name == "mjpeg"
            and "matroska" in source.format.name.split(","),
            "unexpected video container or codec",
        )
        packets = (p for p in source.demux(source.streams.video[0]) if p.size)
        if "width" in spec or "height" in spec:
            stream = source.streams.video[0]
            require(
                (stream.width, stream.height)
                == (spec.get("width"), spec.get("height")),
                "video dimensions differ",
            )
        for entry, packet in zip_longest(mapping, packets):
            require(
                entry is not None and packet is not None,
                "video and PTS frame count mismatch",
            )
            base = packet.time_base
            pts = entry.get("pts")
            require(
                base is not None
                and str(base) == spec.get("time_base") == entry.get("pts_time_base")
                and integer(pts)
                and pts > previous
                and pts == packet.pts == packet.dts
                and round(
                    Fraction(
                        entry["simulation_time_us"] - spec["simulation_origin_us"],
                        1_000_000,
                    )
                    / base
                )
                == pts
                and hashlib.sha256(bytes(packet)).hexdigest() == entry["sha256"],
                "encoded packet PTS, clock, or JPEG SHA mismatch",
            )
            if count == 0:
                require(
                    entry["simulation_time_us"] == spec["simulation_origin_us"],
                    "video origin differs from first frame",
                )
            previous, count = pts, count + 1
    require(count == spec["frames"], "video declaration and packet count mismatch")
