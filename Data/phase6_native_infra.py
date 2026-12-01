"""Seal authenticated native SIM infrastructure-error Attempts for verification."""

import argparse
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from phase6_ingest import Conflict, INCOMING, STREAMS, digest_text, directory, identifier, integer, json_object, read_file, require, sync_directory
from phase6_live import (
    CARLA, COMMIT, LIVE_ROOT, PILOT_BUDGET, SCOPE, checked_tree, file_identity, snapshot, verified_artifact, write_json,
)
from phase6_sim_export_check import BUNDLE, MANIFEST, parse_manifest

NATIVE_ROOT = LIVE_ROOT / "native-infra"
LOCK = "producer-lock.json"
LOCK_SCHEMA = "phase6-data-native-infra-lock/v1"
BUNDLE_DIR = "bundle"
FLAGS = ("expert_eligible", "final_statistics_eligible", "official_route_result_eligible")
INFRASTRUCTURE_ERROR = "infrastructure_error"


@dataclass(frozen=True)
class NativeSeal:
    meta: dict
    raw: bytes
    digest: str

    @property
    def scope(self):
        return {key: self.meta[key] for key in SCOPE}

    @property
    def size(self):
        return len(self.raw) + self.meta["payload_bytes"]

    @property
    def files(self):
        return {**self.meta["files"], MANIFEST: {"role": "sim_seal_manifest", "bytes": len(self.raw), "sha256": self.digest}}


def seal_from(folder, expected=None):
    with directory(folder) as fd:
        raw = read_file(fd, MANIFEST)
    actual = sha256(raw).hexdigest()
    if expected is not None and digest_text(expected) != actual:
        raise Conflict("native SIM seal mismatch")
    meta = parse_manifest(raw, actual)
    require(meta.get("source_kind") == CARLA and meta["files"].keys() == {"run.json", "attempt.json", "outcome.json"},
            "only native CARLA infrastructure-error Attempts with absent capture are supported here")
    require(meta.get("profile") == {"mode": "light", "full_reference": False}, "native infrastructure profile mismatch")
    official, telemetry, evidence, statistics = (meta[key] for key in ("official", "telemetry", "evidence", "statistics"))
    required_official = official.get("state") == "missing_error" and bool(official.get("reason"))
    audit, counts, streams = (telemetry[key] for key in ("official_event_audit", "records", "streams"))
    required_telemetry = (
        telemetry.get("state") == "missing_error" and bool(telemetry.get("reason"))
        and audit.get("state") == "unavailable" and bool(audit.get("reason"))
        and counts.keys() == streams.keys() == set(STREAMS)
        and all(type(counts[key]) is int and counts[key] == 0 and streams[key] == "missing_error" for key in STREAMS)
    )
    require(required_official and required_telemetry, "native absent official result or telemetry disposition mismatch")
    require(evidence == {"state": "not_requested", "clip_media": "not_requested", "full_reference": "not_requested",
                         "reason": "mode_has_no_media"}, "native evidence is not the sealed no-media disposition")
    require(statistics == {**dict.fromkeys(FLAGS, False), "official_basis": "evaluator_incomplete",
                           "final_exclusion_reason": "smoke_pilot_requires_research_approval"}
            and all(statistics[key] is False for key in FLAGS), "native infrastructure Attempt cannot enter research or Expert")
    return NativeSeal(meta, raw, actual)


def read_lock(path, expected, seal):
    with directory(path.parent) as fd:
        raw = read_file(fd, path.name)
    require(sha256(raw).hexdigest() == digest_text(expected), "native Producer lock SHA-256 mismatch")
    lock = json_object(raw)
    required = {"schema": LOCK_SCHEMA, "source_kind": CARLA, "bundle_type": BUNDLE, "manifest_sha256": seal.digest,
                "bundle_bytes": seal.size, **seal.scope}
    require(lock.keys() == required.keys() | {"producer_commit", "reported_failure"}
            and all(lock.get(key) == value for key, value in required.items())
            and isinstance(lock["producer_commit"], str) and COMMIT.fullmatch(lock["producer_commit"]),
            "native Producer lock does not bind this seal, Run, Attempt and Route")
    failure = lock["reported_failure"]
    require(isinstance(failure, dict) and failure.keys() == {"source", "component", "timeout_seconds", "reason"}
            and failure["source"] == "manager_handoff" and all(isinstance(failure[key], str) and failure[key].strip()
                                                              for key in ("component", "reason"))
            and integer(failure["timeout_seconds"]) and failure["timeout_seconds"] > 0,
            "invalid independently reported infrastructure failure")
    return lock, raw


