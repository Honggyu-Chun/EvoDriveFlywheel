"""Seal and verify scoped Phase 6 SIM Pilot Attempt bundles without running CARLA."""

import argparse
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

from phase6_eval import (
    ATTEMPT_ID,
    BASELINE,
    COMPLETED,
    DRIVING_FAILURES,
    LEVEL_C_DEV10,
    LEVEL_C_ROUTES,
    LEVEL_C_SCHEMA,
    LEVEL_C_SOURCES,
    LEVEL_C_TECHNICAL,
    MANIFEST,
    PROBE,
    RUN_ID,
    TIER_SOURCES,
    project_path,
    sha256,
    verify_runner_provenance,
)
from phase6_export_validation import (
    IDENTITY,
    SCHEMA,
    STREAMS,
    References,
    digest,
    integer,
    json_object,
    message_sha,
    require,
)
from phase6_export_media import check_evidence, evidence_sources
import phase6_export_tiers as tiers
from probe.phase6_records import (
    FRAMES,
    ROUTE_TIMEOUT_MESSAGE,
    ROUTE_TIMEOUT_TYPE,
    Identity,
)


MIB = 1024**2
PILOT_LIMIT = 2 * 1024**3
SMALL_JSON = 4 * MIB
MANIFEST_LIMIT = 32 * MIB
CHUNK = MIB
W4_TECH_LEVEL_C = {
    "phase6_level_c_observer.py": "4e38a62b1e9e3606ad98b692e573eccbbbd64c853307822d0adc22115404643b",
    "phase6_level_c_runtime.py": "dacaaad37c557e9de2ab5fd5e1c3d43f5f1f48c30bad4ab102cca808d583bfdf",
}
W4_DEV10_LEVEL_C = {
    "phase6_level_c_observer.py": "b14cd7d3eee7655196573f9b9c02460b24e56589f7755a0bb8075de3e260df02",
    "phase6_level_c_runtime.py": "d373fb1e2aac6da78d53c5f1b28b3b6d3270f76b666260f22f10e841030d03cc",
}
KINDS = ("carla_evaluation", "cpu_contract_fixture")
BUNDLE = "sim_evaluation_attempt/v1"
OFFICIAL = "official/checkpoint_endpoint.json"
EVIDENCE = "phase6-evidence"
OBJECTS = {
    **tiers.OBJECTS,
    "run.json": "run_manifest",
    "attempt.json": "attempt_manifest",
    "outcome.json": "evaluator_disposition",
    OFFICIAL: "official_evaluator_json",
    "phase6/manifest.json": "producer_manifest",
    "phase6/status.json": "producer_capture_status",
    f"{EVIDENCE}/status.json": "evidence_capture_status",
    f"{EVIDENCE}/reference.json": "full_reference_summary",
}
JOURNALS = {
    **tiers.JOURNALS,
    **{f"phase6/{name}.jsonl": f"{name}_jsonl" for name in STREAMS},
    f"{EVIDENCE}/signals.jsonl": "candidate_failure_signals",
    f"{EVIDENCE}/drops.jsonl": "capture_drop_journal",
    f"{EVIDENCE}/clip-jpeg.jsonl": "event_clip_source_index",
    f"{EVIDENCE}/clips.jsonl": "event_clip_pts_index",
    f"{EVIDENCE}/reference-jpeg.jsonl": "full_reference_source_index",
    f"{EVIDENCE}/reference-pts.jsonl": "full_reference_pts_index",
}
MEDIAS = (
    *tiers.MEDIAS,
    (rf"{EVIDENCE}/[a-f0-9]{{64}}\.mkv", "event_clip_video"),
    (rf"{EVIDENCE}/reference\.mkv", "full_reference_video"),
    (rf"{EVIDENCE}/clip-jpeg/[a-f0-9]{{64}}-[0-9]+\.frame", "event_clip_jpeg"),
    (rf"{EVIDENCE}/reference-jpeg/[0-9]+\.jpg", "full_reference_jpeg"),
)
CAPS = {
    **tiers.CAPS,
    "telemetry": 64 * MIB,
    "journal": 16 * MIB,
    "event_clip_jpeg": 64 * MIB,
    "event_clip_video": 64 * MIB,
    "full_reference_jpeg": 256 * MIB,
    "full_reference_video": 256 * MIB,
}
# D-009 approved the predecessor of the tier producer. Retain its exact receipt contract.
LEGACY_PROBE = {
    "phase6_hooks.py": "748dce27a82fd722cfbb73d0c6e942abd08b8a210b89bfc9cf15a4b135c23b2b",
    "phase6_records.py": "5a7a1462773ab317e4cd9570e722cf60f4388315f7c22e6fa3006eb99d343c79",
    "phase6_live.py": "5233df4f74a57586d3020b18c46c9261656a0fc029538361fbe61159900d7af9",
    "phase6_evidence.py": "95a9cb20142bf69592bca144a8586ce3c6549f05dd6e092784864ad214413115",
    "phase6_video.py": "c19f070d3890f5435a120c49bddd937fc2f9a88666174b92b866dbf6037d7e3e",
}
# The Wave 3 tier release and its lightweight profile used this exact producer.
W3_TIER_PROBE = {
    **LEGACY_PROBE,
    "phase6_hooks.py": "28cb2f7b8673b64892c3e8547c9965ddd582ba9dc74112abfa662786cc537d75",
    "phase6_live.py": "d1ee8871825c7460eefc1a0cd64ffe628118cc6354013b5ec95637b798bac1cb",
    "phase6_video.py": "deb91d260f73abfb72c2b7c2669c44c5f9757d71ee74cf25b310a34179632be4",
    "phase6_tiers.py": "d0821c0f6ee7c880b284b96b76349fb965abdec1e771292703034a7abdf7aec8",
    "phase6_tier_context.py": "4586ea33434adb953704aa61c2d715fc1129846601224c752dc0cb7549cc1049",
}
W3_PILOT_PROBE = {
    **W3_TIER_PROBE,
    "phase6_hooks.py": "605b74a2a039a1cd308ddad7e8121026d24a88b5fabc4deac9e9263a1b34a51b",
    "phase6_records.py": "ba471a7f6d8c1a80a2e1c825b4875285877d51328ae7b2c2319aabcbf867ae73",
}
# The official first Dev10 producer, pinned independently of later tier fixes.
W4_DEV10_PROBE = {
    **W3_PILOT_PROBE,
    "phase6_hooks.py": "80e8664e320b4e0d3f096ee6c3478cbd4aaa5233a87743b6fb86300c96746ac9",
}
# Exact predecessor fingerprints for archives validated before route node recording.
W6_D015_PROBE = {
    **W4_DEV10_PROBE,
    "phase6_tiers.py": "467ef403fabddb46bfd9a4eba65482a4b88b3c37254824d811547ea13ee15ac8",
    "phase6_tier_context.py": "60fc911c37fe79c2ae695c18763fd5d0becdc5a7167f9877282ddd795c9c2d13",
}
W6_PRE_TIMEOUT_PROBE = {
    **W6_D015_PROBE,
    "phase6_live.py": "75c6732ff2efb451660ee36afebc2d331007fe269f7f6314c54111f25cbfe39b",
}
W6_PRE_CANDIDATE_WINDOW_PROBE = {
    **W6_PRE_TIMEOUT_PROBE,
    "phase6_hooks.py": "21585e28c63de14e36fe57520f9e543ff9e2e3e2a5e46b50c8f1b2b942d695c0",
    "phase6_records.py": "6f894ce03d91fd7931adf344172f5ee28fd8c11648faed2dbe614bd32ecca634",
    "phase6_evidence.py": "bb1f2cb17507ff41d1a70b1573b98067fab42dae622a814e6a679f595e7d988d",
}
INFRACTIONS = {
    "COLLISION_STATIC": "collisions_layout",
    "COLLISION_VEHICLE": "collisions_vehicle",
    "COLLISION_PEDESTRIAN": "collisions_pedestrian",
    "TRAFFIC_LIGHT_INFRACTION": "red_light",
    "STOP_INFRACTION": "stop_infraction",
    "OUTSIDE_ROUTE_LANES_INFRACTION": "outside_route_lanes",
    "SCENARIO_TIMEOUT": "scenario_timeouts",
    ROUTE_TIMEOUT_TYPE: "route_timeout",
    "YIELD_TO_EMERGENCY_VEHICLE": "yield_emergency_vehicle_infractions",
    "ROUTE_DEVIATION": "route_dev",
    "VEHICLE_BLOCKED": "vehicle_blocked",
}


