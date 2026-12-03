"""Stream and seal an explicitly scoped Phase 6 Pilot transfer, apart from W3 reviews."""

import argparse
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

from phase6_ingest import TRANSFER_ROOT, STREAMS, Conflict, digest_text, directory, identifier, integer, json_object, read_file, require, sync_directory


LIVE_ROOT = TRANSFER_ROOT / "live-pilot"
CARLA_ROOT = LIVE_ROOT / "carla"
FIXTURE_ROOT = LIVE_ROOT / "contract-fixtures"
INTAKE = "intake.json"
RECEIPT = "data-receipt.json"
SCHEMA = "phase6-data-live-intake/v0.1-draft"
LOCK_SCHEMA = "phase6-data-producer-lock/v0.1-draft"
CARLA = "carla_evaluation"
TEST = "cpu_contract_fixture"
SCOPE = ("evaluation_batch_id", "evaluation_run_id", "attempt_id", "route_id")
PILOT_BUDGET = 2 * 1024 ** 3
CONTROL_LIMIT = 4 * 1024 ** 2
READ_CHUNK = 1024 ** 2
PATH_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")
STREAM_PATHS = {role: f"capture/{role}.jsonl" for role in STREAMS}
FILES = {"run_manifest": "run.json", "attempt_manifest": "attempt.json", "official_evaluation": "official/checkpoint_endpoint.json",
         "capture_manifest": "capture/manifest.json", "capture_status": "capture/status.json", **STREAM_PATHS,
         "candidates": "capture/candidates.jsonl", "failures": "capture/failures.jsonl", "evidence": "capture/evidence.jsonl"}
FIXED_ROLES = {path: role for role, path in FILES.items()}
SMALL_ROLES = {"run_manifest", "attempt_manifest", "official_evaluation", "capture_manifest", "capture_status"}
ERROR_MISSING = {"capture_error", "execution_error", "interrupted"}


def safe_parts(name):
    require(isinstance(name, str) and all(PATH_PART.fullmatch(part) for part in name.split("/")), "unsafe intake file path")
    return name.split("/")


def role_for(name):
    parts = safe_parts(name)
    if name in FIXED_ROLES:
        return FIXED_ROLES[name], None
    if len(parts) == 4 and parts[:2] == ["capture", "media"]:
        clip = identifier(parts[2])
        if parts[3] == "pts.jsonl":
            return "video_pts", clip
        if parts[3] in ("video.mp4", "video.mkv"):
            return "video", clip
    raise ValueError(f"unsupported Pilot artifact path: {name}")


@contextmanager
def source_file(parent, name):
    parts = safe_parts(name)
    current = os.dup(parent)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current)
            current = nxt
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=current)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode), "artifact is not a regular file")
            yield stream, info
    finally:
        os.close(current)


def checked_tree(root, declared, *, manifest_name=INTAKE, strict_dirs=False):
    actual = set()
    allowed_dirs = {parent for name in declared for parent in Path(name).parents} if strict_dirs else None
    for folder, subdirs, files in os.walk(root, followlinks=False):
        for name in subdirs + files:
            item = Path(folder) / name
            require(not item.is_symlink(), "symbolic link in intake tree")
            if item.is_file():
                actual.add(item.relative_to(root).as_posix())
            else:
                require(item.is_dir(), "unsupported intake file type")
                require(allowed_dirs is None or item.relative_to(root) in allowed_dirs, "undeclared intake directory")
    require(actual == set(declared) | {manifest_name}, "intake files differ from the declared inventory")


@dataclass(frozen=True)
class Intake:
    meta: dict
    raw: bytes
    sha256: str
    total_bytes: int
    media: dict

    @property
    def files(self):
        return self.meta["files"]

    @property
    def scope(self):
        return {key: self.meta[key] for key in SCOPE}


