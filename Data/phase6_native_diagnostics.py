"""Read pinned diagnostics without modifying their evaluation seals."""

import argparse
from dataclasses import dataclass
import errno
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import tarfile
from tempfile import TemporaryDirectory

from phase6_frozen_sim import STOP_COMMIT
from phase6_ingest import TRANSFER_ROOT, digest_text, directory, integer, json_object, read_file, require, sync_directory
from phase6_live import CARLA, TEST, safe_parts, verified_artifact, write_json
from phase6_native_capture import DEV10_STORE, NativeCaptureStore, read_capture_seal

DIAGNOSTIC_COMMIT = "56181c5cd653ad84d0c564420f382fcdd330fee7"
REFERENCE = TRANSFER_ROOT / "reference/sim-diagnostic-cpu-56181c5c"
ARCHIVE_NAME = "sim-diagnostic-cpu-pairs.tar"
ARCHIVE_SHA = "ff293fd23d32aeab2219701b715ee81d36798c607f6e050fee7e78d0b2c08e1c"
ARCHIVE_BYTES = 256000
SIDE = "diagnostic-cpu"
EVENT = "off:cpu-collision"
SCHEMA = "phase6-diagnostic-rules/cpu-v1"
CASE_SCHEMA = "phase6-diagnostic-case/cpu-v1"
CLOCKS = ("world_frame", "simulation_time_us", "route_time_us")
OFFICIAL_EVENTS = "phase6/official_events.jsonl"
OFFICIAL = "official/checkpoint_endpoint.json"
OBSERVATIONS = "phase6/observations.jsonl"
CONTROLS = "phase6/controls.jsonl"
PREDICTIONS = "phase6/predictions.jsonl"
SOURCE_FILES = frozenset({"run.json", OFFICIAL, OFFICIAL_EVENTS, OBSERVATIONS, CONTROLS, PREDICTIONS})
INPUT_FILES = SOURCE_FILES | {"attempt.json", "manifest.json", "outcome.json", "phase6/manifest.json", "phase6/status.json"}
FINDING_FIELDS = frozenset({
    "diagnostic_id", "rule_id", "rule_version", "applicable", "evidence_status", "observed_metrics", "thresholds",
    "relevant_actor_ids", "relevant_time_range", "supporting_artifacts", "candidate_cause", "contradictory_evidence",
    "explanation", "confidence_or_evidence_level",
})
RULES = frozenset({
    "perception.visible_actor_class", "spatial.static_footprint_intersection", "temporal.dynamic_footprint_forecast",
    "speed.target_during_required_hold", "control.brake_throttle_interlock", "navigation.applied_route_branch",
    "observation.applied_plan_camera_clock",
})
APPLICABLE = {"SUPPORTED": True, "NOT_SUPPORTED": True, "INSUFFICIENT_EVIDENCE": None, "NOT_APPLICABLE": False}
LEVELS = {"DIRECT_OBSERVATION", "RULE_SUPPORTED", "AMBIGUOUS", "UNKNOWN"}
REPORTED_CASE_DIR = "CARLA/runs/phase6-w1/worktree/CARLA/runs/phase6-diagnostic-rule-proof/verified-cli"
FACT_POINTER = re.compile(r"/facts/(0|[1-9][0-9]{0,3})\Z")
KNOWN = {
    "multiple": (
        "ef3174b3c8a2f89ad69cd4d8fcacc93c962c213d65c24c4cfab61a9c3186029d",
        "592952546ddf98e586f23acde0398a92a1d484891fc30128ff7b8275832a8008",
        "ed10b232fb990dd71a0f7b964bd035d36d505c07b409bd738bffe3f366bcb539",
    ),
    "normal-yield": (
        "f2ee23dd1d1cae3ab69f3a51c40a286eac1e2dde4e94adf7f6bb05578c7e7f83",
        "91eed9b4f24529493b970691ef98770b938ebfce324b8caac7f1253e76fb704a",
        "8632ba2a0614c9b022111f7f751ffb82f497989b1ff5b7419ca545a4e88d153c",
    ),
    "conflict": (
        "c0fc6666b34237b378c07508132245a7728abdd84a8a263ee1a353c8558a7d10",
        "da8f4a624af94d4282139c8c36e4d128836687d2aff0c4df5e31bcbd0ca82f00",
        "26e1cfe64419b923064bb500e00c0f82d5c11ade292fc29679657bfdf2802d5b",
    ),
}
BY_SEAL = {value[0]: name for name, value in KNOWN.items()}
ACTUAL_REPORTS = {
    "af5e9097b6b5a7855ed475871a50faaf61afcdc566337c9054bf6f504a13bb2e": (
        "w4-dev10-first-proof/positive-25378/diagnosis-25378.json", "off:criterion:9/event:19", 11034,
        "21d764841901ad633cb945bf8e2db34f16f718ab16b4269792e3b6b516e5d159",
    ),
    "16e59e2baa5202b7a676d2cdabb0644d387d9da41106831d336155e8e32d75ba": (
        "w4-dev10-close-proof/positive-17569/diagnosis-17569.json", "off:criterion:3/event:8", 16161,
        "a042266ff4a90a0ea584cdbeeba99a744c75420d7e8cc1d43bf9ff1d2db8958c",
    ),
}