def role(name):
    require(isinstance(name, str) and len(name) <= 200, "invalid artifact path")
    if name in OBJECTS:
        return OBJECTS[name]
    if name in JOURNALS:
        return JOURNALS[name]
    for expression, value in MEDIAS:
        if re.fullmatch(expression, name):
            return value
    raise ValueError(f"unsupported artifact path: {name}")


def journal_group(name):
    if name in tiers.JOURNALS:
        return "video_tiers_journal"
    return "telemetry" if name.startswith("phase6/") else "journal"


def file_cap(name, value):
    if name in OBJECTS:
        return SMALL_JSON
    if name in JOURNALS:
        return CAPS[journal_group(name)]
    if value in tiers.PER_FILE:
        return tiers.PER_FILE[value]
    if value.endswith("_jpeg"):
        return 64 * 1024
    return CAPS[value]


def clean_path(path):
    path = path.absolute()
    require(path.resolve() == path, f"symlink or ambiguous path: {path}")
    return path


def project_source(root, path):
    return clean_path(project_path(root, clean_path(path)))


@contextmanager
def read_file(path, limit):
    file = clean_path(path)
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        original = os.fstat(handle.fileno())
        require(
            stat.S_ISREG(original.st_mode) and original.st_size <= limit,
            f"unsupported type or byte cap exceeded: {path}",
        )
        yield handle, original.st_size
        after = os.fstat(handle.fileno())
        require(
            (original.st_size, original.st_mtime_ns, original.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns),
            f"file changed during read: {path}",
        )


def read_json(path, limit=SMALL_JSON):
    with read_file(path, limit) as (handle, size):
        data = handle.read(size + 1)
        require(len(data) == size, f"JSON byte count changed: {path}")
    return json_object(data), data


def fingerprint(path, limit, output=None):
    sha = hashlib.sha256()
    count = 0
    with read_file(path, limit) as (source, size):
        for block in iter(lambda: source.read(CHUNK), b""):
            count += len(block)
            require(count <= size, f"file grew during read: {path}")
            sha.update(block)
            if output is not None:
                output.write(block)
    require(count == size, f"unexpected file length: {path}")
    return {"bytes": count, "sha256": sha.hexdigest()}