def capture_disposition(meta, roles, has_media):
    missing = meta.get("missing_roles")
    absent = (set(FILES) - roles) | (set() if has_media else {"media"})
    require(isinstance(missing, dict) and missing.keys() == absent, "missing roles need exact explicit dispositions")
    require({"run_manifest", "attempt_manifest"} <= roles, "Run and Attempt manifests required")
    execution, capture, mode = (meta.get(key) for key in ("execution_state", "capture_state", "capture_mode"))
    require(execution in ("completed", "error", "interrupted") and capture in ("complete", "partial", "absent")
            and mode in ("lightweight", "triggered"), "invalid acquisition or execution disposition")
    core = {"capture_status", "capture_manifest", *STREAMS}
    if capture == "absent":
        require(not roles.intersection(core | {"candidates", "failures", "evidence"}) and not has_media,
                "absent capture contains capture files")
    else:
        require({"capture_status", "capture_manifest"} <= roles, "capture needs Producer manifest and status")
        if capture == "complete":
            require(core <= roles, "complete capture lacks a base stream")
    for role, item in missing.items():
        require(isinstance(item, dict) and isinstance(item.get("reason"), str) and item["reason"].strip(),
                f"{role} missing reason required")
        state = item.get("state")
        if role == "official_evaluation":
            require(execution in ("error", "interrupted") and state in ERROR_MISSING, "official output was expected")
        elif role in core:
            require(capture != "complete" and state in ERROR_MISSING, "base stream is missing without a capture error")
        else:
            require(state in ERROR_MISSING or (mode == "lightweight" and state == "not_enabled_lightweight")
                    or (mode == "triggered" and state == "no_event_artifact"), "optional evidence disposition is inconsistent")


def parse_intake(raw, expected):
    require(sha256(raw).hexdigest() == digest_text(expected), "unexpected intake seal")
    meta = json_object(raw)
    require(meta.get("schema") == SCHEMA and meta.get("data_role") == "evaluation_only", "wrong intake schema or role")
    source = meta.get("source_kind")
    require(source in (CARLA, TEST), "unsupported intake provenance")
    require((source == TEST and meta.get("contract_under_test") == CARLA and meta.get("producer_commit") is None)
            or (source == CARLA and meta.get("contract_under_test") is None
                and isinstance(meta.get("producer_commit"), str) and COMMIT.fullmatch(meta["producer_commit"])),
            "CARLA and test provenance are inconsistent")
    for key in ("pilot_id", *SCOPE[:-1]):
        identifier(meta.get(key))
    require(integer(meta.get("route_id")) and meta["route_id"] > 0, "invalid route ID")
    files, roles, media = meta.get("files"), set(), {}
    require(isinstance(files, dict) and files, "intake lacks file declarations")
    total = len(raw)
    for name, entry in files.items():
        role, clip = role_for(name)
        require(isinstance(entry, dict) and entry.get("role") == role and entry.get("media_id") == clip
                and integer(entry.get("bytes")), "file role, media ID or size differs from its declaration")
        digest_text(entry.get("sha256"))
        require(role not in SMALL_ROLES or 0 < entry["bytes"] <= CONTROL_LIMIT, "control JSON size exceeds its scope")
        if clip is not None:
            group = media.setdefault(clip, {})
            require(role not in group and entry["bytes"] > 0, "duplicate or empty media member")
            group[role] = name
        roles.add(role)
        total += entry["bytes"]
        require(total <= PILOT_BUDGET, "Pilot byte budget exceeded")
    require(all(set(clip) == {"video", "video_pts"} for clip in media.values()), "video requires its PTS mapping")
    capture_disposition(meta, roles, bool(media))
    return Intake(meta, raw, expected, total, media)


def verify_producer_lock(intake, lock_path, expected):
    if intake.meta["source_kind"] == TEST:
        require(lock_path is None and expected is None, "test artifacts cannot carry a CARLA producer lock")
        return
    require(lock_path is not None and expected is not None, "CARLA import awaits an independently pinned producer lock")
    path = Path(lock_path).absolute()
    with directory(path.parent) as parent:
        raw = read_file(parent, path.name)
    require(sha256(raw).hexdigest() == digest_text(expected), "producer lock digest mismatch")
    lock = json_object(raw)
    wanted = {"schema": LOCK_SCHEMA, "source_kind": CARLA, "intake_sha256": intake.sha256,
              "producer_commit": intake.meta["producer_commit"], "pilot_id": intake.meta["pilot_id"], **intake.scope}
    require(all(lock.get(key) == value for key, value in wanted.items()), "producer lock does not bind this CARLA transfer")


