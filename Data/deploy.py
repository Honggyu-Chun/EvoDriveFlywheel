"""Export canonical publications and activate verified, purpose-specific replicas."""

import argparse
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
from types import SimpleNamespace

from publication import read_selection
from raw import COLLECTION_ID, MANIFEST, confined, read_json, sha256, verify, write_json
from store import POLICY, VERSION, Repository, now, sync_path


ROOT = Path(__file__).resolve().parents[1]
LEAD_REVISION = "3764f79698922896638638df8062f2e064034610"
PY123D_REVISION = "4d20a6cfd50f7966647448084f6482c0b65effff"
DIGEST = re.compile(r"[0-9a-f]{64}")
PUBLICATION_FILES = (
    "manifest.json",
    "manifest.sha256.json",
    "summary.json",
    "train_scenes.jsonl",
    "validation_scenes.jsonl",
    "excluded_scenes.jsonl",
)


def validate_identity(purpose, version, digest):
    if purpose not in ("research", "verification") or not VERSION.fullmatch(version):
        raise ValueError("Unknown purpose or dataset version")
    if not DIGEST.fullmatch(digest):
        raise ValueError("Invalid SHA-256 digest")


def publication(folder, purpose, version, digest):
    validate_identity(purpose, version, digest)
    for name in PUBLICATION_FILES:
        if not confined(folder, name).is_file():
            raise ValueError(f"Missing publication file: {name}")
    path = folder / "manifest.json"
    manifest = read_json(path)
    policy = read_json(POLICY)
    if (
        sha256(path) != digest
        or read_json(folder / "manifest.sha256.json") != {"sha256": digest}
        or manifest["schema"] != 1
        or manifest["version"] != version
        or manifest["purpose"] != purpose
        or manifest["summary"] != read_json(folder / "summary.json")
    ):
        raise ValueError("Publication contents do not match the requested identity")
    if (
        manifest["policy_sha256"] != sha256(POLICY)
        or manifest["quality_version"] != policy["quality_version"]
        or manifest["taxonomy_version"] != policy["taxonomy_version"]
    ):
        raise ValueError("Publication quality or taxonomy policy is stale")
    groups = {}
    for collection, source in manifest["sources"].items():
        if (
            not COLLECTION_ID.fullmatch(collection)
            or not DIGEST.fullmatch(source["quality_hash"])
            or not DIGEST.fullmatch(source["source_hash"])
            or source["lead_revision"] != LEAD_REVISION
            or source["py123d_revision"] != PY123D_REVISION
            or groups.setdefault(source["group"], source["split"]) != source["split"]
        ):
            raise ValueError("Invalid publication collection, revision or split")
    selection, excluded = read_selection(folder, manifest)
    if not selection["train"]:
        raise ValueError("Publication has no approved training scenes")
    return manifest, selection, excluded


def matching_raw(raw_root, collection, source):
    path = confined(raw_root, collection)
    manifest_path = confined(path, MANIFEST)
    if not manifest_path.is_file():
        raise FileNotFoundError(manifest_path)
    raw = verify(path, source["source_hash"])
    if any(
        raw[key] != source[key]
        for key in ("files", "map", "lead_revision", "py123d_revision")
    ):
        raise ValueError(f"Raw collection contract mismatch: {collection}")
    if (
        not confined(path, "config.yaml").is_file()
        or not confined(path, raw["map"]).is_file()
    ):
        raise ValueError(f"Collection is missing Expert config or map: {collection}")
    return raw