def inspect_inventory(bundle, files, *, hashes=True):
    require(
        isinstance(files, dict) and 3 <= len(files) <= 70_000, "invalid inventory size"
    )
    total, groups = 0, {}
    for name, facts in files.items():
        expected_role = role(name)
        require(
            isinstance(facts, dict)
            and set(facts) == {"role", "bytes", "sha256"}
            and facts["role"] == expected_role
            and integer(facts["bytes"])
            and facts["bytes"] <= file_cap(name, expected_role),
            f"invalid file role or bytes: {name}",
        )
        digest(facts["sha256"])
        total += facts["bytes"]
        require(total <= PILOT_LIMIT, "2 GiB Pilot budget exceeded")
        if name in JOURNALS:
            group = journal_group(name)
        else:
            group = expected_role
        groups[group] = groups.get(group, 0) + facts["bytes"]
        if group in CAPS:
            require(groups[group] <= CAPS[group], f"{group} aggregate cap exceeded")
    # These are data files only. Temporary, hidden, and unknown payloads are rejected.
    names = set()
    directories = {str(parent) for name in files for parent in Path(name).parents}
    for folder, children, entries in os.walk(bundle, followlinks=False):
        for name in children + entries:
            actual = Path(folder) / name
            require(not actual.is_symlink(), f"symlink in bundle: {actual}")
        for name in children:
            require(
                str((Path(folder) / name).relative_to(bundle)) in directories,
                f"undeclared directory: {name}",
            )
        for name in entries:
            names.add(str((Path(folder) / name).relative_to(bundle)))
            require(len(names) <= len(files) + 1, "extra undeclared file")
    require(names == set(files) | {"manifest.json"}, "bundle file inventory mismatch")
    for name, facts in files.items():
        if hashes:
            actual = fingerprint(bundle / name, file_cap(name, facts["role"]))
            require(
                actual == {"bytes": facts["bytes"], "sha256": facts["sha256"]},
                f"file size or SHA mismatch: {name}",
            )
        else:
            info = (bundle / name).stat()
            require(
                stat.S_ISREG(info.st_mode) and info.st_size == facts["bytes"],
                f"stored bytes changed: {name}",
            )
    return total


def profile(plan):
    observer = plan.get("phase6_observer")
    evidence = plan.get("phase6_evidence")
    tier_config = plan.get("phase6_video_tiers")
    if observer is not None:
        require(
            isinstance(observer, dict) and observer.get("schema") == SCHEMA,
            "unknown telemetry producer",
        )
        for label in ("hooks_sha256", "records_sha256"):
            digest(observer.get(label))
    selected = (
        {"mode": "light" if observer else "baseline", "full_reference": False}
        if evidence is None
        else evidence_profile(observer, evidence)
    )
    if tier_config is not None:
        require(
            isinstance(tier_config, dict)
            and observer
            and tier_config.get("mode") in ("baseline", "light", "full")
            and (evidence is None or tier_config["mode"] == selected["mode"])
            and (evidence is not None or tier_config["mode"] != "full")
            and all(
                type(tier_config.get(k)) is bool
                for k in ("route_video", "six_camera_evidence")
            )
            and (tier_config["route_video"] or tier_config["six_camera_evidence"])
            and (not tier_config["six_camera_evidence"] or selected["mode"] == "full"),
            "invalid video tier profile",
        )
        sources = tier_config.get("sources")
        require(
            isinstance(sources, dict) and set(sources) == set(TIER_SOURCES),
            "video tier producer hashes missing",
        )
        for value in sources.values():
            digest(value)
        selected["mode"] = tier_config["mode"]
        selected["video_tiers"] = {
            k: tier_config[k] for k in ("route_video", "six_camera_evidence")
        }
    level_c = plan.get("phase6_level_c_observer")
    if level_c is not None:
        require(
            isinstance(level_c, dict)
            and level_c.get("schema") == LEVEL_C_SCHEMA
            and isinstance(level_c.get("sources"), dict)
            and set(level_c["sources"]) == set(LEVEL_C_SOURCES)
            and plan.get("set") == "dev10"
            and isinstance(plan.get("route_ids"), list)
            and bool(plan["route_ids"]),
            "invalid Level C observer provenance",
        )
        role = level_c.get("role")
        require(
            (
                role == LEVEL_C_TECHNICAL
                and selected == {"mode": "light", "full_reference": False}
                and set(plan["route_ids"]) <= set(LEVEL_C_ROUTES)
            )
            or (
                role == LEVEL_C_DEV10
                and selected
                == {
                    "mode": "full",
                    "full_reference": False,
                    "video_tiers": {"route_video": True, "six_camera_evidence": True},
                }
                and plan["route_ids"]
                == [row["route"] for row in read_json(MANIFEST)[0]["sets"]["dev10"]]
            ),
            "invalid Level C observer profile or route scope",
        )
        for value in level_c["sources"].values():
            digest(value)
    return selected


def evidence_profile(observer, evidence):
    require(
        isinstance(evidence, dict)
        and observer
        and evidence.get("mode") in ("baseline", "light", "full")
        and type(evidence.get("full_reference")) is bool
        and (evidence["mode"] == "full" or evidence["full_reference"]),
        "invalid recorded evidence profile",
    )
    source = evidence.get("sources")
    require(
        isinstance(source, dict)
        and set(source) == {"phase6_live.py", "phase6_evidence.py", "phase6_video.py"},
        "missing evidence source hashes",
    )
    for sha in source.values():
        digest(sha)
    return {"mode": evidence["mode"], "full_reference": evidence["full_reference"]}


