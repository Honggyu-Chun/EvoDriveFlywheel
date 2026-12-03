"""Receive sealed native captures into isolated DATA verification storage."""

import argparse
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

from phase6_capture_index import (
    INDEX, event_exists, index_capture, page_size, readable_index, read_camera_clips, read_camera_pack,
    read_event, read_events, read_frame, read_timeline, read_videos,
)
from phase6_dev10_registration import RECEIPT_FIELDS, registered_dev10
from phase6_frozen_sim import DEV10_COMMIT, SOURCES, offline_capture_verifier, verify_capture
from phase6_ingest import Conflict, INCOMING, TRANSFER_ROOT, digest_text, directory, identifier, json_object, read_file, require, sync_directory
from phase6_live import (
    CARLA, LIVE_ROOT, PILOT_BUDGET, TEST, checked_tree, file_identity, snapshot, source_file, verified_artifact, write_json,
)
from phase6_native_infra import BUNDLE_DIR, NativeSeal, stored_ids
from phase6_producer_attestation import DEV10_STORE_NAME, bind_producer, fixture_verifier
from phase6_route_timeout import EVENT_ID as TIMEOUT_ID, checkpoint_record, observed_node
from phase6_sim_export_check import BUNDLE, MANIFEST, MANIFEST_LIMIT, parse_manifest, rows
from phase6_timeseries import EXPOSURES, read_series
from phase6_trigger_lifecycle import INCONSISTENT, JOURNAL_LIMIT_MIB, SIGNALS, invalid_risk_lifecycles

CAPTURE_ROOT = LIVE_ROOT / "native-capture"
RECEIPT = "data-capture-receipt.json"
LOCK = "producer-lock.json"
DEV10_STORE = CAPTURE_ROOT / "carla" / DEV10_STORE_NAME
MODES = {"cpu": TEST, "carla": CARLA}
ROLE_CAPS = {
    "telemetry": 64, "journals": JOURNAL_LIMIT_MIB, "event_clip_jpeg": 64, "event_clip_video": 64,
    "full_reference_jpeg": 256, "full_reference_video": 256,
    "video_tiers_journal": 16, "route_overview_jpeg": 48, "route_overview_video": 48, "six_camera_event_pack": 256,
}
TIER_FILE_CAPS = {"route_overview_jpeg": 48 * 1024, "six_camera_event_pack": 2 * 1024**2}



def enforce_role_budget(files):
    totals = dict.fromkeys(ROLE_CAPS, 0)
    for path, entry in files.items():
        role = entry["role"]
        if role in TIER_FILE_CAPS:
            require(entry["bytes"] <= TIER_FILE_CAPS[role], f"native {role} per-file cap exceeded")
        elif role.endswith("_jpeg"):
            require(entry["bytes"] <= 64 * 1024, "native JPEG per-file cap exceeded")
        if role.endswith("_jsonl"):
            role = "telemetry"
        elif path.endswith(".jsonl"):
            role = "video_tiers_journal" if path.startswith("phase6-tiers/") else "journals"
        if role in ROLE_CAPS:
            totals[role] += entry["bytes"]
            require(totals[role] <= ROLE_CAPS[role] * 1024**2, f"native {role} size cap exceeded")


def read_capture_seal(folder, expected):
    with directory(folder) as fd, source_file(fd, MANIFEST) as (stream, info):
        require(info.st_size <= MANIFEST_LIMIT, "oversized native capture seal")
        raw = stream.read(MANIFEST_LIMIT + 1)
    digest = sha256(raw).hexdigest()
    if expected is not None and digest_text(expected) != digest:
        raise Conflict("native capture seal mismatch")
    meta = parse_manifest(raw, digest)
    enforce_role_budget(meta["files"])
    require(meta.get("source_kind") in MODES.values(), "unsupported native capture provenance")
    require(len(meta["files"]) <= 70_000, "native inventory too large")
    return NativeSeal(meta, raw, digest)