def canonical(root, purpose, version, digest):
    validate_identity(purpose, version, digest)
    repo = Repository(root, read_only=True)
    restriction = confined(repo.root, "deployment_blocks", purpose, version + ".json")
    if restriction.exists():
        raise ValueError("Canonical use of this version is restricted")
    folder = confined(
        repo.root, "datasets" if purpose == "research" else "verification", version
    )
    manifest, selection, _ = publication(folder, purpose, version, digest)
    included = selection["train"] + selection["validation"]
    with repo.session() as db:
        row = db.execute(
            "SELECT * FROM publications WHERE purpose=? AND version=?",
            (purpose, version),
        ).fetchone()
        evidence = {
            "purpose": purpose,
            "version": version,
            "sha256": digest,
            "revision": manifest["review_revision"],
            "reviewer": manifest["reviewer"],
            "reason": manifest["reason"],
        }
        if row is None or dict(row) != evidence:
            raise ValueError("Publication registration is absent or inconsistent")
        for collection, source in manifest["sources"].items():
            report, report_hash = repo.evaluate(db, collection, purpose)
            if (
                report_hash != source["quality_hash"]
                or report["source_hash"] != source["source_hash"]
                or report["policy_sha256"] != manifest["policy_sha256"]
            ):
                raise ValueError(f"Canonical quality approval is stale: {collection}")
            eligible = {row["id"] for row in report["scenes"] if row["eligible"]}
            if any(
                item["id"] not in eligible
                for item in included
                if item["collection"] == collection
            ):
                raise ValueError(
                    f"Canonical review blocks previously selected scenes: {collection}"
                )
            archive = confined(repo.root, "quality_archive", report_hash + ".json")
            if not archive.is_file() or sha256(archive) != report_hash:
                raise ValueError(f"Archived quality evidence changed: {collection}")
            matching_raw(confined(repo.root, "raw"), collection, source)
    if restriction.exists():
        raise ValueError("Canonical use of this version is restricted")
    return repo, folder, manifest, evidence


def code_revision():
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()


@contextmanager
def deployment_lock(base):
    base.mkdir(parents=True, exist_ok=True)
    with confined(base, ".lock").open("a+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def durable_rename(staging, final):
    if final.exists() or final.is_symlink():
        raise FileExistsError(final)
    for path in sorted(
        staging.rglob("*"), key=lambda item: len(item.parts), reverse=True
    ):
        sync_path(path)
    sync_path(staging)
    staging.rename(final)
    sync_path(final.parent)


def export_bundle(root, dest, purpose, version, digest, *, metadata_only=False):
    repo, folder, manifest, evidence = canonical(root, purpose, version, digest)
    dest = dest.absolute()
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        deployment_lock(dest.parent),
        tempfile.TemporaryDirectory(dir=dest.parent) as temp,
    ):
        staging = Path(temp) / "bundle"
        staging.mkdir()
        published = staging / "publication"
        published.mkdir()
        for name in PUBLICATION_FILES:
            shutil.copyfile(confined(folder, name), published / name)
        archive = staging / "quality_archive"
        archive.mkdir()
        for collection, source in manifest["sources"].items():
            filename = source["quality_hash"] + ".json"
            shutil.copyfile(
                confined(repo.root, "quality_archive", filename), archive / filename
            )
            if not metadata_only:
                shutil.copytree(
                    confined(repo.root, "raw", collection),
                    staging / "raw" / collection,
                    symlinks=True,
                )
        shutil.copyfile(POLICY, staging / "policy.json")
        # The detached digest is shared over the authenticated channel independently.
        metadata = [staging / "policy.json", *published.iterdir(), *archive.iterdir()]
        files = {
            path.relative_to(staging).as_posix(): {
                "bytes": path.stat().st_size,
                "sha256": sha256(path),
            }
            for path in metadata
        }
        write_json(
            staging / "bundle.json",
            {
                "schema": 1,
                "created_at": now(),
                "publication": evidence,
                "code": code_revision(),
                "lead": LEAD_REVISION,
                "py123d": PY123D_REVISION,
                "metadata_files": files,
            },
        )
        bundle_digest = sha256(staging / "bundle.json")
        inspect_bundle(staging, purpose, version, digest, bundle_digest)
        if not metadata_only:
            for collection, source in manifest["sources"].items():
                matching_raw(staging / "raw", collection, source)
        durable_rename(staging, dest)
    return bundle_digest