def source_identity(plan, attempt, source, *, expected_runner_commit=None):
    batch, route, physical = (
        plan.get("run_id"),
        attempt.get("route"),
        attempt.get("attempt_id"),
    )
    require(
        isinstance(batch, str)
        and RUN_ID.fullmatch(batch)
        and integer(route)
        and route > 0
        and isinstance(physical, str)
        and ATTEMPT_ID.fullmatch(physical),
        "invalid batch, route, or physical attempt ID",
    )
    identity = asdict(Identity.for_attempt(batch, route, physical))
    require(
        attempt.get("run_id") == batch
        and all(attempt.get(k) == identity[k] for k in IDENTITY[:-1]),
        "Run/Attempt identity mismatch",
    )
    require(
        (
            source == "cpu_contract_fixture"
            and plan.get("source_kind") == source
            and bool(plan.get("fixture_provenance"))
        )
        or (
            source == "carla_evaluation"
            and "source_kind" not in plan
            and "fixture_provenance" not in plan
        ),
        "CPU fixture provenance cannot be promoted",
    )
    pinned, raw = read_json(MANIFEST)
    require(
        plan.get("schema") == pinned["schema"]
        and plan.get("data_role") == "evaluation_only"
        and plan.get("protocol") == pinned["protocol"]
        and plan.get("model") == pinned["model"]
        and plan.get("manifest_sha256") == hashlib.sha256(raw).hexdigest(),
        "unrecognized official Run protocol or model",
    )
    for label in ("baseline_sha256", "probe_sha256"):
        digest(plan.get(label))
    if "phase6_runner" in plan or expected_runner_commit is not None:
        verify_runner_provenance(
            plan.get("phase6_runner"),
            expected_commit=expected_runner_commit,
            source_root=Path(__file__).resolve().parents[2],
        )
    if source == "carla_evaluation":
        check_producer(plan)
    catalog = {item["route"]: item for item in pinned["sets"].get(plan.get("set"), [])}
    route_ids = plan.get("route_ids")
    require(
        isinstance(route_ids, list)
        and route_ids
        and all(integer(x) and x in catalog for x in route_ids)
        and route_ids == [x for x in catalog if x in route_ids]
        and route in route_ids
        and plan.get("routes") == [catalog[x] for x in route_ids],
        "attempt route is outside the pinned Run",
    )
    return identity


def check_producer(plan):
    require(
        plan["baseline_sha256"] == sha256(BASELINE)
        and plan["probe_sha256"] == sha256(PROBE),
        "Run baseline or probe differs from the approved producer",
    )
    observer = plan.get("phase6_observer")
    tiers_config = plan.get("phase6_video_tiers")
    evidence = plan.get("phase6_evidence")
    supplied = {}
    if observer is not None:
        require(
            isinstance(observer, dict),
            "invalid telemetry producer",
        )
        supplied.update(
            {
                "phase6_hooks.py": observer.get("hooks_sha256"),
                "phase6_records.py": observer.get("records_sha256"),
            }
        )
    if evidence is not None:
        require(
            isinstance(evidence, dict)
            and isinstance(evidence.get("sources"), dict)
            and set(evidence["sources"])
            == {"phase6_live.py", "phase6_evidence.py", "phase6_video.py"},
            "invalid evidence producer hashes",
        )
        supplied.update(evidence["sources"])
    if tiers_config is not None:
        require(
            isinstance(tiers_config, dict)
            and isinstance(tiers_config.get("sources"), dict)
            and set(tiers_config["sources"]) == set(TIER_SOURCES),
            "invalid video tier producer",
        )
        require(
            all(
                supplied.get(k, val) == val
                for k, val in tiers_config["sources"].items()
            ),
            "evidence and video tier producers disagree",
        )
        supplied.update(tiers_config["sources"])
    current = {name: sha256(PROBE.with_name(name)) for name in supplied}
    archived = any(
        supplied == {name: revision[name] for name in supplied}
        for revision in (
            W6_D015_PROBE,
            W6_PRE_TIMEOUT_PROBE,
            W6_PRE_CANDIDATE_WINDOW_PROBE,
        )
    )
    level_c = plan.get("phase6_level_c_observer")
    if level_c is not None:
        profile(plan)
        current_level_c = {
            name: sha256(PROBE.with_name(name)) for name in LEVEL_C_SOURCES
        }
        current_producer = (supplied == current or archived) and (
            level_c["sources"] == current_level_c
            or level_c["role"] == LEVEL_C_TECHNICAL
            and level_c["sources"] == W4_TECH_LEVEL_C
        )
        frozen_dev10_producer = (
            level_c["role"] == LEVEL_C_DEV10
            and supplied == W4_DEV10_PROBE
            and level_c["sources"] == W4_DEV10_LEVEL_C
        )
        require(
            observer is not None and (current_producer or frozen_dev10_producer),
            "Level C sidecar runtime or observer source differs",
        )
        return
    require(
        supplied == current
        or archived
        or supplied == {name: W3_PILOT_PROBE[name] for name in supplied}
        or supplied == {name: W3_TIER_PROBE[name] for name in supplied}
        or (
            tiers_config is None
            and supplied == {name: LEGACY_PROBE[name] for name in supplied}
        ),
        "Run capture producer differs from approved sources",
    )


