"""Execute the pinned SIM verifier without modifying the DATA checkout."""

from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from phase6_ingest import PROJECT_ROOT, TRANSFER_ROOT, directory, json_object, read_file, require
from phase6_live import source_file, write_json

PRODUCER_COMMIT = "0775cfc3edc5b6aa75593599bd1e5e73f17abd7e"
ARCHIVE_SHA = "dba5cef56d9cea04ab6e7d4a95297cec98164294e5e99774161d00d1642a3b29"
ARCHIVE = TRANSFER_ROOT / "reference" / "sim-verifier-0775cfc3.tar"
ARCHIVE_SIZE = 235520
SOURCE_FILES = {
    "CARLA/phase6_routes.json",
    *(f"CARLA/tools/{name}.py" for name in ("phase6_eval", "phase6_export", "phase6_export_media",
                                           "phase6_export_validation", "run_carla_baseline")),
    *(f"CARLA/tools/probe/{name}.py" for name in ("phase6_evidence", "phase6_hooks", "phase6_live",
                                                 "phase6_records", "phase6_video", "sitecustomize")),
}
SOURCE_DIRS = {"CARLA", "CARLA/tools", "CARLA/tools/probe"}
TIERS_COMMIT = "a669be49d53a535913431020c62f9d2d333f403b"
TIERS_ARCHIVE_SHA = "7fe9dad610f572266d8bb543ededab9de752f4203dbe9f4184d25ac4461c35a9"
TIERS_ARCHIVE = TRANSFER_ROOT / "reference/sim-video-tiers-a669be49/sim-verifier-a669be49.tar"
TIERS_FILES = SOURCE_FILES | {
    "CARLA/tools/phase6_browser_audit.py", "CARLA/tools/phase6_export_tiers.py",
    "CARLA/tools/probe/phase6_tier_context.py", "CARLA/tools/probe/phase6_tiers.py", "docs/33_PHASE6_SIM_VIDEO_TIERS.md",
}
STOP_COMMIT = "92855c8a5f31e7f1e0ec3358e84430c77dddd237"
STOP_ARCHIVE_SHA = "344cdd6ba1783dea4025ddd9ae752c6f970d759d0d422bffbd0852e1d4d91190"
STOP_ARCHIVE = TRANSFER_ROOT / "reference/sim-stop-provenance-92855c8a/sim-verifier-92855c8a.tar"
STOP_FILES = TIERS_FILES | {
    "CARLA/tools/phase6_stop_provenance.py", "CARLA/tools/probe/phase6_stop_review.py",
    "docs/34_PHASE6_SIM_TRIGGER_COVERAGE.md", "docs/35_PHASE6_SIM_STOP_PROVENANCE.md",
}
DEV10_COMMIT = "4cbad1ec2723145c399985dbac211352fe5ee736"
DEV10_REFERENCE = TRANSFER_ROOT / "reference/sim-w4-dev10-verifier-4cbad1ec"
DEV10_ARCHIVE = DEV10_REFERENCE / "sim-verifier-4cbad1ec.tar"
DEV10_ARCHIVE_BYTES = 399360
DEV10_ARCHIVE_SHA = "c722ce107bab810cff1568705499e70e5a0678a64dde78449b6dc52de455f776"
DEV10_PLAN_SHA = "0f6a5802726352bf97788090d158cbf306a9010bb49bb7862fb4c676d5c517a8"
DEV10_FILES = STOP_FILES | {
    "CARLA/tools/probe/phase6_level_c_observer.py", "CARLA/tools/probe/phase6_level_c_runtime.py",
    "docs/44_PHASE6_SIM_DEV10_READY.md",
}
D010_OFFLINE_COMMIT = "975027ff16bdfa6bfa8712bd370116441fd7be5d"
D010_OFFLINE_REFERENCE = TRANSFER_ROOT / "reference/sim-d010-offline-verifier-975027ff"
D010_OFFLINE_LEDGER_SHA = "0db942bbcb0ff7db2edab5496a38709df0dff4e96e23aaf5a233fcde39d6e3dd"
D010_OFFLINE_PATCH_SHA = "8ffae88a0d10c186a8f4d9474b43630d12f5de4259e7bf9d72032d9c6c765948"
D010_OFFLINE_BLOBS = ("phase6_export.py", "phase6_export_validation.py")
D010_OFFLINE_SEALS = frozenset({
    "a59d4ea79779a8d8c92cd543b2f1e4dc55ceef93aa254da8b383a630b7eae954",
    "ed00cac922931ed0eb7a21b59210b79950299acdd8a16398c9267761ca1020e4",
    "d7cf090a82706d2445acb48f737eb5aed91d5925bc929024703a87324c0c5eb7",
    "a2671e8accad91310fe472b3a0b844d6f4049b1b507da13de7441a8e4c1051fb",
    "b2479f9e81779f0c5047bc0758b2b026583ce85da6fce4b971dffd0866e22f46",
    "737867ccc0534c6967384bd538e330f43f98a4dff8004e1d84cc81f39d925d35",
})
D011_OFFLINE_SEAL = "6969e6a87528ecfc89cf1533399d539c6c7b36c088f500e01cfd7fcd19d42545"
DEV10_TERMINAL_SEAL = "16e59e2baa5202b7a676d2cdabb0644d387d9da41106831d336155e8e32d75ba"
DEV10_TERMINAL_REFERENCE = TRANSFER_ROOT / "reference/sim-w4-dev10-terminal-compat-9cfee4a"
DEV10_TERMINAL_VERIFIER = {
    "commit": "9cfee4a76922d9fb5b47317d95d8e43bd7a42da0",
    "patch_sha256": "5b5f118c1a03a62c0c38dd4ef3161c39ff3c046ac13d0d8d01f20de6e39736c9",
    "delivery_ledger_sha256": "8ab1a34127f98b4035e3e3374e51656656ea288c86ba8deb314643372c9e56a4",
}
DEV10_TERMINAL_BLOB_SHA = "9d8983ace3226c63bc4aea2183e6d279f81c227a18956bf5dae85c76f1d4bdf7"
DIAGNOSTIC_VERIFIER_COMMIT = "36c34fba714736f75a6828c60b243fb9ac51268c"
DIAGNOSTIC_REFERENCE = TRANSFER_ROOT / "reference/sim-diagnostic-verifier-36c34fba"
DIAGNOSTIC_ARCHIVE = DIAGNOSTIC_REFERENCE / "sim-diagnostic-verifier-36c34fba.tar"
DIAGNOSTIC_ARCHIVE_SHA = "d1eebd21700b3cb0e02cbf9a6f1d682fb50ad4175fdfed9f4a15beecad7274a0"
DIAGNOSTIC_ARCHIVE_SIZE = 450560
DIAGNOSTIC_FILES = STOP_FILES | {
    *(f"CARLA/tools/{name}.py" for name in (
        "phase6_diagnose", "phase6_diagnostic_case", "phase6_diagnostic_geometry",
        "phase6_diagnostic_inputs", "phase6_diagnostic_native", "phase6_diagnostic_rules",
    )),
    "docs/36_PHASE6_SIM_DIAGNOSTIC_FOUNDATION.md", "docs/37_PHASE6_SIM_DIAGNOSTIC_RULE_CONTRACT.md",
    "docs/38_PHASE6_SIM_DIAGNOSTIC_NATIVE_INPUT.md",
}
SOURCES = {
    PRODUCER_COMMIT: (ARCHIVE, ARCHIVE_SIZE, ARCHIVE_SHA, SOURCE_FILES, SOURCE_DIRS),
    TIERS_COMMIT: (TIERS_ARCHIVE, 307200, TIERS_ARCHIVE_SHA, TIERS_FILES, SOURCE_DIRS | {"docs"}),
    STOP_COMMIT: (STOP_ARCHIVE, 348160, STOP_ARCHIVE_SHA, STOP_FILES, SOURCE_DIRS | {"docs"}),
    DEV10_COMMIT: (DEV10_ARCHIVE, DEV10_ARCHIVE_BYTES, DEV10_ARCHIVE_SHA, DEV10_FILES, SOURCE_DIRS | {"docs"}),
}
RUNNER_HELPER = "CARLA/tools/phase6_frozen_inputs.py"


