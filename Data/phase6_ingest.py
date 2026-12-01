"""Verify and seal the Phase 6 v0.1 synthetic SIM exchange in evaluation storage."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

from phase6_evidence import FIXTURE_KIND, MEDIA_FILES, evidence_for, verify_encoded_timing


CHECKOUT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = CHECKOUT.parent if CHECKOUT.name in {".phase6-data-w3", ".phase6-data-live-ingest", ".phase6-data-native-capture", ".phase6-data-video-tiers", ".phase6-data-native-diagnosis-review", ".phase6-data-reference-handoff"} else CHECKOUT
TRANSFER_ROOT = PROJECT_ROOT / ".phase6-data-w3-transfer"
WAVE4_ROOT = TRANSFER_ROOT / "wave4"
INCOMING = TRANSFER_ROOT / "incoming"
EVALUATION = TRANSFER_ROOT / "evaluation"
SIM_FIXTURE_SHA = "69d16396ed04017428e33bcc7a5d3d89822564444a97f453afbc29ca8f57f8dc"
STREAMS = ("observations", "predictions", "controls", "exposures", "official_events")
FILES = {f"{name}.jsonl" for name in STREAMS}
SHA = re.compile(r"[0-9a-f]{64}\Z")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
RECORD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:/._-]{0,255}\Z")
SIZE_LIMIT = 4 * 1024 * 1024
FRAMES = {
    "carla_world": (["map_x", "map_y", "up"], "left"),
    "carla_ego_actor": (["forward", "right", "up"], "left"),
    "tfv6_plan_ego": (["forward", "right"], None),
}


class Conflict(ValueError):
    """An evaluation attempt already exists with different sealed bytes."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value):
    return type(value) is int and value >= 0


def identifier(value):
    require(isinstance(value, str) and IDENTIFIER.fullmatch(value), "invalid record identifier")
    return value


def digest_text(value):
    require(isinstance(value, str) and SHA.fullmatch(value), "invalid SHA-256")
    return value


def row_id(value):
    require(isinstance(value, str) and RECORD_ID.fullmatch(value), "invalid stream identifier")
    return value


def json_object(data):
    def object_hook(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"duplicate JSON key {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"invalid JSON number {value}")

    def finite_number(value):
        number = float(value)
        require(math.isfinite(number), "non-finite JSON number")
        return number

    result = json.loads(data.decode("utf-8"), object_pairs_hook=object_hook,
                        parse_constant=reject_constant, parse_float=finite_number)
    require(isinstance(result, dict), "expected a JSON object")
    return result


@contextmanager
def directory(path):
    path = Path(path).absolute()
    require(path.is_relative_to(PROJECT_ROOT), "directory outside the approved DATA project")
    require(path.resolve(strict=True) == path, "symbolic link or ambiguous directory")
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield fd
    finally:
        os.close(fd)


def read_file(fd, name, size=None):
    require(name == Path(name).name and name not in ("", ".", ".."), "invalid file path")
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode), f"{name} is not a regular file")
        require(info.st_size <= SIZE_LIMIT and (size is None or info.st_size == size), f"{name} size mismatch")
        data = stream.read(info.st_size + 1)
        require(len(data) == info.st_size, f"{name} changed during read")
        return data


def manifest_files(manifest):
    require(manifest.get("schema") == "phase6/v0.1", "unsupported evaluation schema")
    require(manifest.get("data_role") == "evaluation_only", "Expert or other dataset namespace rejected")
    require(manifest.get("source_kind") == "synthetic_producer_fixture", "Pilot source requires its own contract")
    for key in ("evaluation_batch_id", "evaluation_run_id", "attempt_id"):
        identifier(manifest.get(key))
    require(integer(manifest.get("route_id")) and manifest["route_id"] > 0, "invalid route ID")
    require(manifest.get("capture_state") in ("complete", "partial"), "invalid capture state")
    validate_coordinate_frames(manifest)
    kind = manifest.get("evidence_kind")
    require(kind in (None, FIXTURE_KIND), "unknown evidence kind")
    wanted = FILES | MEDIA_FILES if kind == FIXTURE_KIND else FILES
    files = manifest.get("files")
    require(isinstance(files, dict) and files.keys() == wanted, "manifest file inventory does not match v0.1")
    for name, spec in files.items():
        require(isinstance(spec, dict) and integer(spec.get("bytes")), f"invalid size for {name}")
        digest_text(spec.get("sha256"))
    return files


