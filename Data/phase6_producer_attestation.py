"""Bind a native capture's original Run to an independently pinned Producer."""

from hashlib import sha256
from re import fullmatch

from phase6_frozen_sim import (
    DEV10_COMMIT, PRODUCER_COMMIT, RUNNER_HELPER, TIERS_COMMIT, allowlisted_producer, dev10_plan, frozen_file_digests,
)
from phase6_ingest import digest_text, directory, json_object, require, read_file
from phase6_live import CARLA, TEST
from phase6_sim_export_check import BUNDLE, SCHEMA

LOCK_SCHEMA = "phase6-data-native-capture-lock/v2"
BASELINE = "CARLA/tools/run_carla_baseline.py"
PROBE = "CARLA/tools/probe/"
OBSERVER = {"hooks_sha256": "phase6_hooks.py", "records_sha256": "phase6_records.py"}
EVIDENCE = {"phase6_live.py", "phase6_evidence.py", "phase6_video.py"}
TIERS = {"phase6_tiers.py", "phase6_tier_context.py", "phase6_video.py"}
LEVEL_C = {"phase6_level_c_observer.py", "phase6_level_c_runtime.py"}
LEVEL_C_KEY = "phase6_level_c_observer"
RUNNER_KEY = "phase6_runner"
RUNNER_SCHEMA = "phase6-evaluation-runner/v1"
RUNNER_SOURCES = {"CARLA/tools/phase6_eval.py", RUNNER_HELPER}
DEV10_PROFILE = {"mode": "full", "full_reference": False, "video_tiers": {"route_video": True, "six_camera_evidence": True}}
# Only the independently handed-off first Dev10 plan is admitted through the native capture store.
DEV10_STORE_NAME = "wave4-dev10-first"
# The CPU fixtures carry placeholder source hashes. Their known Run hashes bind their verifier.
FIXTURE_RUNS = {
    "25e99d0f4ae238f0080cd1d87189c2c77daac600ec426fc41e566788b2f2b8d9": PRODUCER_COMMIT,
    "5ffa38c6c80244140ca581e5c1ec7e579afdbfd228ac1073a5a1e33d126627f3": PRODUCER_COMMIT,
    "6b85311bb03e7634d0bfe144c9a41bef2a55cc00f01118a38b2699407ed1fd84": TIERS_COMMIT,
}


def fixture_verifier(seal, explicit=None):
    run_digest = seal.meta["files"]["run.json"]["sha256"]
    known = FIXTURE_RUNS.get(run_digest)
    require(explicit is None or known is None or explicit == known, "CPU fixture verifier does not match its approved Run")
    require(known is not None or explicit is not None, "unrecognized CPU Run requires an explicit frozen fixture verifier")
    return allowlisted_producer(known if explicit is None else explicit)


def run_sources(run, profile):
    require(isinstance(profile, dict), "invalid attested SIM profile")
    mode, full_reference = profile.get("mode"), profile.get("full_reference")
    require(mode in ("baseline", "light", "full") and type(full_reference) is bool, "invalid attested SIM profile")
    tier_profile = profile.get("video_tiers")
    if tier_profile is not None:
        require(isinstance(tier_profile, dict) and tier_profile.keys() == {"route_video", "six_camera_evidence"}
                and all(type(value) is bool for value in tier_profile.values()) and any(tier_profile.values()),
                "invalid attested video tiers profile")
    observer, evidence, tiers = (run.get(key) for key in ("phase6_observer", "phase6_evidence", "phase6_video_tiers"))
    need_evidence = mode == "full" or full_reference
    require((observer is not None) == (mode != "baseline" or full_reference or tier_profile is not None)
            and (evidence is not None) == need_evidence and (tiers is not None) == (tier_profile is not None),
            "Run recording configuration disagrees with the sealed profile")
    if observer is not None:
        require(isinstance(observer, dict) and observer.get("schema") == SCHEMA, "invalid Run observer attestation")
        observer = {key: digest_text(observer.get(key)) for key in OBSERVER}
    if evidence is not None:
        require(isinstance(evidence, dict) and evidence.get("mode") == mode and evidence.get("full_reference") is full_reference,
                "Run evidence mode disagrees with the sealed profile")
        evidence = source_group(evidence, EVIDENCE, "evidence")
    if tiers is not None:
        require(isinstance(tiers, dict) and tiers.get("mode") == mode
                and all(tiers.get(key) is value for key, value in tier_profile.items()), "Run video tiers disagree with the sealed profile")
        tiers = source_group(tiers, TIERS, "video tiers")
    observed = {
        "baseline_sha256": digest_text(run.get("baseline_sha256")),
        "probe_sha256": digest_text(run.get("probe_sha256")),
        "phase6_observer": observer,
        "phase6_evidence": evidence,
        "phase6_video_tiers": tiers,
    }
    if RUNNER_KEY in run:
        runner = run[RUNNER_KEY]
        require(isinstance(runner, dict) and runner.keys() == {"schema", "commit", "sources"}
                and runner["schema"] == RUNNER_SCHEMA, "invalid Run runner attestation")
        commit = runner["commit"]
        require(isinstance(commit, str) and fullmatch(r"[0-9a-f]{40}", commit), "invalid Run runner Git HEAD")
        observed[RUNNER_KEY] = {**runner, "sources": source_group(runner, RUNNER_SOURCES, "runner")}
    if LEVEL_C_KEY in run:
        group = run[LEVEL_C_KEY]
        require(isinstance(group, dict) and group.get("schema") == "phase6-level-c-observation/candidate-v1"
                and group.get("role") == "dev10_first_capture" and profile == DEV10_PROFILE,
                "invalid Dev10 Level C observer role, schema or recording profile")
        planned = dev10_plan()
        require(all(run.get(key) == value for key, value in planned.items()), "Run differs from the pinned first Dev10 plan")
        observed[LEVEL_C_KEY] = source_group(group, LEVEL_C, "Level C")
    return observed