def dev10_plan():
    with directory(DEV10_REFERENCE) as fd:
        data = read_file(fd, "dev10-first-plan.json")
    require(sha256(data).hexdigest() == DEV10_PLAN_SHA, "wrong pinned Dev10 plan SHA-256")
    return json_object(data)


def allowlisted_producer(commit):
    require(isinstance(commit, str) and commit in SOURCES, "unapproved SIM Producer commit")
    return commit


@contextmanager
def checked_archive(producer):
    if producer == DIAGNOSTIC_VERIFIER_COMMIT:
        path, size, digest, files, folders = (
            DIAGNOSTIC_ARCHIVE, DIAGNOSTIC_ARCHIVE_SIZE, DIAGNOSTIC_ARCHIVE_SHA, DIAGNOSTIC_FILES, SOURCE_DIRS | {"docs"},
        )
    else:
        path, size, digest, files, folders = SOURCES[allowlisted_producer(producer)]
    with directory(path.parent) as fd, source_file(fd, path.name) as (stream, info):
        require(info.st_size == size, "wrong frozen SIM source archive size")
        raw = stream.read(size + 1)
    require(sha256(raw).hexdigest() == digest, "wrong frozen SIM source archive SHA-256")
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
        require(archive.pax_headers.get("comment") == producer, "frozen SIM archive Git HEAD disagrees with Producer")
        members = archive.getmembers()
        require(len(members) == len({entry.name for entry in members})
                and {entry.name for entry in members if entry.isfile()} == files
                and all(entry.isfile() or (entry.isdir() and entry.name in folders) for entry in members),
                "unexpected frozen SIM source inventory")
        yield archive, [entry for entry in members if entry.isfile()]