def validate_coordinate_frames(manifest):
    coordinates = manifest.get("coordinate_frames")
    require(isinstance(coordinates, dict), "coordinate declarations required")
    for name, (axes, handedness) in FRAMES.items():
        entry = coordinates.get(name)
        require(isinstance(entry, dict) and entry.get("axes") == axes and entry.get("unit") == "m"
                and entry.get("handedness") == handedness and entry.get("source") and entry.get("origin"),
                f"invalid coordinate declaration {name}")
    plan = coordinates["tfv6_plan_ego"]
    require("world_transform" in plan and plan["world_transform"] is None
            and bool(plan.get("world_transform_missing_reason")), "TFv6 World transform has no verified evidence")


def clock(row, prefix="", *, monotonic=True):
    keys = ["simulation_time_us", "route_time_us"]
    if monotonic:
        keys.append("monotonic_time_ns")
    values = tuple(row.get(prefix + key) for key in keys)
    require(all(integer(value) for value in values), f"invalid {prefix}clock fields")
    return values


def observation_index(rows, *, frames=None, observations=None):
    frames = {} if frames is None else frames
    observations = {} if observations is None else observations
    previous = (-1, -1, -1)
    for row in rows:
        frame = row.get("world_frame")
        time = clock(row)
        require(integer(frame) and frame > previous[0] and time[0] > previous[1] and time[1] >= previous[2],
                "observed world frames or clocks out of order")
        previous = (frame, time[0], time[1])
        frames[frame] = row
        state = row.get("observation_state")
        require(state in ("observed", "reused", "partial", "dropped"), "invalid observation state")
        require(isinstance(row.get("sensors"), dict), "sensor evidence required")
        obs_id = row.get("observation_id")
        if state == "dropped":
            require(obs_id is None and row.get("observation_missing_reason"), "dropped observation lacks reason")
        else:
            obs_id = row_id(obs_id)
            require(obs_id not in observations, "duplicate observation ID")
            observations[obs_id] = row
        require(row.get("ego_pose") is not None or row.get("ego_pose_missing_reason"), "missing Ego pose reason")
        require(row.get("lane") is not None or row.get("lane_missing_reason"), "missing lane evidence reason")
        pose = row.get("ego_pose")
        if pose is not None:
            require(isinstance(pose, dict) and pose.get("frame") == "carla_world"
                    and pose.get("actor_frame") == "carla_ego_actor" and pose.get("provenance")
                    and vector(pose.get("actor_origin_xyz_m"), 3) and vector(pose.get("pitch_yaw_roll_deg"), 3)
                    and (vector(pose.get("bbox_center_xyz_m"), 3) or (
                        pose.get("bbox_center_xyz_m") is None and pose.get("bbox_center_missing_reason")
                    )), "invalid CARLA Ego pose provenance or coordinates")
        for sensor in row["sensors"].values():
            validate_sensor(sensor, frames, frame, state)
    return frames, observations


def vector(value, length):
    return (isinstance(value, list) and len(value) == length
            and all(type(component) in (int, float) for component in value))


def validate_sensor(sensor, frames, world_frame, observation_state):
    require(isinstance(sensor, dict) and sensor.get("source") and sensor.get("status"), "sensor provenance missing")
    timestamp, sensor_frame, age = (sensor.get(name) for name in ("sensor_time_us", "sensor_frame", "sensor_age_us"))
    status = sensor["status"]
    if timestamp is None:
        require((sensor_frame is None or integer(sensor_frame)) and sensor.get("sensor_time_missing_reason")
                and age is None and sensor.get("sensor_age_missing_reason"), "sensor clock missing reason")
        return
    require(integer(sensor_frame) and integer(timestamp), "invalid sensor frame or timestamp")
    source = frames.get(sensor_frame)
    if status in ("aligned_frame", "reused_sensor_frame"):
        require(sensor_frame <= world_frame and (sensor_frame == world_frame) == (status == "aligned_frame")
                and source is not None and source["simulation_time_us"] == timestamp
                and age == frames[world_frame]["simulation_time_us"] - timestamp, "sensor frame, clock or age mismatch")
    else:
        require(observation_state == "partial" and age is None and sensor.get("sensor_age_missing_reason"),
                "invalid sensor evidence requires a partial observation and age disposition")