def official_status(bundle, files, disposition, route, source):
    state = disposition.get("state")
    terminal = state in ("completed", "driving_failed")
    require(
        terminal or state in ("interrupted", "infrastructure_error"),
        "invalid evaluator disposition",
    )
    artifact = disposition.get("official_artifact")
    if OFFICIAL in files:
        require(
            isinstance(artifact, dict)
            and isinstance(artifact.get("path"), str)
            and re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}/evaluation/checkpoint_endpoint\.json",
                artifact["path"],
            )
            and all(files[OFFICIAL][k] == artifact.get(k) for k in ("bytes", "sha256")),
            "official original differs from the Runner hash or path",
        )
        report, _ = read_json(bundle / OFFICIAL)
        checkpoint = report.get("_checkpoint")
        require(
            isinstance(checkpoint, dict)
            and isinstance(checkpoint.get("records"), list)
            and len(checkpoint["records"]) <= 1,
            "unsupported official checkpoint structure",
        )
        official_records = checkpoint["records"]
        if official_records:
            require(
                isinstance(official_records[0], dict)
                and official_records[0].get("route_id")
                == f"RouteScenario_{route}_rep0",
                "official route identity mismatch",
            )
        if terminal:
            require(
                len(official_records) == 1
                and checkpoint.get("progress") == [1, 1]
                and report.get("eligible") is True
                and report.get("entry_status") == "Finished"
                and official_records[0] == disposition.get("official_record"),
                "official score is incomplete or differs from Run",
            )
            record = official_records[0]
            statuses = COMPLETED if state == "completed" else DRIVING_FAILURES
            require(
                record.get("status") in statuses
                and isinstance(record.get("scores"), dict)
                and all(
                    type(record["scores"].get(k)) in (int, float)
                    and math.isfinite(record["scores"][k])
                    for k in ("score_route", "score_penalty", "score_composed")
                ),
                "invalid official status or scores",
            )
    else:
        require(
            not terminal and artifact is None and disposition.get("reason"),
            "missing official checkpoint or error reason",
        )
    if not terminal:
        require(
            disposition.get("official_record") is None and disposition.get("reason"),
            "unverified official record promoted",
        )
    return {
        "state": "present" if OFFICIAL in files else "missing_error",
        "reason": None if OFFICIAL in files else disposition["reason"],
    }, {
        "official_route_result_eligible": terminal and source == "carla_evaluation",
        "official_basis": (
            "official_finished_eligible_checkpoint"
            if terminal and source == "carla_evaluation"
            else "cpu_contract_fixture"
            if source == "cpu_contract_fixture"
            else "evaluator_incomplete"
        ),
        "final_statistics_eligible": False,
        "final_exclusion_reason": "cpu_contract_fixture"
        if source == "cpu_contract_fixture"
        else "smoke_pilot_requires_research_approval",
        "expert_eligible": False,
    }


def coordinate_contract(value):
    require(isinstance(value, dict), "missing coordinate declarations")
    for name, reference in FRAMES.items():
        actual = value.get(name)
        require(
            isinstance(actual, dict)
            and actual.get("axes") == reference["axes"]
            and actual.get("unit") == "m"
            and actual.get("handedness") == reference.get("handedness")
            and actual.get("source")
            and actual.get("origin"),
            "unknown coordinate frame declaration",
        )
    plan = value["tfv6_plan_ego"]
    require(
        "world_transform" in plan
        and plan["world_transform"] is None
        and plan.get("world_transform_missing_reason"),
        "unverified TFv6-to-world transform",
    )


def unreadable_streams(captured):
    inventory = captured.get("files")
    require(
        isinstance(inventory, dict)
        and inventory.keys() <= {f"{name}.jsonl" for name in STREAMS},
        "unsupported producer stream inventory",
    )
    unreadable = {}
    for name, facts in inventory.items():
        require(isinstance(facts, dict), "invalid producer stream entry")
        if facts.get("bytes") is None or facts.get("sha256") is None:
            require(
                captured.get("capture_state") == "partial"
                and facts.get("bytes") is None
                and facts.get("sha256") is None
                and isinstance(facts.get("missing_reason"), str)
                and bool(facts["missing_reason"]),
                "unreadable stream lacks Producer error proof",
            )
            unreadable[name] = facts["missing_reason"]
    return unreadable