def sealed_bytes(root, name, expected, size=None):
    parts = safe_parts(name)
    with directory(root.joinpath(*parts[:-1])) as fd:
        raw = read_file(fd, parts[-1], size)
    require(sha256(raw).hexdigest() == digest_text(expected), "diagnostic evidence SHA-256 mismatch")
    return raw


def record_objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from record_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from record_objects(child)


def clock_matches(reference, row, prefix=""):
    return (reference["world_frame"] == row.get("world_frame")
            and all(reference[key] == row.get(prefix + key) for key in CLOCKS[1:]))


def validate_findings(document):
    findings = document.get("diagnostics")
    require(isinstance(findings, list) and len(findings) == len(RULES)
            and all(isinstance(row, dict) for row in findings)
            and {row.get("rule_id") for row in findings} == RULES
            and len({row.get("diagnostic_id") for row in findings}) == len(RULES), "unexpected §55 rule inventory")
    for row in findings:
        status = row.get("evidence_status")
        require(row.keys() == FINDING_FIELDS and status in APPLICABLE and row["applicable"] is APPLICABLE[status]
                and row["confidence_or_evidence_level"] in LEVELS
                and all(isinstance(row[key], list) for key in (
                    "observed_metrics", "thresholds", "relevant_actor_ids", "supporting_artifacts", "contradictory_evidence"))
                and isinstance(row["explanation"], dict) and isinstance(row["relevant_time_range"], dict),
                "invalid §55 rule fields or decision")
        require(all(isinstance(metric.get("unit"), str) and isinstance(metric.get("sources"), list)
                    for metric in row["observed_metrics"])
                and all(isinstance(threshold.get("unit"), str) for threshold in row["thresholds"]),
                "diagnostic measurement unit or provenance missing")
    supported = {row["candidate_cause"] for row in findings if row["evidence_status"] == "SUPPORTED"}
    require(isinstance(document["root_cause_candidates"], list)
            and all(isinstance(cause, str) and cause.endswith("_SUSPECTED") for cause in supported)
            and set(document["root_cause_candidates"]) == supported, "diagnostic candidate provenance mismatch")


@dataclass(frozen=True)
class Diagnostic:
    raw: bytes
    case_raw: bytes | None
    document: dict
    case_name: str | None
    sha: str
    anchors: dict
    rule_source_commit: str = DIAGNOSTIC_COMMIT