def verify_documents(folder, seal):
    with directory(folder) as fd:
        run, attempt, outcome = (json_object(read_file(fd, name)) for name in ("run.json", "attempt.json", "outcome.json"))
    batch, route = seal.scope["evaluation_batch_id"], seal.scope["route_id"]
    attempt_scope = {key: attempt.get(key) for key in SCOPE[:-1]} | {"route_id": attempt.get("route")}
    require(run.get("schema") == "phase6-sim-wave1/1" and run.get("set") == "set_a"
            and run.get("data_role") == "evaluation_only" and run.get("source_kind", CARLA) == CARLA
            and run.get("run_id") == attempt.get("run_id") == batch and attempt_scope == seal.scope,
            "native Run or Attempt document does not match the seal")
    require(run["route_ids"] == [row["route"] for row in run["routes"]] and route in run["route_ids"],
            "native Route is missing or differs from the original Run order")
    digest_text(run.get("manifest_sha256"))
    model = run["model"]
    for key in ("checkpoint_sha256", "config_sha256"):
        digest_text(model.get(key))
    require(set(outcome) == {"state", "launcher_exit_code", "recorded_at", "official_artifact", "official_record", "reason"}
            and outcome["state"] == INFRASTRUCTURE_ERROR and type(outcome["launcher_exit_code"]) is int
            and outcome["launcher_exit_code"] != 0 and outcome["official_artifact"] is None and outcome["official_record"] is None
            and outcome["reason"] == seal.meta["official"]["reason"], "native outcome is not the sealed infrastructure error")
    return run, outcome