def snapshot(files, source, destination=None):
    with directory(source) as parent:
        for name, entry in files.items():
            target = destination / name if destination is not None else None
            if target is not None:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with source_file(parent, name) as (stream, info), (target.open("xb") if target else nullcontext()) as output:
                require(info.st_size == entry["bytes"], f"artifact size mismatch: {name}")
                digest = sha256()
                remaining = entry["bytes"]
                while remaining:
                    part = stream.read(min(READ_CHUNK, remaining))
                    require(bool(part), f"artifact shortened during copy: {name}")
                    digest.update(part)
                    if output is not None:
                        output.write(part)
                    remaining -= len(part)
                require(not stream.read(1) and digest.hexdigest() == entry["sha256"], f"artifact hash mismatch: {name}")
                if output is not None:
                    output.flush()
                    os.fchmod(output.fileno(), 0o400)
                    os.fsync(output.fileno())


def file_identity(path):
    info = path.stat(follow_symlinks=False)
    require(stat.S_ISREG(info.st_mode), "sealed artifact is not a regular file")
    return {key: getattr(info, "st_" + key) for key in ("ino", "dev", "size", "mtime_ns", "ctime_ns")}


def write_json(path, data):
    with path.open("xb") as output:
        output.write(data)
        output.flush()
        os.fchmod(output.fileno(), 0o400)
        os.fsync(output.fileno())