def check_source(reference, seal, doc, case, case_name, streams, observation):
    file = reference.get("file")
    safe_parts(file)
    if reference.get("file_scope") == "project":
        alias = f"{REPORTED_CASE_DIR}/case-{case_name}/case.json"
        pointer = FACT_POINTER.fullmatch(reference.get("json_pointer", ""))
        require(file == alias and reference["file_sha256"] == doc["case_sha256"]
                and reference.get("source_kind") == TEST and pointer is not None, "unapproved synthetic evidence reference")
        index = int(pointer[1])
        require(index < len(case["facts"]) and all(reference[key] == case["facts"][index].get(key)
                for key in (*CLOCKS, "actor_id", "prediction_id", "observation_id")), "synthetic evidence pointer or Frame mismatch")
    else:
        require(file in SOURCE_FILES and file in seal.meta["files"]
                and reference["file_sha256"] == seal.meta["files"][file]["sha256"], "diagnostic source is outside the current seal")
    if observation is None:
        require(file in {"run.json", OFFICIAL}, "timed diagnostic source has no exact observation")
        return
    if "observation_id" in reference:
        require(reference["observation_id"] == observation["observation_id"], "diagnostic Observation ID disagrees")
    if "camera_tag" in reference:
        sensor = observation["sensors"].get(reference["camera_tag"], {})
        require(all(sensor.get(key) == reference.get(key) for key in ("sensor_frame", "sensor_time_us")), "diagnostic camera clock disagrees")
    frame = reference["world_frame"]
    if "prediction_id" in reference:
        prediction_id = reference["prediction_id"]
        same_frame_controls = [row for row in streams[CONTROLS] if row["world_frame"] == frame]
        generated = any(row["prediction_id"] == prediction_id and clock_matches(reference, row, "generated_") for row in streams[PREDICTIONS])
        applied = any(row.get("prediction_id") == prediction_id and row["record_kind"] == "applied" for row in same_frame_controls)
        require(generated or (file != PREDICTIONS and applied), "diagnostic Prediction belongs to another Frame")
    if file == CONTROLS:
        kind = reference.get("record_kind", "applied")
        retained_clocks = ("generated_simulation_time_us", "generated_route_time_us",
                           "generated_monotonic_time_ns", "applied_monotonic_time_ns")
        require(any(row["record_kind"] == kind and row["control_id"] == reference["control_id"]
                    and clock_matches(reference, row, f"{kind}_")
                    and ((row.get("reference") or {}).get("prediction_id") == reference.get("prediction_id"))
                    and all(row.get(key) == reference[key] for key in retained_clocks if key in reference)
                    for row in streams[CONTROLS]), "diagnostic Control belongs to another Frame")
    if file == OFFICIAL_EVENTS:
        require(reference.get("event_id") == doc["event_id"]
                and any(row["event_id"] == reference["event_id"] and row["revision"] == reference["revision"]
                        and row["actor_id"] == reference["actor_id"] and clock_matches(reference, row)
                        for row in streams[OFFICIAL_EVENTS]), "diagnostic reference belongs to another Event")


def validate(seal, folder, case_name, case, doc):
    case_sha = KNOWN[case_name][1]
    require(seal.meta["source_kind"] == TEST and doc.get("source_kind") == case.get("source_kind") == TEST
            and doc.get("data_role") == "evaluation_only" and doc.get("statistics_exclusion") == TEST
            and doc.get("schema") == SCHEMA and doc.get("rule_set_version") == "1.0.0" and case.get("schema") == CASE_SCHEMA
            and case.get("identity") == seal.scope and all(doc.get(key) == value for key, value in seal.scope.items())
            and doc.get("event_id") == case.get("event_id") == EVENT
            and doc.get("input_manifest_sha256") == case.get("input_manifest_sha256") == seal.digest
            and doc.get("case_sha256") == case_sha, "diagnostic Run, Attempt, Route, Event or original seal differs")
    validate_findings(doc)
    streams, records = {}, {}
    for name in SOURCE_FILES:
        spec = seal.meta["files"][name]
        raw = sealed_bytes(folder, name, spec["sha256"], spec["bytes"])
        if name.endswith(".jsonl"):
            streams[name] = [json_object(line) for line in raw.splitlines()]
            require(all(all(row.get(key) == value for key, value in seal.scope.items()) for row in streams[name]),
                    "diagnostic source stream scope differs")
        elif name == OFFICIAL:
            records = json_object(raw)["_checkpoint"]["records"]
    observations = {row["world_frame"]: row for row in streams[OBSERVATIONS]}
    events = [event for event in streams[OFFICIAL_EVENTS] if event["event_id"] == EVENT]
    require(len(events) == 1 and doc["observed_failure"].get("native_type") == events[0]["event_type"]
            and doc["observed_failure"].get("native_actor_id") == events[0]["actor_id"]
            and doc["observed_failure"]["native_event"].get("event_id") == EVENT
            and doc["requested_world_frame"] in observations, "diagnostic observed Event or requested Frame is unavailable")
    observed = doc["observed_failure"]
    criterion = observed["official_evaluator"].get("infraction")
    message = events[0]["payload"].get("message")
    require(observed.get("official_corroborated") is True and observed.get("criterion") == events[0]["criterion"]
            and criterion == "collisions_vehicle" and isinstance(message, str)
            and len(records) == 1 and records[0]["route_id"] == f"RouteScenario_{seal.scope['route_id']}_rep0"
            and message in records[0]["infractions"].get(criterion, []),
            "diagnostic Event differs from the sealed CPU evaluator record")
    chronology = doc["diagnostic_evidence"]
    occurrence = [step["observation"] for step in chronology["stages"] if step["stage"] == "official_occurrence"]
    require(occurrence == [{key: events[0].get(f"occurred_{key}") for key in CLOCKS}]
            and chronology["official_first_seen"] == {key: events[0].get(f"first_seen_{key}") for key in CLOCKS},
            "diagnostic occurrence or first-observed clock differs from Event")

    anchors = {}
    for reference in record_objects(doc):
        if not all(key in reference for key in CLOCKS):
            require("file" not in reference, "diagnostic file lacks clock fields")
            continue
        world = reference["world_frame"]
        observation = observations.get(world)
        if world is None:
            require(all(reference[key] is None for key in CLOCKS), "partial diagnostic Frame clock")
        else:
            require(all(integer(reference[key]) for key in CLOCKS) and observation is not None
                    and clock_matches(reference, observation), "diagnostic World Frame or clocks do not match the original observation")
            anchors[world] = {key: observation[key] for key in CLOCKS}
        if "file" in reference:
            check_source(reference, seal, doc, case, case_name, streams, observation)
    return anchors


