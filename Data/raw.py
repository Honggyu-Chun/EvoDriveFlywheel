"""Content-addressed collection stands and verified, atomic intake."""

import argparse
import hashlib
import json
from pathlib import Path
import re


MANIFEST = "collection_manifest.json"
COLLECTION_ID = re.compile(r"[a-f0-9]{32}\Z")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, value):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, allow_nan=False, sort_keys=True)
        handle.write("\n")


def confined(root, *parts):
    path = root.joinpath(*parts)
    path.relative_to(root)
    if path.resolve() != path or ".." in path.relative_to(root).parts:
        raise ValueError("Path must stay inside the data root without symbolic links")
    return path


def inventory(root):
    files = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"Unexpected file type: {name}")
        if path.is_file() and name != MANIFEST:
            size = path.stat().st_size
            if not size:
                raise ValueError(f"Empty file: {name}")
            files[name] = {"bytes": size, "sha256": sha256(path)}
    if not files:
        raise ValueError("Collection is empty")
    return files


def verify(root, expected=None):
    manifest_path = root / MANIFEST
    if (
        root.is_symlink()
        or manifest_path.is_symlink()
        or not COLLECTION_ID.fullmatch(root.name)
    ):
        raise ValueError("Expected a collection directory and a regular manifest")
    if expected is not None and sha256(manifest_path) != expected:
        raise ValueError("Unexpected collection manifest digest")
    manifest = read_json(manifest_path)
    if manifest["collection_id"] != root.name or not manifest["writer_closed"]:
        raise ValueError("Unexpected collection identity or incomplete writer")
    if inventory(root) != manifest["files"]:
        raise ValueError("Collection file inventory, size or SHA-256 changed")
    return manifest


def ingest(staging, destination, expected):
    import fcntl

    manifest = verify(staging, expected)
    destination.mkdir(parents=True, exist_ok=True)
    with (destination.parent / ".intake.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        final = destination / manifest["collection_id"]
        if final.exists() or final.is_symlink():
            raise FileExistsError(final)
        staging.rename(final)
    return final


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("staging", type=Path)
    cli.add_argument("destination", type=Path)
    cli.add_argument("manifest_hash")
    args = cli.parse_args()
    print(ingest(args.staging, args.destination, args.manifest_hash))


if __name__ == "__main__":
    main()