def source_group(group, names, label):
    sources = group.get("sources")
    require(isinstance(sources, dict) and sources.keys() == names, f"invalid Run {label} source inventory")
    return {name: digest_text(value) for name, value in sources.items()}


def attest_current_sources(commit, attested):
    expected = frozen_file_digests(commit)
    require(attested["baseline_sha256"] == expected[BASELINE]
            and attested["probe_sha256"] == expected[PROBE + "sitecustomize.py"],
            "Run baseline or probe differs from the attested SIM Producer")
    observer = attested["phase6_observer"]
    if observer is not None:
        require(all(observer[key] == expected[PROBE + filename] for key, filename in OBSERVER.items()),
                "Run telemetry producer differs from the attested SIM Producer")
    for key in ("phase6_evidence", "phase6_video_tiers", LEVEL_C_KEY):
        sources = attested.get(key)
        if sources is not None:
            require(all(digest == expected.get(PROBE + name) for name, digest in sources.items()),
                    f"Run {key} sources differ from the attested SIM Producer")
    runner = attested.get(RUNNER_KEY)
    require(runner is not None or RUNNER_HELPER not in expected, "Run lacks required runner attestation for this SIM Producer")
    if runner is not None:
        require(runner["commit"] == commit, "Run runner Git HEAD differs from the attested SIM Producer")
        require(RUNNER_SOURCES <= expected.keys(), "frozen SIM Producer archive lacks required runner sources")
        require(all(digest == expected[name] for name, digest in runner["sources"].items()),
                "Run runner sources differ from the attested SIM Producer archive")


def bind_producer(seal, folder, *, lock_path=None, lock_sha=None, fixture_commit=None):
    if seal.meta["source_kind"] == TEST:
        require(lock_path is None and lock_sha is None, "CPU contract capture cannot carry a real Producer lock")
        return fixture_verifier(seal, fixture_commit), None
    require(fixture_commit is None and seal.meta["source_kind"] == CARLA, "invalid actual capture source")
    require(lock_path is not None and lock_sha is not None, "real capture requires an independently attested Producer lock")
    with directory(lock_path.parent) as fd:
        raw = read_file(fd, lock_path.name)
    require(sha256(raw).hexdigest() == digest_text(lock_sha), "native capture Producer lock SHA mismatch")
    lock = json_object(raw)
    commit = allowlisted_producer(lock.get("producer_commit"))
    run_file = seal.meta["files"]["run.json"]
    wanted = {"schema": LOCK_SCHEMA, "producer_commit": commit, "source_kind": CARLA, "bundle_type": BUNDLE,
              "manifest_sha256": seal.digest, "bundle_bytes": seal.size, "run_sha256": run_file["sha256"], **seal.scope}
    require(lock.keys() == wanted.keys() | {"run_sources"} and all(lock[key] == value for key, value in wanted.items())
            and type(lock["bundle_bytes"]) is int and type(lock["route_id"]) is int, "native capture Producer lock does not bind this capture")
    with directory(folder) as fd:
        run_raw = read_file(fd, "run.json", run_file["bytes"])
    require(sha256(run_raw).hexdigest() == run_file["sha256"], "original Run digest differs from the capture seal")
    run = json_object(run_raw)
    require(run.get("run_id") == seal.scope["evaluation_batch_id"] and run.get("data_role") == "evaluation_only"
            and "source_kind" not in run and "fixture_provenance" not in run, "original Run provenance or Batch disagrees")
    profile = seal.meta["profile"]
    require(isinstance(profile, dict) and ("video_tiers" in profile) == ("video_tiers" in seal.meta), "inconsistent sealed video tiers profile")
    observed = run_sources(run, profile)
    require((commit == DEV10_COMMIT) == (LEVEL_C_KEY in observed),
            "Dev10 Producer and Level C role disagree")
    if commit == DEV10_COMMIT:
        require(seal.scope["route_id"] in run["route_ids"], "Route is outside the pinned Dev10 plan")
    require(lock["run_sources"] == observed, "original Run sources differ from its Producer lock")
    attest_current_sources(commit, observed)
    return commit, raw