class LiveStore:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.provenance = {base: kind for base, kind in ((CARLA_ROOT, CARLA), (FIXTURE_ROOT, TEST))
                           if self.root != base and self.root.is_relative_to(base)}
        require(self.provenance, "live evaluation root outside isolated Pilot storage")
        (self.scope_root, self.source_kind), = self.provenance.items()
        with directory(self.root):
            pass

    def locate(self, run, attempt):
        return self.root / "sealed" / identifier(run) / identifier(attempt)

    def read(self, run, attempt, expected=None):
        folder = self.locate(run, attempt)
        with directory(folder) as parent:
            raw = read_file(parent, INTAKE)
            digest = sha256(raw).hexdigest()
            if expected is not None and digest != digest_text(expected):
                raise Conflict("Pilot intake seal changed")
            receipt = json_object(read_file(parent, RECEIPT))
        intake = parse_intake(raw, digest)
        require((intake.meta["evaluation_run_id"], intake.meta["attempt_id"]) == (run, attempt)
                and intake.meta["source_kind"] == receipt["source_kind"] == self.source_kind
                and receipt["intake_sha256"] == digest and receipt["total_source_bytes"] == intake.total_bytes
                and all(receipt[key] == value for key, value in intake.scope.items()), "sealed Pilot identity mismatch")
        return intake, receipt, folder

    def used_budget(self, sealed, intake):
        total = 0
        with directory(sealed) as runs:
            for run in os.listdir(runs):
                with directory(sealed / identifier(run)) as attempts:
                    for attempt in os.listdir(attempts):
                        _, receipt, _ = self.read(run, attempt)
                        require((receipt["pilot_id"], receipt["source_kind"]) == (intake.meta["pilot_id"], intake.meta["source_kind"]),
                                "a live store is dedicated to one Pilot and provenance")
                        total += receipt["total_source_bytes"]
        return total

    def ingest(self, source, expected, *, lock_path=None, lock_sha=None):
        from phase6_live_records import validate_snapshot

        source = Path(source).absolute()
        require(source.is_relative_to(self.scope_root) and not source.is_relative_to(self.root)
                and not self.root.is_relative_to(source), "intake staging and evaluation storage must be isolated")
        with directory(source) as parent:
            intake = parse_intake(read_file(parent, INTAKE), expected)
        require(intake.meta["source_kind"] == self.source_kind, "storage and intake provenance differ")
        verify_producer_lock(intake, lock_path, lock_sha)
        checked_tree(source, intake.files)
        run, attempt = (intake.meta[key] for key in ("evaluation_run_id", "attempt_id"))
        target = self.locate(run, attempt)
        with directory(self.root) as root_fd:
            fd = os.open(".seal.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=root_fd)
            with os.fdopen(fd, "rb+") as lock:
                require(stat.S_ISREG(os.fstat(lock.fileno()).st_mode), "invalid Pilot seal lock")
                fcntl.flock(lock, fcntl.LOCK_EX)
                sealed = self.root / "sealed"
                sealed.mkdir(mode=0o700, exist_ok=True)
                with directory(sealed):
                    if target.parent.exists() or target.parent.is_symlink():
                        with directory(target.parent):
                            pass
                if target.exists() or target.is_symlink():
                    _, receipt, folder = self.read(run, attempt, expected)
                    snapshot(intake.files, source)
                    for name in intake.files:
                        verified_artifact(folder, receipt, name)
                    return receipt, False
                require(self.used_budget(sealed, intake) + intake.total_bytes <= PILOT_BUDGET, "cumulative Pilot byte budget exceeded")
                with TemporaryDirectory(prefix=".intake-", dir=self.root) as scratch:
                    bundle = Path(scratch) / "bundle"
                    bundle.mkdir(mode=0o700)
                    snapshot(intake.files, source, bundle)
                    verify = validate_snapshot(intake, bundle, Path(scratch) / "reference-index.sqlite3")
                    write_json(bundle / INTAKE, intake.raw)
                    receipt = {**intake.scope, "pilot_id": intake.meta["pilot_id"], "intake_sha256": expected,
                               "source_kind": intake.meta["source_kind"], "data_role": "evaluation_only",
                               "total_source_bytes": intake.total_bytes, "missing_roles": intake.meta["missing_roles"],
                               "capture_state": intake.meta["capture_state"], "execution_state": intake.meta["execution_state"],
                               "producer_lock_sha256": lock_sha, "expert_eligible": False, "statistics_eligible": False,
                               "statistics_reason": ("CPU_CONTRACT_FIXTURE" if intake.meta["source_kind"] == TEST
                                                     else "REAL_SCOPE_AND_VALID_EXPOSURE_REVIEW_REQUIRED"), **verify,
                               "file_identity": {name: file_identity(bundle / name) for name in intake.files}}
                    write_json(bundle / RECEIPT, (json.dumps(receipt, indent=2, allow_nan=False) + "\n").encode())
                    for folder in sorted((p for p in bundle.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
                        sync_directory(folder)
                    sync_directory(bundle)
                    target.parent.mkdir(mode=0o700, exist_ok=True)
                    with directory(target.parent):
                        bundle.rename(target)
                    for folder in (target.parent, sealed, self.root):
                        sync_directory(folder)
        return receipt, True


def verified_artifact(folder, receipt, name):
    path = folder.joinpath(*safe_parts(name))
    require(name in receipt["file_identity"] and path.resolve(strict=True) == path
            and file_identity(path) == receipt["file_identity"][name], "sealed artifact changed")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("staging", type=Path)
    parser.add_argument("evaluation_root", type=Path)
    parser.add_argument("intake_sha256")
    parser.add_argument("--producer-lock", type=Path)
    parser.add_argument("--producer-lock-sha256")
    args = parser.parse_args()
    try:
        receipt, created = LiveStore(args.evaluation_root).ingest(args.staging, args.intake_sha256,
                                                                lock_path=args.producer_lock, lock_sha=args.producer_lock_sha256)
        public = {key: value for key, value in receipt.items() if key != "file_identity"}
        print(json.dumps({**public, "created": created}, indent=2, allow_nan=False))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(1, f"Pilot intake failed: {error}\n")


if __name__ == "__main__":
    main()