@lru_cache(maxsize=len(SOURCES) + 1)
def frozen_file_digests(producer):
    with checked_archive(producer) as (archive, members):
        digests = {}
        for entry in members:
            with archive.extractfile(entry) as content:
                digests[entry.name] = sha256(content.read()).hexdigest()
        return digests


def extract_verifier(target, producer=PRODUCER_COMMIT):
    with checked_archive(producer) as (archive, members):
        for entry in members:
            path = target / entry.name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with archive.extractfile(entry) as content:
                write_json(path, content.read())


@contextmanager
def verifier_tools(scratch, producer):
    with directory(scratch), TemporaryDirectory(dir=scratch, prefix="frozen-sim-") as temp:
        sources = Path(temp)
        extract_verifier(sources, producer)
        yield sources


def offline_capture_verifier(seal, producer, *, fixture):
    """Bind the offline compatibility check to independently verified deliveries."""
    if not fixture and producer == DEV10_COMMIT and seal == DEV10_TERMINAL_SEAL:
        return DEV10_TERMINAL_VERIFIER.copy()
    if fixture or producer != STOP_COMMIT or (seal not in D010_OFFLINE_SEALS and seal != D011_OFFLINE_SEAL):
        return None
    return {"commit": D010_OFFLINE_COMMIT, "patch_sha256": D010_OFFLINE_PATCH_SHA,
            "delivery_ledger_sha256": D010_OFFLINE_LEDGER_SHA}