def validate_frozen_result(seal, result):
    keys = ("source_kind", "profile", "official", "telemetry", "evidence", "statistics", *seal.scope)
    require(("video_tiers" in result) == ("video_tiers" in seal.meta)
            and result.get("video_tiers") == seal.meta.get("video_tiers"), "frozen SIM tiers disposition differs")
    require(result.get("manifest_sha256") == seal.digest and result.get("bytes") == seal.size
            and all(result.get(key) == seal.meta[key] for key in keys), "frozen SIM result differs from supplied seal")
    require(result["statistics"]["expert_eligible"] is False and result["statistics"]["final_statistics_eligible"] is False
            and (seal.meta["source_kind"] == CARLA or result["statistics"]["official_route_result_eligible"] is False),
            "unapproved capture eligibility")


def capture_receipt(seal, folder, index, producer, lock_sha, offline_verifier):
    with directory(folder) as fd:
        run, outcome = (json_object(read_file(fd, name)) for name in ("run.json", "outcome.json"))
    return {
        **seal.scope, "manifest_sha256": seal.digest, "bundle_type": BUNDLE, "bundle_bytes": seal.size,
        "data_role": "evaluation_only", **{key: seal.meta[key] for key in ("source_kind", "profile", "official", "telemetry", "evidence", "statistics")},
        "producer_commit": producer, "verifier_archive_sha256": SOURCES[producer][2], "producer_lock_sha256": lock_sha,
        **({"offline_verifier": offline_verifier} if offline_verifier is not None else {}),
        **dev10_scope(seal, producer),
        "record_scope": "verification_only", "statistics_eligible": False, "public_result_eligible": False, "expert_eligible": False,
        "outcome": outcome, "execution_state": outcome["state"], "evaluation_set": run["set"], "model": run["model"],
        "planned_routes": run["route_ids"], "protocol_manifest_sha256": run["manifest_sha256"],
        "file_identity": {name: file_identity(folder / name) for name in seal.files},
        "index_identity": file_identity(index),
        **({"video_tiers": seal.meta["video_tiers"]} if "video_tiers" in seal.meta else {}),
    }


def dev10_scope(seal, producer):
    return registered_dev10(seal) if producer == DEV10_COMMIT else {}


def require_storage_scope(root, seal, producer):
    require((root == DEV10_STORE) == (producer == DEV10_COMMIT),
            "official first Dev10 capture requires its dedicated store and Producer")
    if producer == DEV10_COMMIT:
        require(re.fullmatch(r"000001-[0-9a-f]{32}", seal.scope["attempt_id"]),
                "official first Dev10 store accepts only real first Attempt identities")


def check_dev10_batch(existing, seal):
    batch = seal.scope["evaluation_batch_id"]
    run_sha = seal.files["run.json"]["sha256"]
    require(all(row["evaluation_batch_id"] == batch and row["run_sha256"] == run_sha for row in existing),
            "official first Dev10 captures must share a single original Batch Run")
    require(all(row["route_id"] != seal.scope["route_id"] for row in existing),
            "official first Dev10 route already has a different physical Attempt")


