"""Fetch selected official LEAD-123D streams directly on the training host."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfileobj
from time import sleep
from urllib.parse import quote
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[2]
REPO = "ln2697/lead-123d"
REVISION = "49565fcf35fd02b03c322a5ab560631b9c706a53"
HOST = "https://huggingface.co"
SAMPLE = (
    "SignalizedJunctionLeftTurn",
    "Town01_Rep0_route_002516_route0_08_02_07_01_23",
)
SMALL_TRAIN = (
    SAMPLE,
    ("noScenarios", "Town01_Rep0_short_route_route0_08_02_08_08_54"),
    ("ConstructionObstacle", "Town03_Rep0_route_001977_route0_08_01_19_14_50"),
    ("PedestrianCrossing", "Town12_Rep0_1664_0_route0_08_01_22_00_04"),
    ("HardBreakRoute", "Town12_Rep0_1254_0_route0_08_02_00_20_44"),
    ("EnterActorFlow", "Town12_Rep0_1388_0_route0_08_02_06_59_10"),
)
SMALL_VALIDATION = (
    (
        "SignalizedJunctionRightTurn",
        "Town01_Rep0_Town01_Scenario9_13_route0_08_02_01_08_13",
    ),
    ("ConstructionObstacle", "Town03_Rep0_route_001978_route0_08_02_06_58_07"),
    ("PedestrianCrossing", "Town12_Rep0_1664_1_route0_08_02_11_56_42"),
)
NEEDED_PREFIXES = (
    "camera.",
    "camera_depth.",
    "camera_instance.",
    "camera_semantic.",
    "box_detections_se3.",
    "custom.driving_meta.",
    "ego_state_se3.",
    "sync.",
    "traffic_light_detections.",
)


def tree(directory=""):
    return with_retry(
        lambda: read_tree(
            f"{HOST}/api/datasets/{REPO}/tree/{REVISION}/{quote(directory)}"
        )
    )


def read_tree(url):
    with urlopen(url, timeout=45) as response:
        return json.load(response)


def with_retry(action):
    for attempt in range(4):
        try:
            return action()
        except OSError:
            if attempt == 3:
                raise
            sleep(2**attempt)


def file_entry(entry):
    return {
        "path": entry["path"],
        "bytes": entry["size"],
        "sha256": (entry.get("lfs") or {}).get("oid"),
    }


def inspect_log(scenario, name, view, split):
    directory = f"logs/{view}/{scenario}/{name}"
    prefixes = NEEDED_PREFIXES
    if view == "perturbated_view":
        # The official paired view inherits objects, route and traffic light
        # supervision from the normal log through SceneLoader.
        prefixes = tuple(
            prefix
            for prefix in NEEDED_PREFIXES
            if prefix.startswith("camera") or prefix in ("ego_state_se3.", "sync.")
        )
    files = [
        file_entry(entry)
        for entry in tree(directory)
        if entry["type"] == "file" and Path(entry["path"]).name.startswith(prefixes)
    ]
    for prefix in prefixes:
        found = sum(Path(entry["path"]).name.startswith(prefix) for entry in files)
        expected = 6 if prefix.startswith("camera") else 1
        if found != expected:
            raise ValueError(
                f"{directory}: expected {expected} {prefix} files, got {found}"
            )
    return {
        "scenario": scenario,
        "town": name.split("_", 1)[0],
        "log": name,
        "view": view,
        "split": split,
        "files": files,
    }


def matches(path, spec):
    if not path.is_file() or path.stat().st_size != spec["bytes"]:
        return False
    if spec["sha256"] is None:
        return True
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(2**20), b""):
            digest.update(block)
    return digest.hexdigest() == spec["sha256"]


def download(root, spec):
    path = root / spec["path"]
    path.resolve().relative_to(root)
    if path.exists():
        if not matches(path, spec):
            raise ValueError(f"Existing file differs from official manifest: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    url = f"{HOST}/datasets/{REPO}/resolve/{REVISION}/{quote(spec['path'])}"

    def fetch():
        with urlopen(url, timeout=45) as source, partial.open("wb") as output:
            copyfileobj(source, output, 2**20)
        if not matches(partial, spec):
            raise OSError(f"Incomplete or mismatched download: {spec['path']}")

    with_retry(fetch)
    partial.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("single", "small", "paired"))
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()

    train = (SAMPLE,) if args.stage == "single" else SMALL_TRAIN
    validation = () if args.stage == "single" else SMALL_VALIDATION
    selection = [
        (scenario, name, "normal_view", split)
        for split, entries in (("train", train), ("validation", validation))
        for scenario, name in entries
    ]
    if args.stage == "paired":
        selection.append((*SAMPLE, "perturbated_view", "train"))
    root = (ROOT / "Lead_Data").resolve()
    with ThreadPoolExecutor(max_workers=6) as pool:
        logs = list(pool.map(lambda args: inspect_log(*args), selection))
        towns = {log["town"].lower() for log in logs}
        shared_paths = {
            "config.yaml",
            *(f"maps/carla/carla_{town}.arrow" for town in towns),
        }
        shared = sorted(
            (
                file_entry(entry)
                for entry in tree() + tree("maps/carla")
                if entry["path"] in shared_paths
            ),
            key=lambda entry: entry["path"],
        )
        if {entry["path"] for entry in shared} != shared_paths:
            raise ValueError("Dataset config or required town map is missing")
        files = shared + [entry for log in logs for entry in log["files"]]
        size = sum(entry["bytes"] for entry in files)
        print(
            f"{args.stage}: {len(logs)} logs, {len(files)} files, {size:,} bytes",
            flush=True,
        )
        if size > 5_000_000_000:
            raise ValueError("Selected subset exceeds 5 GB")
        list(pool.map(lambda entry: download(root, entry), files))
    manifest = {
        "repository": REPO,
        "revision": REVISION,
        "bytes": size,
        "shared_files": shared,
        "logs": logs,
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