def install_d010_offline_verifier(sources):
    # The two delivered blobs were independently reproduced by applying only
    # their patch hunks to the original 92855c8a runtime archive.
    with directory(D010_OFFLINE_REFERENCE) as fd:
        raw = read_file(fd, "manager-verifier-artifacts.json")
        require(sha256(raw).hexdigest() == D010_OFFLINE_LEDGER_SHA, "unverified D-010 offline verifier delivery ledger")
        ledger = json_object(raw)
        patch = "offline-verifier-compat.patch"
        files = ledger["files"]
        require(ledger["producer_runtime_commit"] == STOP_COMMIT and ledger["offline_verifier_commit"] == D010_OFFLINE_COMMIT
                and files.keys() == {*D010_OFFLINE_BLOBS, patch} and files[patch]["sha256"] == D010_OFFLINE_PATCH_SHA,
                "unexpected D-010 offline verifier provenance")
        blobs = {}
        for name, entry in files.items():
            blob = read_file(fd, name, entry["bytes"])
            require(sha256(blob).hexdigest() == entry["sha256"], f"D-010 offline verifier file mismatch: {name}")
            if name in D010_OFFLINE_BLOBS:
                blobs[name] = blob
    for name, blob in blobs.items():
        target = sources / "CARLA/tools" / name
        target.unlink()
        write_json(target, blob)


def install_dev10_terminal_verifier(sources):
    patch = "dev10-first-export.patch"
    exporter = "phase6_export_17569_offline.py"
    with directory(DEV10_TERMINAL_REFERENCE) as fd:
        raw = read_file(fd, "manager-terminal-compat-check.json")
        require(sha256(raw).hexdigest() == DEV10_TERMINAL_VERIFIER["delivery_ledger_sha256"],
                "unverified Dev10 terminal verifier delivery ledger")
        ledger = json_object(raw)
        require(ledger["producer_commit"] == DEV10_COMMIT
                and ledger["compatibility_document_commit"] == DEV10_TERMINAL_VERIFIER["commit"]
                and ledger["applied_without_fuzz_byte_exact"] is True,
                "unexpected Dev10 terminal verifier provenance")
        checked = {}
        for name, digest in ((patch, DEV10_TERMINAL_VERIFIER["patch_sha256"]), (exporter, DEV10_TERMINAL_BLOB_SHA)):
            entry = ledger["files"][name]
            blob = read_file(fd, name, entry["bytes"])
            require(len(blob) == entry["bytes"] and sha256(blob).hexdigest() == entry["sha256"] == digest,
                    f"Dev10 terminal verifier file mismatch: {name}")
            checked[name] = blob
    target = sources / "CARLA/tools/phase6_export.py"
    target.unlink()
    write_json(target, checked[exporter])


def verify_capture(bundle, expected, scratch, *, fixture, producer=PRODUCER_COMMIT, offline_verifier=None,
                   producer_lock_verified=False):
    with verifier_tools(scratch, allowlisted_producer(producer)) as sources:
        if offline_verifier is not None:
            require(offline_verifier == offline_capture_verifier(expected, producer, fixture=fixture),
                    "offline verifier outside its approved seal scope")
            if producer == DEV10_COMMIT:
                install_dev10_terminal_verifier(sources)
            else:
                install_d010_offline_verifier(sources)
        command = [sys.executable, "-B", "-E", "-s", str(sources / "CARLA/tools/phase6_export.py"), "--project-root",
                   str(PROJECT_ROOT), "verify", "--bundle", str(bundle), "--expected-sha256", expected]
        if fixture:
            command.append("--allow-fixture")
        elif (sources / RUNNER_HELPER).is_file():
            require(producer_lock_verified is True, "runner-capable capture requires a verified SIM Producer lock")
            command.extend(("--expected-runner-commit", producer))
        completed = subprocess.run(command, cwd=sources, capture_output=True, check=False, timeout=240)
        require(completed.returncode == 0,
                "frozen SIM verifier rejected capture: " + completed.stderr.decode(errors="replace")[-1200:].strip())
        return json_object(completed.stdout)