class NativeCaptureStore:
    def __init__(self, root):
        self.root = Path(root).absolute()
        require(self.root.is_relative_to(CAPTURE_ROOT), "native capture storage outside approved area")
        relative = self.root.relative_to(CAPTURE_ROOT).parts
        require(len(relative) == 2 and relative[0] in MODES, "capture storage must be in a separated cpu or carla store")
        identifier(relative[1])
        self.kind = MODES[relative[0]]
        with directory(self.root):
            pass

    def locate(self, run, attempt):
        return self.root / "sealed" / identifier(run) / identifier(attempt)

    def read(self, run, attempt, expected=None):
        target = self.locate(run, attempt)
        folder = target / BUNDLE_DIR
        seal = read_capture_seal(folder, expected)
        require((seal.meta["evaluation_run_id"], seal.meta["attempt_id"], seal.meta["source_kind"]) == (run, attempt, self.kind),
                "native capture path or source mismatch")
        with directory(target) as fd, source_file(fd, RECEIPT) as (stream, info):
            require(info.st_size <= MANIFEST_LIMIT, "oversized native capture receipt")
            receipt = json_object(stream.read(MANIFEST_LIMIT + 1))
        require(all(receipt[key] == value for key, value in seal.scope.items()) and receipt["manifest_sha256"] == seal.digest
                and receipt["bundle_bytes"] == seal.size and receipt["source_kind"] == self.kind
                and receipt.get("video_tiers") == seal.meta.get("video_tiers")
                and receipt["record_scope"] == "verification_only" and receipt["data_role"] == "evaluation_only"
                and all(receipt[key] == seal.meta[key] for key in ("profile", "official", "telemetry", "evidence", "statistics"))
                and all(receipt[key] is False for key in ("expert_eligible", "public_result_eligible", "statistics_eligible")),
                "native capture receipt integrity error")
        lock_sha = receipt["producer_lock_sha256"]
        if self.kind == CARLA:
            producer, _ = bind_producer(seal, folder, lock_path=target / LOCK, lock_sha=lock_sha)
        else:
            require(lock_sha is None, "unexpected fixture Producer lock")
            producer = fixture_verifier(seal, receipt["producer_commit"])
        require_storage_scope(self.root, seal, producer)
        require(receipt["producer_commit"] == producer and receipt["verifier_archive_sha256"] == SOURCES[producer][2],
                "native capture receipt Producer disagrees")
        require(receipt.get("offline_verifier") == offline_capture_verifier(seal.digest, producer, fixture=self.kind == TEST),
                "native capture receipt offline verifier disagrees")
        require({key: receipt[key] for key in RECEIPT_FIELDS if key in receipt} == dev10_scope(seal, producer),
                "native capture receipt cohort or Run SHA disagrees")
        return seal, receipt, folder

    def ingest(self, source, expected, *, lock_path=None, lock_sha=None, fixture_commit=None):
        source = Path(source).absolute()
        require(source.is_relative_to(TRANSFER_ROOT) and not source.is_relative_to(CAPTURE_ROOT)
                and (self.kind == TEST or source.is_relative_to(INCOMING)), "native capture outside isolated incoming area")
        if self.kind == CARLA:
            with directory(INCOMING) as fd:
                require(os.fstat(fd).st_uid == os.geteuid(), "approved incoming root is owned by a different user")
        if lock_path is not None:
            lock_path = Path(lock_path).absolute()
            require(not lock_path.is_relative_to(source), "native capture Producer lock must be outside the seal")
        seal = read_capture_seal(source, digest_text(expected))
        require(seal.meta["source_kind"] == self.kind, "native capture and storage provenance differ")
        producer, lock = bind_producer(seal, source, lock_path=lock_path, lock_sha=lock_sha, fixture_commit=fixture_commit)
        require_storage_scope(self.root, seal, producer)
        if producer == DEV10_COMMIT:
            registered_dev10(seal)
        require(self.kind == TEST or seal.meta["official"]["state"] == "present"
                or "phase6/manifest.json" in seal.meta["files"] or "phase6-evidence/status.json" in seal.meta["files"],
                "native error without capture belongs in the infrastructure store")
        checked_tree(source, seal.meta["files"], manifest_name=MANIFEST, strict_dirs=True)
        run, attempt = (seal.scope[key] for key in ("evaluation_run_id", "attempt_id"))
        target = self.locate(run, attempt)
        with directory(self.root) as fd:
            lock_fd = os.open(".seal.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=fd)
            with os.fdopen(lock_fd, "r+b") as catalog_lock:
                require(stat.S_ISREG(os.fstat(catalog_lock.fileno()).st_mode), "invalid native capture catalog lock")
                fcntl.flock(catalog_lock, fcntl.LOCK_EX)
                return self._publish(source, target, seal, producer, lock, lock_sha)

    def _publish(self, source, target, seal, producer, lock, lock_sha):
        if target.exists() or target.is_symlink():
            _, receipt, folder = self.read(*target.parts[-2:], expected=seal.digest)
            require(receipt["producer_lock_sha256"] == lock_sha and receipt["producer_commit"] == producer,
                    "native capture has a different Producer or lock")
            snapshot(seal.files, source)
            for name in seal.files:
                verified_artifact(folder, receipt, name)
            self.index(folder, receipt)
            return receipt, False
        sealed = self.root / "sealed"
        existing = [self.read(run, attempt)[1] for run, attempt in stored_ids(sealed)]
        if producer == DEV10_COMMIT:
            check_dev10_batch(existing, seal)
        used = sum(row["bundle_bytes"] for row in existing)
        require(used + seal.size <= PILOT_BUDGET, "native capture cumulative Pilot byte budget exceeded")
        with TemporaryDirectory(dir=self.root, prefix=".capture-") as temp:
            entry = Path(temp) / "entry"
            bundle = entry / BUNDLE_DIR
            bundle.mkdir(mode=0o700, parents=True)
            snapshot(seal.files, source, bundle)
            fixture = self.kind == TEST
            offline = offline_capture_verifier(seal.digest, producer, fixture=fixture)
            verified = verify_capture(bundle, seal.digest, Path(temp), fixture=fixture, producer=producer, offline_verifier=offline,
                                      producer_lock_verified=lock is not None)
            validate_frozen_result(seal, verified)
            require(offline is None or verified["telemetry"].get("terminal_event_without_observation"),
                    "offline verification lacks its terminal event evidence")
            if SIGNALS in seal.files:
                require(not invalid_risk_lifecycles(rows(bundle / SIGNALS)), INCONSISTENT)
            index = entry / INDEX
            index_capture(bundle, seal.files, index)
            with index.open("rb") as db:
                os.fchmod(db.fileno(), 0o400)
                os.fsync(db.fileno())
            receipt = capture_receipt(seal, bundle, index, producer, lock_sha, offline)
            if lock is not None:
                write_json(entry / LOCK, lock)
            write_json(entry / RECEIPT, (json.dumps(receipt, indent=2) + "\n").encode())
            for folder, _, _ in os.walk(entry, topdown=False):
                sync_directory(Path(folder))
            for folder in (sealed, target.parent):
                folder.mkdir(mode=0o700, exist_ok=True)
                with directory(folder):
                    pass
            entry.rename(target)
            for folder in (target.parent, sealed, self.root):
                sync_directory(folder)
        return receipt, True

    def listing(self, offset, limit):
        page_size(offset, limit)
        results, total = [], 0
        for total, (run, attempt) in enumerate(stored_ids(self.root / "sealed"), start=1):
            if offset < total <= offset + limit:
                receipt = self.read(run, attempt)[1]
                results.append({key: value for key, value in receipt.items() if key not in {"file_identity", "index_identity"}})
        return {"total": total, "offset": offset, "limit": limit, "attempts": results}

    @staticmethod
    def index(folder, receipt):
        path = folder.parent / INDEX
        require(path.resolve(strict=True) == path and file_identity(path) == receipt["index_identity"],
                "derived native replay index changed")
        return path

    def series(self, seal, folder, receipt, start, end, offset, limit, event):
        source = seal.files.get(EXPOSURES)
        exposure = verified_artifact(folder, receipt, EXPOSURES) if source else None
        with readable_index(self.index(folder, receipt)) as db:
            event_evidence = None
            if event == TIMEOUT_ID:
                from phase6_evaluation_overview import sealed_json

                run = sealed_json(seal, receipt, folder, "run.json")
                outcome = sealed_json(seal, receipt, folder, "outcome.json")
                if not checkpoint_record(seal, receipt, folder, run, outcome):
                    return None
                node, signal = observed_node(db, seal, receipt, folder)
                if node is None:
                    return None
                event_evidence = node, [signal[1]] if signal else []
            return read_series(db, start, end, offset, limit, event, exposure, source["sha256"] if source else None,
                               tiers="video_tiers" in receipt, event_evidence=event_evidence)

    def query(self, folder, receipt, kind, *args):
        readers = {"frame": read_frame, "event_exists": event_exists, "event": read_event, "events": read_events, "videos": read_videos, "timeline": read_timeline,
                   "camera_clips": read_camera_clips, "camera_pack": read_camera_pack}
        with readable_index(self.index(folder, receipt)) as db:
            return readers[kind](db, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("store", type=Path)
    parser.add_argument("expected_sha256")
    parser.add_argument("--producer-lock", type=Path)
    parser.add_argument("--producer-lock-sha256")
    parser.add_argument("--fixture-verifier", help="exact frozen commit for an unregistered CPU fixture Run")
    args = parser.parse_args()
    try:
        receipt, created = NativeCaptureStore(args.store).ingest(
            args.source, args.expected_sha256, lock_path=args.producer_lock, lock_sha=args.producer_lock_sha256,
            fixture_commit=args.fixture_verifier,
        )
        print(json.dumps({**{key: value for key, value in receipt.items() if key not in {"file_identity", "index_identity"}},
                          "created": created}, indent=2))
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(1, f"Native capture intake failed: {error}\n")


if __name__ == "__main__":
    main()