def telemetry_status(
    bundle, files, identity, source, selected, refs, final_min_speed_messages=()
):
    wanted = (
        selected["mode"] in ("light", "full")
        or selected["full_reference"]
        or bool(selected.get("video_tiers"))
    )
    manifest = "phase6/manifest.json"
    status = "phase6/status.json"
    streams = {name: f"phase6/{name}.jsonl" in files for name in STREAMS}
    if not wanted:
        require(
            not any(name.startswith("phase6/") for name in files),
            "unrequested telemetry",
        )
        return {
            "state": "not_requested",
            "reason": "baseline_profile",
            "streams": dict.fromkeys(STREAMS, "not_requested"),
        }

    note = read_json(bundle / status)[0] if status in files else {}
    unreadable = {}
    require(
        not note or note.get("state") in ("complete", "partial", "incomplete"),
        "invalid producer capture status",
    )
    if manifest in files:
        captured, _ = read_json(bundle / manifest)
        require(
            captured.get("schema") == SCHEMA
            and captured.get("data_role") == "evaluation_only"
            and captured.get("source_kind") == source
            and all(captured.get(k) == identity[k] for k in IDENTITY)
            and captured.get("capture_state") in ("complete", "partial"),
            "producer provenance or attempt disagrees",
        )
        coordinate_contract(captured.get("coordinate_frames"))
        declared = captured.get("files")
        unreadable = unreadable_streams(captured)
        require(
            set(declared) - unreadable.keys()
            == {f"{n}.jsonl" for n, present in streams.items() if present},
            "producer telemetry inventory mismatch",
        )
        for name, facts in declared.items():
            if name in unreadable:
                continue
            require(
                isinstance(facts, dict)
                and all(
                    facts.get(k) == files[f"phase6/{name}"][k]
                    for k in ("bytes", "sha256")
                ),
                "producer stream bytes or SHA-256 differ",
            )
        finished = (
            captured["capture_state"] == "complete" and note.get("state") == "complete"
        )
        why = (
            "essential_stream_or_status_missing"
            if captured["capture_state"] == "complete"
            else "producer_reported_partial"
        )
    else:
        require(
            note.get("state") != "complete",
            "complete telemetry requires producer manifest",
        )
        finished, why = False, "capture_manifest_missing"
    refs.check_lightweight(final_min_speed_messages if finished else ())
    complete = finished and all(
        refs.counts[n] > 0 for n in ("observations", "predictions", "controls")
    )
    streamed = {
        n: (
            "present"
            if present
            else "no_records"
            if complete and n in ("official_events", "exposures")
            else "missing_error"
        )
        for n, present in streams.items()
    }
    return {
        "state": "complete"
        if complete
        else "partial"
        if any(streams.values()) or note
        else "missing_error",
        "reason": None if complete else why,
        "streams": streamed,
        "records": refs.counts,
        **({"missing_reasons": unreadable} if unreadable else {}),
    }


def event_audit(disposition, telemetry, refs):
    record = disposition.get("official_record")
    if record is None or telemetry["state"] != "complete":
        return {
            "state": "unavailable",
            "reason": "official_record_or_telemetry_incomplete",
        }
    infractions = record.get("infractions")
    require(isinstance(infractions, dict), "official infraction inventory unavailable")
    # Pre-node-observation manifests only held the checkpoint count for this type.
    kinds = {
        kind: label
        for kind, label in INFRACTIONS.items()
        if kind != ROUTE_TIMEOUT_TYPE or refs.route_timeout
    }
    observed = {kind: Counter() for kind in kinds}
    for event in refs.events.values():
        kind = event["event_type"]
        if kind in observed:
            observed[kind][event["message_sha256"]] += 1
    counts = {}
    for kind, label in kinds.items():
        messages = infractions.get(label, [])
        require(
            isinstance(messages, list) and all(isinstance(m, str) for m in messages),
            "invalid official infraction messages",
        )
        expected = Counter(message_sha(message) for message in messages)
        actual = observed[kind]
        counts[label] = {
            "official": len(messages),
            "observed": sum(actual.values()),
            "messages_match": actual == expected,
        }
    identical = all(row["messages_match"] for row in counts.values())
    return {
        "state": "matched" if identical else "review",
        "counts": counts,
        "route_timeout": len(infractions.get("route_timeout", [])),
    }


def contract(bundle, files, source, *, expected_runner_commit=None):
    plan, _ = read_json(bundle / "run.json")
    attempt, _ = read_json(bundle / "attempt.json")
    disposition, _ = read_json(bundle / "outcome.json")
    identity = source_identity(
        plan, attempt, source, expected_runner_commit=expected_runner_commit
    )
    selected = profile(plan)
    official, stats = official_status(
        bundle, files, disposition, identity["route_id"], source
    )
    refs = References(bundle, files, identity)
    original = disposition.get("official_record") or {}
    final_min_speed = (
        original.get("infractions", {}).get("min_speed_infractions", [])
        if disposition["state"] in ("completed", "driving_failed")
        else []
    )
    telemetry = telemetry_status(
        bundle, files, identity, source, selected, refs, final_min_speed
    )
    if refs.terminal_event_without_observation is not None:
        telemetry["terminal_event_without_observation"] = (
            refs.terminal_event_without_observation
        )
    if refs.route_timeout:
        infractions = original.get("infractions")
        timeouts = (
            infractions.get("route_timeout") if isinstance(infractions, dict) else None
        )
        require(
            isinstance(timeouts, list) and ROUTE_TIMEOUT_MESSAGE in timeouts,
            "route timeout observation lacks authoritative checkpoint entry",
        )
        require(
            source == KINDS[1]
            or plan.get("phase6_observer", {}).get("hooks_sha256")
            == sha256(PROBE.with_name("phase6_hooks.py")),
            "archived producer cannot attest a route timeout node observation",
        )
    telemetry["official_event_audit"] = event_audit(disposition, telemetry, refs)
    candidate_producer = None
    if source == KINDS[0] and selected["mode"] == "full":
        capture_sources = plan["phase6_evidence"]["sources"]
        candidate_producer = all(
            capture_sources[name] == sha256(PROBE.with_name(name))
            for name in ("phase6_live.py", "phase6_evidence.py")
        )
    evidence = check_evidence(
        bundle,
        files,
        identity,
        selected,
        refs,
        read_json,
        candidate_producer=candidate_producer,
    )
    return {
        **identity,
        "profile": selected,
        "official": official,
        "telemetry": telemetry,
        "evidence": evidence,
        "statistics": stats,
        **tiers.check_tiers(bundle, files, identity, selected, refs, read_json),
    }