def read_actual_diagnostic(store, seal, folder, receipt):
    from phase6_diagnostic_reverify import check_actual_report, require_actual_capture
    from phase6_frozen_sim import DIAGNOSTIC_VERIFIER_COMMIT

    name, event_id, frame, digest = ACTUAL_REPORTS[seal.digest]
    try:
        raw = sealed_bytes(TRANSFER_ROOT / "live-pilot", name, digest)
    except OSError as error:
        if error.errno != errno.ENOENT:
            raise
        return None
    if receipt is None:
        _, receipt, original = store.read(seal.scope["evaluation_run_id"], seal.scope["attempt_id"], seal.digest)
        require(original == folder, "diagnostic original folder differs")
    require_actual_capture(seal, receipt)
    doc = json_object(raw)
    check_actual_report(doc, seal, event_id, frame)
    versions = doc.get("rule_set_version")
    require(isinstance(versions, str) and versions
            and all(isinstance(row["rule_version"], str) and row["rule_version"] for row in doc["diagnostics"]),
            "diagnostic rule version unavailable")
    event = store.query(folder, receipt, "event", event_id)["official"]
    observed = doc["observed_failure"]
    native = observed["native_event"]
    require(event is not None and native["event_id"] == event_id and native["revision"] == event["revision"]
            and native["actor_id"] == observed["native_actor_id"] == event["actor_id"]
            and observed["native_type"] == event["event_type"] and observed["criterion"] == event["criterion"]
            and doc["diagnostic_evidence"]["official_first_seen"] == {key: event[f"first_seen_{key}"] for key in CLOCKS},
            "diagnostic official Event or revision differs")
    occurrence, = (step["observation"] for step in doc["diagnostic_evidence"]["stages"] if step["stage"] == "official_occurrence")
    require(occurrence == {key: event[f"occurred_{key}"] for key in CLOCKS}, "diagnostic occurrence differs")

    anchors, queried, checked = {}, {}, set()
    for reference in record_objects(doc):
        if "file" in reference:
            file = reference["file"]
            require(file in SOURCE_FILES and file in seal.files and seal.files[file]["sha256"] == reference["file_sha256"],
                    "diagnostic file is outside the verified seal")
            if file not in checked:
                verified_artifact(folder, receipt, file)
                checked.add(file)
        if not all(key in reference for key in CLOCKS) or reference["world_frame"] is None:
            continue
        world = reference["world_frame"]
        require(all(integer(reference[key]) for key in CLOCKS), "invalid actual diagnosis clock")
        if world not in queried:
            queried[world] = store.query(folder, receipt, "frame", world)
        detail = queried[world]
        if detail is None:
            require(reference.get("file") in (None, OFFICIAL_EVENTS), "diagnostic Frame has no original observation")
            continue
        obs = detail["observation"]
        require(clock_matches(reference, obs) and ("observation_id" not in reference or reference["observation_id"] == obs["observation_id"]),
                "diagnostic Frame or Observation ID differs")
        if obs.get("observation_state") == "observed" and obs.get("observation_id"):
            anchors[world] = {key: obs[key] for key in CLOCKS}
    require(frame in anchors, "diagnostic requested Frame has no observed input")
    return Diagnostic(raw, None, doc, None, digest, anchors, DIAGNOSTIC_VERIFIER_COMMIT)