def recorded_frame(frames, frame):
    require(integer(frame) and frame in frames, "unrecorded world frame")
    return frames[frame]


def check_frame_clock(row, frames, prefix="", frame_key="world_frame", *, monotonic=True):
    base = recorded_frame(frames, row.get(frame_key))
    values = clock(row, prefix, monotonic=monotonic)
    require(clock(base, monotonic=False) == values[:2], f"{prefix}clock disagrees with world frame")
    return values


def prediction_index(rows, frames, observations, *, predictions=None):
    predictions = {} if predictions is None else predictions
    for row in rows:
        prediction_id = row_id(row.get("prediction_id"))
        obs_id = row_id(row.get("observation_id"))
        check_frame_clock(row, frames, "generated_")
        require(prediction_id not in predictions and obs_id in observations
                and observations[obs_id]["world_frame"] <= row["world_frame"],
                "prediction ID conflicts or observation unavailable")
        plan = row.get("planning")
        require(isinstance(plan, dict) and plan.get("frame") == "tfv6_plan_ego", "invalid prediction plan frame")
        for key in ("route_xy_m", "waypoints_xy_m"):
            points = plan.get(key)
            require((isinstance(points, list) and all(vector(point, 2) for point in points))
                    or (points is None and isinstance(plan.get("missing_reasons"), dict)
                        and plan["missing_reasons"].get(key)), f"invalid prediction {key}")
        predictions[prediction_id] = row
    return predictions


def validate_controls(rows, frames, predictions, *, generated=None, applications=None):
    generated = {} if generated is None else generated
    applications = set() if applications is None else applications
    for row in rows:
        control_id = row_id(row.get("control_id"))
        frame = row.get("world_frame")
        kind = row.get("record_kind")
        require(kind in ("generated", "applied"), "invalid control record kind")
        prefix = f"{kind}_"
        timestamp = check_frame_clock(row, frames, prefix)
        reference = row.get("reference")
        pred_id = None
        if reference is None:
            require(row.get("reference_missing_reason"), "missing control reference reason")
        else:
            require(isinstance(reference, dict) and reference.get("provenance"), "control reference provenance required")
            pred_id = reference.get("prediction_id")
            if pred_id is None:
                require(reference.get("prediction_missing_reason"), "missing prediction reference reason")
            else:
                pred_id = row_id(pred_id)
                require(pred_id in predictions and predictions[pred_id]["world_frame"] <= frame,
                        "unavailable prediction reference")
        if kind == "generated":
            require(control_id not in generated and isinstance(row.get("generated"), dict), "invalid generated control")
            generated[control_id] = row
        else:
            origin = generated.get(control_id)
            require((control_id, frame) not in applications and origin is not None
                    and origin["world_frame"] <= frame and origin["reference"] == reference,
                    "applied control has mismatched generation or reference")
            require(isinstance(row.get("applied"), dict) and row.get("applied_provenance")
                    and clock(row, "generated_") == clock(origin, "generated_")
                    and timestamp[2] >= origin["generated_monotonic_time_ns"], "invalid applied control clock or provenance")
            require("prediction_id" in row and row["prediction_id"] == pred_id, "applied control prediction ID mismatch")
            if pred_id is None:
                require(row.get("prediction_age_us") is None and row.get("prediction_fresh") is None
                        and row.get("prediction_age_missing_reason"), "missing applied prediction age reason")
            else:
                age = timestamp[0] - predictions[pred_id]["generated_simulation_time_us"]
                require(row.get("prediction_age_us") == age and row.get("prediction_fresh") is (age == 0),
                        "invalid applied prediction age or freshness")
            applications.add((control_id, frame))


