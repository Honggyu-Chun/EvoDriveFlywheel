"""Recompute a received diagnostic report with the pinned SIM verifier, read-only."""

import argparse
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory

from phase6_frozen_sim import (
    DIAGNOSTIC_ARCHIVE, DIAGNOSTIC_ARCHIVE_SHA, DIAGNOSTIC_ARCHIVE_SIZE, DIAGNOSTIC_REFERENCE, DIAGNOSTIC_VERIFIER_COMMIT,
    STOP_COMMIT, frozen_file_digests, verifier_tools,
)
from phase6_ingest import INCOMING, PROJECT_ROOT, TRANSFER_ROOT, digest_text, directory, integer, json_object, require, row_id
from phase6_live import CARLA, TEST, safe_parts, snapshot, verified_artifact, write_json
from phase6_native_capture import NativeCaptureStore
from phase6_native_diagnostics import (
    KNOWN, OFFICIAL, OFFICIAL_EVENTS, REPORTED_CASE_DIR, SCHEMA, read_diagnostic, sealed_bytes, validate_findings,
)

PROOF = "diagnostic-verifier-proof.json"
PROOF_SHA = "6b679d9f61d79446cd37b661548ad14c3ed931c4629a0aef7ba941466a10bff5"
CONTRACT = "38_PHASE6_SIM_DIAGNOSTIC_NATIVE_INPUT.md"
CARLA_SCHEMA = "phase6-diagnostic-rules/carla-v1"
RUNTIME = TRANSFER_ROOT / "runtime/tmp"


def verifier_provenance():
    proof = json_object(sealed_bytes(DIAGNOSTIC_REFERENCE, PROOF, PROOF_SHA))
    files = frozen_file_digests(DIAGNOSTIC_VERIFIER_COMMIT)
    previous = frozen_file_digests(STOP_COMMIT)
    require(proof["source_commit"] == DIAGNOSTIC_VERIFIER_COMMIT and proof["runtime_source_reference"] == STOP_COMMIT
            and proof["archive"] == {"name": DIAGNOSTIC_ARCHIVE.name, "bytes": DIAGNOSTIC_ARCHIVE_SIZE, "sha256": DIAGNOSTIC_ARCHIVE_SHA}
            and proof["git_blobs"] == files and proof["unchanged_runtime_reference_files"] == len(previous)
            and all(files.get(path) == digest for path, digest in previous.items()),
            "diagnostic verifier transfer proof or capture compatibility differs")
    sealed_bytes(DIAGNOSTIC_REFERENCE, CONTRACT, files[f"docs/{CONTRACT}"])
    approved = (PROJECT_ROOT / "TFv6/.venv/bin/python").resolve(strict=True)
    interpreter = Path(sys.executable).absolute()
    require(approved.is_relative_to(PROJECT_ROOT) and interpreter.is_relative_to(PROJECT_ROOT)
            and interpreter.resolve(strict=True) == approved,
            "diagnostic verifier requires the project DATA Python runtime")
    return {"commit": DIAGNOSTIC_VERIFIER_COMMIT, "archive_sha256": DIAGNOSTIC_ARCHIVE_SHA,
            "git_files_verified": len(files), "unchanged_capture_files": len(previous),
            "python": platform.python_version(), "python_executable": str(interpreter), "pyav": version("av")}