def read_diagnostic(store, seal, folder, receipt=None):
    if store.root == DEV10_STORE and seal.meta["source_kind"] == CARLA and seal.digest in ACTUAL_REPORTS:
        return read_actual_diagnostic(store, seal, folder, receipt)
    case_name = BY_SEAL.get(seal.digest) if seal.meta["source_kind"] == TEST else None
    if case_name is None:
        return None
    path = store.root / SIDE / seal.digest
    if not path.exists() and not path.is_symlink():
        return None
    _, case_sha, result_sha = KNOWN[case_name]
    case_raw = sealed_bytes(path, "case.json", case_sha)
    raw = sealed_bytes(path, "diagnosis.json", result_sha)
    document = json_object(raw)
    anchors = validate(seal, folder, case_name, json_object(case_raw), document)
    return Diagnostic(raw, case_raw, document, case_name, result_sha, anchors)


def stage(case_name, store):
    require(store.kind == TEST, "diagnostic fixture requires isolated CPU storage")
    manifest, case_sha, result_sha = KNOWN[case_name]
    raw = sealed_bytes(REFERENCE, ARCHIVE_NAME, ARCHIVE_SHA, ARCHIVE_BYTES)
    inventory = {f"{case}/{name}" for case in KNOWN for name in (
        "case.json", "diagnosis.json", *(f"input/{name}" for name in INPUT_FILES))}
    with directory(TRANSFER_ROOT / "runtime/tmp"), TemporaryDirectory(dir=TRANSFER_ROOT / "runtime/tmp", prefix="diagnostic-fixture-") as tmp:
        scratch = Path(tmp)
        with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
            members = archive.getmembers()
            require(len(members) == len(inventory) and {member.name for member in members} == inventory
                    and all(member.isfile() for member in members), "unexpected SIM diagnostic archive inventory")
            for member in members:
                if member.name.startswith(f"{case_name}/"):
                    path = scratch.joinpath(*safe_parts(member.name))
                    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with archive.extractfile(member) as content:
                        write_json(path, content.read())
        source = scratch / case_name
        original = source / "input"
        case_raw = sealed_bytes(source, "case.json", case_sha)
        result_raw = sealed_bytes(source, "diagnosis.json", result_sha)
        seal = read_capture_seal(original, manifest)
        validate(seal, original, case_name, json_object(case_raw), json_object(result_raw))
        receipt, imported = store.ingest(original, manifest, fixture_commit=STOP_COMMIT)
        folder = store.root / SIDE
        folder.mkdir(mode=0o700, exist_ok=True)
        with directory(folder), TemporaryDirectory(dir=folder, prefix=".diagnosis-") as tmp_side:
            entry = Path(tmp_side) / "entry"
            entry.mkdir(mode=0o700)
            write_json(entry / "case.json", case_raw)
            write_json(entry / "diagnosis.json", result_raw)
            sync_directory(entry)
            try:
                entry.rename(folder / manifest)
                sync_directory(folder)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
        _, _, sealed_folder = store.read(seal.scope["evaluation_run_id"], seal.scope["attempt_id"], manifest)
        require(read_diagnostic(store, seal, sealed_folder) is not None, "diagnostic sidecar missing after staging")
        return {"case": case_name, "input_manifest_sha256": manifest, "diagnosis_sha256": result_sha,
                "source_kind": receipt["source_kind"], "capture_created": imported, **seal.scope}


def main():
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=tuple(KNOWN))
    parser.add_argument("store", type=Path)
    args = parser.parse_args()
    try:
        result = stage(args.case, NativeCaptureStore(args.store))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Diagnostic fixture rejected: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