def validate_events(exposures, official, frames, *, seen_exposures=None, events=None):
    seen_exposures = set() if seen_exposures is None else seen_exposures
    events = {} if events is None else events
    for row in exposures:
        check_frame_clock(row, frames)
        key = (row_id(row.get("scenario_id")), row["world_frame"])
        require(key not in seen_exposures and type(row.get("planned")) is bool and row.get("outcome"),
                "invalid or duplicate scenario exposure")
        seen_exposures.add(key)
        for flag in ("actual_active", "exposed", "valid"):
            require(flag in row and (row[flag] is None or type(row[flag]) is bool), f"invalid exposure {flag}")
        require(isinstance(row.get("missing_reasons"), dict), "missing scenario evidence disposition")
        if row["outcome"] in ("success", "failure", "succeeded", "failed"):
            require(row["valid"] is True and row["exposed"] is True, "outcome without valid actual exposure")
    for row in official:
        check_frame_clock(row, frames)
        event_id = row_id(row.get("event_id"))
        revision = row.get("revision")
        prior = events.get(event_id)
        require(integer(revision) and (revision in (0, 1) if prior is None else revision == prior["revision"] + 1),
                "duplicate or out-of-order official event revision")
        check_frame_clock(row, frames, "first_seen_", "first_seen_world_frame", monotonic=False)
        first_seen = row["first_seen_world_frame"]
        occurred = row.get("occurred_world_frame")
        require(first_seen <= row["world_frame"] and (prior is None or prior["first_seen_world_frame"] == first_seen),
                "invalid official event observation order")
        if row.get("occurred_simulation_time_us") is None:
            require(row.get("occurred_route_time_us") is None and row.get("occurred_time_missing_reason")
                    and (occurred is None or (integer(occurred) and occurred <= first_seen)),
                    "official occurrence lacks time disposition")
        else:
            check_frame_clock(row, frames, "occurred_", "occurred_world_frame", monotonic=False)
            require(occurred <= first_seen, "official event occurred after observation")
        require(row.get("event_type") and row.get("criterion") and row.get("original_event_key"),
                "official event provenance required")
        events[event_id] = row


def validate_records(records, manifest):
    frames, observations = observation_index(records["observations"])
    require(frames or manifest["capture_state"] == "partial", "complete capture lacks world frames")
    predictions = prediction_index(records["predictions"], frames, observations)
    validate_controls(records["controls"], frames, predictions)
    validate_events(records["exposures"], records["official_events"], frames)


@dataclass(frozen=True)
class Bundle:
    digest: str
    manifest: dict
    payloads: dict
    records: dict
    evidence: dict | None = None

    def summary(self):
        return {
            "manifest_sha256": self.digest,
            **{key: self.manifest[key] for key in (
                "evaluation_batch_id", "evaluation_run_id", "attempt_id", "route_id",
                "source_kind", "data_role", "capture_state",
            )},
            "records": {name: len(rows) for name, rows in self.records.items()},
            "statistics_eligible": False,
            "expert_eligible": False,
            "media": ({"status": "AVAILABLE", "kind": FIXTURE_KIND} if self.evidence else
                      {"status": "NOT_AVAILABLE", "reason": "VIDEO_AND_PTS_ABSENT"}),
        }


def load_bundle(path, expected_sha=None):
    if expected_sha is not None:
        digest_text(expected_sha)
    with directory(path) as fd:
        raw = read_file(fd, "manifest.json")
        digest = sha256(raw).hexdigest()
        require(expected_sha is None or digest == expected_sha, "manifest SHA-256 mismatch")
        manifest = json_object(raw)
        files = manifest_files(manifest)
        names = set(os.listdir(fd))
        required = files.keys() | {"manifest.json"}
        require(required <= names <= required | {"status.json"}, "staging file inventory mismatch")
        payloads = {"manifest.json": raw}
        records = {}
        for name in STREAMS:
            filename = f"{name}.jsonl"
            spec = files[filename]
            data = read_file(fd, filename, spec["bytes"])
            require(sha256(data).hexdigest() == spec["sha256"], f"{filename} SHA-256 mismatch")
            rows = [json_object(line) for line in data.splitlines()]
            for row in rows:
                require(all(row.get(key) == manifest[key] for key in (
                    "schema", "evaluation_batch_id", "evaluation_run_id", "attempt_id", "route_id",
                )),
                        f"{filename} crosses evaluation identity")
            payloads[filename] = data
            records[name] = rows
        for filename in files.keys() & MEDIA_FILES:
            spec = files[filename]
            data = read_file(fd, filename, spec["bytes"])
            require(sha256(data).hexdigest() == spec["sha256"], f"{filename} SHA-256 mismatch")
            payloads[filename] = data
    validate_records(records, manifest)
    evidence = evidence_for(manifest, records, payloads, json_object, require)
    return Bundle(digest, manifest, payloads, records, evidence)