def inspect_bundle(bundle, purpose, version, digest, bundle_digest):
    validate_identity(purpose, version, digest)
    index = confined(bundle, "bundle.json")
    if (
        not DIGEST.fullmatch(bundle_digest)
        or not index.is_file()
        or sha256(index) != bundle_digest
    ):
        raise ValueError("Bundle index SHA-256 mismatch")
    header = read_json(index)
    manifest, selection, excluded = publication(
        confined(bundle, "publication"), purpose, version, digest
    )
    registration = header["publication"]
    policy_path = confined(bundle, "policy.json")
    if (
        header["schema"] != 1
        or header["lead"] != LEAD_REVISION
        or header["py123d"] != PY123D_REVISION
        or not re.fullmatch(r"[0-9a-f]{40}", header["code"])
        or registration
        != {
            "purpose": purpose,
            "version": version,
            "sha256": digest,
            "revision": manifest["review_revision"],
            "reviewer": manifest["reviewer"],
            "reason": manifest["reason"],
        }
        or not policy_path.is_file()
        or sha256(policy_path) != manifest["policy_sha256"]
    ):
        raise ValueError(
            "Deployment registration, policy or software differs from publication"
        )
    if {path.name for path in bundle.iterdir()} - {
        "raw",
        "bundle.json",
        "policy.json",
        "publication",
        "quality_archive",
    } or {path.name for path in (bundle / "publication").iterdir()} != set(
        PUBLICATION_FILES
    ):
        raise ValueError("Unexpected files in deployment bundle")
    expected_names = {
        "policy.json",
        *(f"publication/{name}" for name in PUBLICATION_FILES),
    }
    rows_by_collection = {}
    for row in selection["train"] + selection["validation"] + excluded:
        rows_by_collection.setdefault(row["collection"], []).append(row)
    for collection, source in manifest["sources"].items():
        filename = f"quality_archive/{source['quality_hash']}.json"
        expected_names.add(filename)
        path = confined(bundle, filename)
        if not path.is_file() or sha256(path) != source["quality_hash"]:
            raise ValueError("Archived quality report SHA-256 mismatch")
        report = read_json(path)
        if (
            report["collection_id"] != collection
            or report["source_hash"] != source["source_hash"]
            or report["policy_sha256"] != manifest["policy_sha256"]
            or report["episode_id"] != source["episode_id"]
        ):
            raise ValueError("Archived quality report contradicts publication")
        report_ids = {row["id"] for row in report["scenes"]}
        if any(
            row["id"] not in report_ids
            for row in rows_by_collection.get(collection, ())
        ):
            raise ValueError("Scene/View missing from publication quality evidence")
    archive = confined(bundle, "quality_archive")
    if {path.relative_to(bundle).as_posix() for path in archive.iterdir()} != {
        name for name in expected_names if name.startswith("quality_archive/")
    }:
        raise ValueError("Unexpected archived quality files")
    if set(header["metadata_files"]) != expected_names:
        raise ValueError("Bundle metadata inventory differs from the publication")
    for name, spec in header["metadata_files"].items():
        path = confined(bundle, name)
        if (
            not path.is_file()
            or path.stat().st_size != spec["bytes"]
            or sha256(path) != spec["sha256"]
        ):
            raise ValueError(f"Deployment artifact SHA-256 mismatch: {name}")
    return manifest, selection


def check_exact_scenes(base, manifest, selection, verified):
    from samples import config_for, validate_sample
    from train import dataset_for

    first = selection["train"][0]["collection"]
    config = config_for(confined(base, "raw", first))
    repo = SimpleNamespace(root=base)
    for rows in selection.values():
        if rows:
            dataset = dataset_for(repo, manifest, rows, config, verified=verified)
            validate_sample(dataset[0], config)