class NativeInfraStore:
    def __init__(self, root):
        self.root = Path(root).absolute()
        require(self.root.is_relative_to(NATIVE_ROOT) and self.root != NATIVE_ROOT, "native storage outside isolated infrastructure root")
        self.batch_id = identifier(self.root.name)
        with directory(self.root):
            pass

    def locate(self, run, attempt):
        return self.root / "sealed" / identifier(run) / identifier(attempt)

    def read(self, run, attempt, expected=None):
        target = self.locate(run, attempt)
        folder = target / BUNDLE_DIR
        seal = seal_from(folder, expected)
        require((seal.scope["evaluation_run_id"], seal.scope["attempt_id"], seal.scope["evaluation_batch_id"])
                == (run, attempt, self.batch_id), "native Attempt path identity mismatch")
        checked_tree(folder, seal.meta["files"], manifest_name=MANIFEST)
        with directory(target) as fd:
            receipt = json_object(read_file(fd, "data-receipt.json"))
        lock, _ = read_lock(target / LOCK, receipt["producer_lock_sha256"], seal)
        for name in seal.files:
            verified_artifact(folder, receipt, name)
        run_doc, outcome = verify_documents(folder, seal)
        require(receipt == build_receipt(seal, lock, receipt["producer_lock_sha256"], folder, run_doc, outcome),
                "native DATA receipt differs from the verified original")
        return seal, receipt, folder

    def batch(self, batch):
        require(batch == self.batch_id, "unknown native evaluation batch")
        sealed = self.root / "sealed"
        results = [self.read(run, attempt)[1] for run, attempt in stored_ids(sealed)]
        if results:
            digest = results[0]["run_sha256"]
            require(all(item["run_sha256"] == digest for item in results), "native batch Run manifests differ")
            routes = results[0]["planned_routes"]
        else:
            routes = []
        received_routes = {item["route_id"] for item in results}
        state = "infrastructure_error" if routes and received_routes == set(routes) else "partial_receipt" if results else "not_received"
        return {"evaluation_batch_id": batch, "data_role": "evaluation_only", "batch_state": state,
                "planned_routes": routes, "received_attempts": len(results), "infrastructure_errors": len(results),
                "record_scope": "verification_only", "statistics_eligible": False, "public_result_eligible": False,
                "expert_eligible": False, "attempts": sorted(results, key=lambda item: routes.index(item["route_id"]))}

    def ingest(self, source, expected, lock_path, lock_sha):
        source, lock_path = Path(source).absolute(), Path(lock_path).absolute()
        require(source != INCOMING and source.is_relative_to(INCOMING), "native source outside approved incoming root")
        require(not lock_path.is_relative_to(source), "native Producer lock must be outside the original seal")
        with directory(INCOMING) as fd:
            require(os.fstat(fd).st_uid == os.geteuid(), "approved incoming root is owned by a different user")
        seal = seal_from(source, digest_text(expected))
        lock, lock_raw = read_lock(lock_path, lock_sha, seal)
        require(seal.scope["evaluation_batch_id"] == self.batch_id, "native batch does not match isolated storage")
        checked_tree(source, seal.meta["files"], manifest_name=MANIFEST)
        target = self.locate(seal.scope["evaluation_run_id"], seal.scope["attempt_id"])
        with directory(self.root) as fd:
            lock_fd = os.open(".seal.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
            with os.fdopen(lock_fd, "r+b") as store_lock:
                require(stat.S_ISREG(os.fstat(store_lock.fileno()).st_mode), "invalid native store lock")
                fcntl.flock(store_lock, fcntl.LOCK_EX)
                return self._publish(source, target, seal, lock, lock_raw, lock_sha)

    def _publish(self, source, target, seal, lock, lock_raw, lock_sha):
        if target.exists() or target.is_symlink():
            _, receipt, _ = self.read(*target.parts[-2:], expected=seal.digest)
            require(receipt["producer_lock_sha256"] == lock_sha, "native Attempt has a different Producer lock")
            snapshot(seal.files, source)
            return receipt, False
        sealed = self.root / "sealed"
        previous = self.batch(self.batch_id)["attempts"]
        require(not previous or previous[0]["run_sha256"] == seal.meta["files"]["run.json"]["sha256"],
                "new native Attempt disagrees with the batch Run manifest")
        require(sum(item["bundle_bytes"] for item in previous) + seal.size <= PILOT_BUDGET,
                "cumulative native Pilot byte budget exceeded")
        with TemporaryDirectory(prefix=".intake-", dir=self.root) as scratch:
            entry = Path(scratch) / "entry"
            folder = entry / BUNDLE_DIR
            folder.mkdir(mode=0o700, parents=True)
            snapshot(seal.files, source, folder)
            run_doc, outcome = verify_documents(folder, seal)
            receipt = build_receipt(seal, lock, lock_sha, folder, run_doc, outcome)
            write_json(entry / LOCK, lock_raw)
            write_json(entry / "data-receipt.json", (json.dumps(receipt, indent=2) + "\n").encode())
            sync_directory(folder)
            sync_directory(entry)
            for dest in (sealed, target.parent):
                dest.mkdir(mode=0o700, exist_ok=True)
                with directory(dest):
                    pass
            entry.rename(target)
            for dest in (target.parent, sealed, self.root):
                sync_directory(dest)
        return receipt, True


def stored_ids(sealed):
    if sealed.exists() or sealed.is_symlink():
        with directory(sealed) as fd:
            for run in sorted(os.listdir(fd)):
                with directory(sealed / identifier(run)) as attempts:
                    for attempt in sorted(os.listdir(attempts)):
                        yield run, identifier(attempt)


def build_receipt(seal, lock, lock_sha, folder, run, outcome):
    return {
        **seal.scope, "manifest_sha256": seal.digest, "bundle_bytes": seal.size, "bundle_type": BUNDLE, "source_kind": CARLA,
        "data_role": "evaluation_only", "record_scope": "verification_only", "producer_commit": lock["producer_commit"],
        "producer_lock_sha256": lock_sha, "reported_failure": lock["reported_failure"], "outcome": outcome,
        "execution_state": outcome["state"], "official": seal.meta["official"], "telemetry": seal.meta["telemetry"],
        "evidence": seal.meta["evidence"], "statistics": seal.meta["statistics"], "statistics_eligible": False,
        "expert_eligible": False, "public_result_eligible": False, "evaluation_set": run["set"], "planned_routes": run["route_ids"],
        "run_sha256": seal.meta["files"]["run.json"]["sha256"], "protocol_manifest_sha256": run["manifest_sha256"],
        "model": run["model"], "file_identity": {key: file_identity(folder / key) for key in seal.files},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("store", type=Path)
    parser.add_argument("expected_sha256")
    parser.add_argument("--producer-lock", type=Path, required=True)
    parser.add_argument("--producer-lock-sha256", required=True)
    args = parser.parse_args()
    try:
        receipt, created = NativeInfraStore(args.store).ingest(args.source, args.expected_sha256, args.producer_lock,
                                                               args.producer_lock_sha256)
        print(json.dumps({**{key: value for key, value in receipt.items() if key != "file_identity"}, "created": created}, indent=2))
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(1, f"Native infrastructure intake failed: {error}\n")


if __name__ == "__main__":
    main()