def sync_directory(path):
    with directory(path) as fd:
        os.fsync(fd)


class EvaluationStore:
    """Separate, locked evaluation storage. The sealed directory is the receipt."""

    def __init__(self, root):
        self.root = Path(root).absolute()
        require(self.root != TRANSFER_ROOT and self.root.is_relative_to(TRANSFER_ROOT)
                and not self.root.is_relative_to(INCOMING), "evaluation directory outside isolated storage")
        with directory(self.root):
            pass

    def read(self, run, attempt, expected_sha=None):
        path = self.root / "sealed" / identifier(run) / identifier(attempt)
        bundle = load_bundle(path)
        require((bundle.manifest["evaluation_run_id"], bundle.manifest["attempt_id"]) == (run, attempt),
                "sealed path and evaluation identity disagree")
        if expected_sha is not None and bundle.digest != digest_text(expected_sha):
            raise Conflict("evaluation manifest changed")
        return bundle

    def ingest(self, source, expected_sha):
        require(expected_sha is not None, "expected manifest SHA-256 is required")
        bundle = load_bundle(source, expected_sha)
        if bundle.evidence is not None:
            require(self.root.is_relative_to(WAVE4_ROOT), "review fixture outside isolated Wave 4 storage")
            verify_encoded_timing(bundle)
        run = bundle.manifest["evaluation_run_id"]
        attempt = bundle.manifest["attempt_id"]
        with directory(self.root) as root_fd:
            lock_fd = os.open(".ingest.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                              0o600, dir_fd=root_fd)
            with os.fdopen(lock_fd, "rb+") as lock:
                require(stat.S_ISREG(os.fstat(lock.fileno()).st_mode), "invalid intake lock")
                fcntl.flock(lock, fcntl.LOCK_EX)
                sealed = self.root / "sealed"
                sealed.mkdir(mode=0o700, exist_ok=True)
                with directory(sealed):
                    folder = sealed / run
                    folder.mkdir(mode=0o700, exist_ok=True)
                with directory(folder):
                    target = folder / attempt
                    if target.exists() or target.is_symlink():
                        return self.read(run, attempt, bundle.digest), False
                    with TemporaryDirectory(prefix=".import-", dir=folder) as stage:
                        staged = Path(stage) / attempt
                        staged.mkdir(mode=0o700)
                        for name, data in bundle.payloads.items():
                            with (staged / name).open("xb") as out:
                                out.write(data)
                                out.flush()
                                os.fsync(out.fileno())
                        sync_directory(staged)
                        staged.rename(target)
                    for path in (folder, sealed, self.root):
                        sync_directory(path)
        return bundle, True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("verify", "ingest"))
    parser.add_argument("--bundle", choices=("sim-synthetic-v01",), default="sim-synthetic-v01")
    parser.add_argument("--expected-sha256", default=SIM_FIXTURE_SHA)
    args = parser.parse_args()
    source = INCOMING / args.bundle
    try:
        created = False
        if args.action == "ingest":
            bundle, created = EvaluationStore(EVALUATION).ingest(source, args.expected_sha256)
        else:
            bundle = load_bundle(source, args.expected_sha256)
        print(json.dumps({**bundle.summary(), "action": args.action, "created": created}, indent=2))
    except (ValueError, OSError) as error:
        print(f"Evaluation {args.action} failed: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