def import_bundle(root, bundle, purpose, version, digest, bundle_digest):
    base = confined(root.resolve(), "deployments")
    bundle = bundle.absolute()
    with deployment_lock(base):
        manifest, selection = inspect_bundle(
            bundle, purpose, version, digest, bundle_digest
        )
        raw_root = confined(base, "raw")
        raw_root.mkdir(exist_ok=True)
        parent = confined(base, purpose)
        parent.mkdir(exist_ok=True)
        final = confined(parent, version)
        if final.exists():
            inspect_bundle(final, purpose, version, digest, bundle_digest)
        bundle_raw = confined(bundle, "raw")
        if bundle_raw.exists() and any(
            path.name not in manifest["sources"] for path in bundle_raw.iterdir()
        ):
            raise ValueError("Bundle contains unreferenced raw collections")
        missing = {}
        for collection, source in manifest["sources"].items():
            local = confined(raw_root, collection)
            received = confined(bundle_raw, collection)
            if local.exists():
                matching_raw(raw_root, collection, source)
            else:
                missing[collection] = received
            if received.exists() or collection in missing:
                matching_raw(bundle_raw, collection, source)
        # Raw objects can be reused after interruption. Only the final publication enables training.
        with tempfile.TemporaryDirectory(dir=base) as temp:
            staging = Path(temp)
            for collection, received in missing.items():
                staged_raw = staging / collection
                shutil.copytree(received, staged_raw, symlinks=True)
                matching_raw(staging, collection, manifest["sources"][collection])
                durable_rename(staged_raw, confined(raw_root, collection))
            verified = {
                collection: matching_raw(raw_root, collection, source)
                for collection, source in manifest["sources"].items()
            }
            check_exact_scenes(base, manifest, selection, verified)
            if not final.exists():
                ready = staging / "publication-ready"
                ready.mkdir()
                for name in ("publication", "quality_archive"):
                    shutil.copytree(confined(bundle, name), ready / name, symlinks=True)
                for name in ("bundle.json", "policy.json"):
                    shutil.copyfile(confined(bundle, name), ready / name)
                inspect_bundle(ready, purpose, version, digest, bundle_digest)
                durable_rename(ready, final)
    return final


def active_replica(root, purpose, version, digest, bundle_digest):
    validate_identity(purpose, version, digest)
    base = confined(root.resolve(), "deployments")
    final = confined(base, purpose, version)
    manifest, selection = inspect_bundle(final, purpose, version, digest, bundle_digest)
    verified = {
        collection: matching_raw(confined(base, "raw"), collection, source)
        for collection, source in manifest["sources"].items()
    }
    return SimpleNamespace(root=base), manifest, selection, verified


def refresh_research_approval(host, project, python, version, digest):
    if not host or not re.fullmatch(r"[a-zA-Z0-9_@.-]+", host) or host.startswith("-"):
        raise ValueError(
            "Research replicas require an authenticated canonical SSH host"
        )
    if (
        not project
        or not project.startswith("/")
        or not python
        or not python.startswith("/")
    ):
        raise ValueError("Specify absolute canonical project and Python paths")
    canonical_root = str(Path(project) / "Collected_Data")
    command = shlex.join(
        [
            python,
            str(Path(project) / "Data" / "deploy.py"),
            "status",
            "--root",
            canonical_root,
            "--purpose",
            "research",
            "--version",
            version,
            "--manifest-sha256",
            digest,
        ]
    )
    response = subprocess.run(
        [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=10",
            host,
            command,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
    )
    record = json.loads(response.stdout)
    if (record["purpose"], record["version"], record["sha256"]) != (
        "research",
        version,
        digest,
    ):
        raise ValueError("Canonical approval response does not match this run")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("export", "import", "status"))
    parser.add_argument("--root", type=Path, default=ROOT / "Collected_Data")
    parser.add_argument(
        "--purpose", choices=("research", "verification"), required=True
    )
    parser.add_argument("--version", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--bundle-sha256")
    parser.add_argument("--metadata-only", action="store_true")
    args = parser.parse_args()
    key = (args.purpose, args.version, args.manifest_sha256)
    if args.command == "status":
        _, _, _, evidence = canonical(args.root, *key)
        print(json.dumps(evidence, ensure_ascii=False))
    elif args.command == "export":
        if args.bundle is None:
            parser.error("export requires --bundle")
        print(
            export_bundle(
                args.root, args.bundle, *key, metadata_only=args.metadata_only
            )
        )
    else:
        if args.bundle is None or not args.bundle_sha256:
            parser.error("import requires --bundle and --bundle-sha256")
        print(import_bundle(args.root, args.bundle, *key, args.bundle_sha256))


if __name__ == "__main__":
    main()