def frozen_report(project, bundle, manifest_sha, event, frame, report, report_sha, *, cpu_case=None):
    """Use --verify-report only. The child compares both the expected hash and computed bytes."""
    project, bundle, report = (Path(path).absolute() for path in (project, bundle, report))
    digest_text(manifest_sha)
    digest_text(report_sha)
    row_id(event)
    require(integer(frame) and frame < 2**63, "invalid diagnostic World Frame")
    paths = [bundle, report]
    if cpu_case is not None:
        case_path, case_sha = cpu_case
        case_path = Path(case_path).absolute()
        digest_text(case_sha)
        paths.append(case_path)
    require(all(path.is_relative_to(project) for path in paths) and not report.is_relative_to(bundle),
            "diagnostic verification inputs must stay in the approved project and outside the seal")
    with directory(project), directory(bundle):
        for path in paths[1:]:
            with directory(path.parent):
                pass
            require(path.resolve(strict=True) == path, "diagnostic input is a symlink or ambiguous path")
    provenance = verifier_provenance()
    with verifier_tools(RUNTIME, DIAGNOSTIC_VERIFIER_COMMIT) as sources:
        args = [
            sys.executable, "-B", "-E", "-s", str(sources / "CARLA/tools/phase6_diagnose.py"),
            "--project", str(project), "--bundle", str(bundle), "--manifest-sha256", manifest_sha,
            "--event-id", event, "--world-frame", str(frame), "--verify-report", str(report), "--report-sha256", report_sha,
        ]
        if cpu_case is not None:
            args += ["--allow-fixture", "--cpu-case", str(case_path), "--cpu-case-sha256", case_sha]
        local = str(sources)
        runtime_env = {**os.environ, "TMPDIR": local, "TMP": local, "TEMP": local, "XDG_CACHE_HOME": local,
                       "XDG_CONFIG_HOME": local, "CUDA_VISIBLE_DEVICES": ""}
        result = subprocess.run(args, cwd=sources, env=runtime_env, capture_output=True, check=False, timeout=240)
        message = result.stderr.decode(errors="replace").strip().splitlines()
        require(result.returncode == 0, "frozen diagnostic verifier rejected report: "
                + (message[-1] if message else f"exit {result.returncode}"))
    verified = json_object(result.stdout)
    expected_source, expected_schema = (TEST, SCHEMA) if cpu_case is not None else (CARLA, CARLA_SCHEMA)
    require(all(verified.get(key) == value for key, value in {
        "status": "VERIFIED", "source_kind": expected_source, "schema": expected_schema, "input_manifest_sha256": manifest_sha,
        "report_sha256": report_sha, "event_id": event, "world_frame": frame,
    }.items()), "frozen verification result differs from the requested diagnostic identity")
    return {**verified, "byte_equivalent": True, "verifier": provenance}


def verify_cpu(store, run, attempt, case_name):
    require(store.kind == TEST and case_name in KNOWN, "diagnostic CPU verification requires a known isolated CPU pair")
    manifest_sha, case_sha, report_sha = KNOWN[case_name]
    seal, _, original = store.read(run, attempt, manifest_sha)
    diagnostic = read_diagnostic(store, seal, original)
    require(diagnostic is not None and diagnostic.case_name == case_name, "approved CPU diagnosis pair is unavailable")
    doc = diagnostic.document
    with directory(RUNTIME), TemporaryDirectory(dir=RUNTIME, prefix="diagnostic-byte-compare-") as work:
        project = Path(work)
        bundle = project / "sealed-input"
        bundle.mkdir(mode=0o700)
        snapshot(seal.files, original, bundle)
        report = project / "diagnosis.json"
        write_json(report, diagnostic.raw)
        # The report contains the case's project-relative source label. Reproduce those bytes locally.
        relative = f"{REPORTED_CASE_DIR}/case-{case_name}/case.json"
        case = project.joinpath(*safe_parts(relative))
        case.parent.mkdir(mode=0o700, parents=True)
        write_json(case, diagnostic.case_raw)
        verified = frozen_report(project, bundle, seal.digest, doc["event_id"], doc["requested_world_frame"], report, report_sha,
                                 cpu_case=(case, case_sha))
    check_scope(verified, seal)
    return {**verified, "case_name": case_name, "case_sha256": case_sha, "report_bytes": len(diagnostic.raw)}


def check_scope(verified, seal):
    require(all(verified.get(key) == value for key, value in seal.scope.items()), "recalculation changed the sealed Attempt identity")