def inspect(bundle, expected_sha, *, allow_fixture=False, expected_runner_commit=None):
    bundle = clean_path(bundle)
    manifest, raw = read_json(bundle / "manifest.json", MANIFEST_LIMIT)
    seal = hashlib.sha256(raw).hexdigest()
    require(seal == digest(expected_sha), "manifest SHA-256 mismatch")
    source = manifest.get("source_kind")
    require(
        source == KINDS[0] or (allow_fixture and source == KINDS[1]),
        "use the synthetic receiver or explicitly allow CPU contract fixtures",
    )
    require(
        manifest.get("schema") == SCHEMA
        and manifest.get("bundle_type") == BUNDLE
        and manifest.get("data_role") == "evaluation_only",
        "unsupported evaluation envelope",
    )
    files = manifest.get("files")
    require(
        isinstance(files, dict)
        and {"run.json", "attempt.json", "outcome.json"} <= files.keys(),
        "missing Run, Attempt or outcome manifest",
    )
    count = inspect_inventory(bundle, files)
    require(
        manifest.get("payload_bytes") == count and count + len(raw) <= PILOT_LIMIT,
        "incorrect total or 2 GiB Pilot budget exceeded",
    )
    derived = contract(
        bundle, files, source, expected_runner_commit=expected_runner_commit
    )
    require(
        set(manifest)
        == set(derived)
        | {
            "schema",
            "bundle_type",
            "source_kind",
            "data_role",
            "payload_bytes",
            "files",
        }
        and all(manifest.get(k) == value for k, value in derived.items()),
        "declared provenance, disposition or eligibility differs from evidence",
    )
    return manifest, count + len(raw)


def copy_to(stage, name, path, role_name):
    out = stage / name
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as stream:
        facts = fingerprint(path, file_cap(name, role_name), stream)
        stream.flush()
        os.fsync(stream.fileno())
    return {"role": role_name, **facts}


def source_files(run, attempt):
    result = {
        "run.json": run / "run.json",
        "attempt.json": attempt / "attempt.json",
        "outcome.json": attempt / "outcome.json",
    }
    disposition, _ = read_json(result["outcome.json"])
    artifact = disposition.get("official_artifact")
    if artifact is not None:
        origin = artifact.get("path", "")
        require(
            isinstance(origin, str)
            and re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}/evaluation/checkpoint_endpoint\.json",
                origin,
            ),
            "unsupported official origin path",
        )
        result[OFFICIAL] = attempt / origin
    for name in {*OBJECTS, *JOURNALS}:
        path = attempt / name
        if name.startswith("phase6/") and (path.exists() or path.is_symlink()):
            result[name] = path
    manifest = result.get("phase6/manifest.json")
    if manifest is not None:
        for name in unreadable_streams(read_json(manifest)[0]):
            result.pop(f"phase6/{name}", None)
    result.update(evidence_sources(attempt, read_json))
    result.update(tiers.tier_sources(attempt, read_json))
    return result


def export_attempt(project, run, attempt, store, *, fixture=False):
    project = clean_path(project)
    run = project_source(project, run)
    attempt = project_source(project, attempt)
    store = project_source(project, store)
    source = KINDS[1] if fixture else KINDS[0]
    if not fixture:
        pilot = project / "CARLA/runs/phase6-w1/worktree/CARLA/runs/phase6-w3-pilot"
        require(
            run.is_relative_to(pilot) and run != pilot,
            "real export requires the registered SIM Pilot Runs tree",
        )
        require(
            store == pilot / "exports",
            "real export requires the registered Pilot export store",
        )
    plan, _ = read_json(run / "run.json")
    metadata, _ = read_json(attempt / "attempt.json")
    identity = source_identity(plan, metadata, source)
    require(
        run.name == identity["evaluation_batch_id"]
        and attempt
        == run / "attempts" / str(identity["route_id"]) / identity["attempt_id"],
        "filesystem Run/Attempt path does not match manifests",
    )
    require(not store.is_relative_to(run), "export store must be separate from the Run")
    sources = source_files(run, attempt)
    # Check declared and actual source sizes before making a staging copy.
    budget = 0
    for name, source_file in sources.items():
        allowed = file_cap(name, role(name))
        with read_file(source_file, allowed) as (_, length):
            budget += length
            require(budget <= PILOT_LIMIT, "2 GiB Pilot budget exceeded before copy")

    def prepare(stage):
        files = {
            name: copy_to(stage, name, path, role(name))
            for name, path in sorted(sources.items())
        }
        manifest = {
            "schema": SCHEMA,
            "bundle_type": BUNDLE,
            "source_kind": source,
            "data_role": "evaluation_only",
            **contract(stage, files, source),
            "payload_bytes": sum(x["bytes"] for x in files.values()),
            "files": files,
        }
        raw = (
            json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False)
            + "\n"
        ).encode()
        write_manifest(stage, raw)
        return hashlib.sha256(raw).hexdigest()

    return publish(store, identity, prepare, budget, allow_fixture=fixture)


def write_manifest(stage, raw):
    require(len(raw) <= MANIFEST_LIMIT, "manifest exceeds its byte cap")
    with (stage / "manifest.json").open("xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def receive(project, bundle, store, expected_sha, *, allow_fixture=False):
    project = clean_path(project)
    bundle = project_source(project, bundle)
    store = project_source(project, store)
    manifest, size = inspect(bundle, expected_sha, allow_fixture=allow_fixture)
    evaluation = project / ".phase6-data-w3-transfer/evaluation-pilot"
    if manifest["source_kind"] == KINDS[0]:
        incoming = project / ".phase6-data-w3-transfer/incoming"
        require(
            bundle.is_relative_to(incoming) and bundle != incoming,
            "DATA source is outside approved incoming",
        )
        require(
            store == evaluation, "DATA live store is outside its evaluation namespace"
        )
    else:
        require(
            not store.is_relative_to(evaluation),
            "CPU fixture cannot enter the live evaluation store",
        )

    def prepare(stage):
        for name, expected in manifest["files"].items():
            require(
                copy_to(stage, name, bundle / name, expected["role"]) == expected,
                f"source changed during receive: {name}",
            )
        _, raw = read_json(bundle / "manifest.json", MANIFEST_LIMIT)
        require(
            hashlib.sha256(raw).hexdigest() == expected_sha,
            "source manifest changed during receive",
        )
        write_manifest(stage, raw)
        return expected_sha

    return publish(store, manifest, prepare, size, allow_fixture=allow_fixture)


def publish(store, identity, prepare, minimum_bytes, *, allow_fixture):
    store = clean_path(store)
    store.mkdir(parents=True, mode=0o700, exist_ok=True)
    lock = os.open(
        store / ".seal.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    with os.fdopen(lock, "rb+") as handle:
        require(stat.S_ISREG(os.fstat(handle.fileno()).st_mode), "invalid seal lock")
        fcntl.flock(handle, fcntl.LOCK_EX)
        sealed = clean_path(store / "sealed")
        sealed.mkdir(mode=0o700, exist_ok=True)
        run = clean_path(sealed / identity["evaluation_run_id"])
        target = clean_path(run / identity["attempt_id"])
        same_id = target.exists()
        used = 0
        if not same_id:
            for prior_run in sealed.iterdir():
                require(clean_path(prior_run).is_dir(), "invalid sealed Run")
                for prior_attempt in prior_run.iterdir():
                    prior, raw = read_json(
                        clean_path(prior_attempt) / "manifest.json", MANIFEST_LIMIT
                    )
                    require(
                        prior.get("bundle_type") == BUNDLE
                        and prior.get("data_role") == "evaluation_only"
                        and (prior.get("evaluation_run_id"), prior.get("attempt_id"))
                        == (prior_run.name, prior_attempt.name),
                        "invalid sealed identity or Pilot accounting namespace",
                    )
                    used += inspect_inventory(
                        prior_attempt, prior["files"], hashes=False
                    ) + len(raw)
            require(
                used + minimum_bytes <= PILOT_LIMIT,
                "2 GiB Pilot aggregate sealed budget exceeded",
            )

        with TemporaryDirectory(prefix=".stage-", dir=store) as staging:
            stage = Path(staging)
            seal = prepare(stage)
            manifest, size = inspect(stage, seal, allow_fixture=allow_fixture)
            if same_id:
                existing, raw = read_json(target / "manifest.json", MANIFEST_LIMIT)
                require(
                    hashlib.sha256(raw).hexdigest() == seal and existing == manifest,
                    "same Run/Attempt ID has a different seal",
                )
                inspect(target, seal, allow_fixture=allow_fixture)
            else:
                require(
                    used + size <= PILOT_LIMIT,
                    "2 GiB Pilot aggregate sealed budget exceeded",
                )
                run.mkdir(mode=0o700, exist_ok=True)
                for folder, _, _ in os.walk(stage, topdown=False):
                    sync_directory(Path(folder))
                stage.rename(target)
                for folder in (run, sealed, store):
                    sync_directory(folder)
    return {
        "path": str(target),
        "manifest_sha256": seal,
        "files": len(manifest["files"]),
        "bytes": size,
        "created": not same_id,
        "source_kind": manifest["source_kind"],
        "profile": manifest["profile"],
        "statistics": manifest["statistics"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    make = sub.add_parser("export")
    make.add_argument("--run", type=Path, required=True)
    make.add_argument("--attempt", type=Path, required=True)
    make.add_argument("--store", type=Path, required=True)
    make.add_argument("--fixture", action="store_true")
    for action in ("verify", "receive"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--bundle", type=Path, required=True)
        cmd.add_argument("--expected-sha256", required=True)
        cmd.add_argument("--allow-fixture", action="store_true")
        if action == "receive":
            cmd.add_argument("--store", type=Path, required=True)
        else:
            cmd.add_argument(
                "--expected-runner-commit",
                help="Independently verified Git commit of this extracted source archive",
            )
    args = parser.parse_args()
    try:
        root = clean_path(args.project_root)
        if args.action == "export":
            result = export_attempt(
                root, args.run, args.attempt, args.store, fixture=args.fixture
            )
        elif args.action == "receive":
            result = receive(
                root,
                args.bundle,
                args.store,
                args.expected_sha256,
                allow_fixture=args.allow_fixture,
            )
        else:
            bundle = project_source(root, args.bundle)
            manifest, size = inspect(
                bundle,
                args.expected_sha256,
                allow_fixture=args.allow_fixture,
                expected_runner_commit=args.expected_runner_commit,
            )
            result = {
                "manifest_sha256": args.expected_sha256,
                "bytes": size,
                **{
                    k: manifest[k]
                    for k in (
                        *IDENTITY,
                        "source_kind",
                        "profile",
                        "official",
                        "telemetry",
                        "evidence",
                        "statistics",
                    )
                },
                **(
                    {"video_tiers": manifest["video_tiers"]}
                    if "video_tiers" in manifest
                    else {}
                ),
            }
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