def require_actual_capture(seal, receipt):
    require(seal.meta["source_kind"] == CARLA and receipt.get("source_kind") == CARLA, "actual diagnosis requires CARLA provenance")
    require(receipt.get("execution_state") in ("completed", "driving_failed") and OFFICIAL in seal.meta["files"]
            and seal.meta["official"].get("state") == "present"
            and seal.meta["statistics"].get("official_route_result_eligible") is True,
            "incomplete or infrastructure-only Attempt is excluded from diagnosis")
    require("index_identity" in receipt and receipt.get("producer_lock_sha256") is not None
            and OFFICIAL_EVENTS in seal.meta["files"], "actual diagnosis requires a verified native capture with Producer v2 and Event evidence")


def check_actual_report(doc, seal, event, frame):
    require(all(doc.get(key) == value for key, value in seal.scope.items())
            and doc.get("input_manifest_sha256") == seal.digest and doc.get("event_id") == event
            and type(doc.get("requested_world_frame")) is int and doc["requested_world_frame"] == frame,
            "actual diagnostic report has a different seal, Event or World Frame")
    derivation = doc.get("derivation") or {}
    require(doc.get("schema") == CARLA_SCHEMA and doc.get("source_kind") == CARLA and doc.get("data_role") == "evaluation_only"
            and "case_sha256" in doc and doc["case_sha256"] is None
            and derivation == {"kind": "evaluation_only_event_diagnosis", "input_bundle_type": seal.meta["bundle_type"],
                               "input_bundle_schema": seal.meta["schema"], "final_statistics_eligible": False,
                               "expert_eligible": False},
            "actual diagnosis cannot use CPU inputs or confer statistics or Expert eligibility")
    validate_findings(doc)


def verify_actual(store, run, attempt, seal_sha, event, frame, report, report_sha):
    require(store.kind == CARLA, "actual diagnostic verification requires the isolated native CARLA store")
    seal, receipt, original = store.read(run, attempt, digest_text(seal_sha))
    # NativeCaptureStore.read revalidates the independently attested Producer v2 against the original Run.
    require_actual_capture(seal, receipt)
    require(store.query(original, receipt, "event_exists", row_id(event)), "Event ID absent from the sealed native journal")
    report = Path(report).absolute()
    require(report.is_relative_to(INCOMING) and report != INCOMING,
            "actual diagnostic report must be provided through the approved incoming directory")
    raw = sealed_bytes(report.parent, report.name, report_sha)
    doc = json_object(raw)
    check_actual_report(doc, seal, event, frame)
    for name in (OFFICIAL, "outcome.json", OFFICIAL_EVENTS):
        verified_artifact(original, receipt, name)
    with directory(RUNTIME), TemporaryDirectory(dir=RUNTIME, prefix="diagnostic-native-reverify-") as work:
        copy = Path(work) / "received-report.json"
        write_json(copy, raw)
        verified = frozen_report(PROJECT_ROOT, original, seal.digest, event, frame, copy, report_sha)
    check_scope(verified, seal)
    return {**verified, "producer_commit": receipt["producer_commit"],
            "producer_lock_sha256": receipt["producer_lock_sha256"], "report_bytes": len(raw)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    cpu = sub.add_parser("cpu")
    cpu.add_argument("case", choices=tuple(KNOWN))
    actual = sub.add_parser("carla")
    for command in (cpu, actual):
        command.add_argument("store", type=Path)
        command.add_argument("--run", required=True)
        command.add_argument("--attempt", required=True)
    actual.add_argument("--manifest-sha256", required=True)
    actual.add_argument("--event-id", required=True)
    actual.add_argument("--world-frame", type=int, required=True)
    actual.add_argument("--report", type=Path, required=True)
    actual.add_argument("--report-sha256", required=True)
    args = parser.parse_args()
    try:
        store = NativeCaptureStore(args.store)
        result = (verify_cpu(store, args.run, args.attempt, args.case) if args.mode == "cpu" else
                  verify_actual(store, args.run, args.attempt, args.manifest_sha256, args.event_id, args.world_frame,
                                args.report, args.report_sha256))
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Diagnostic re-verification rejected: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
