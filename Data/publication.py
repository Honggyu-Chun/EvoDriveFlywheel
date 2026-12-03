"""Read the immutable scene selections shared by canonical and deployed datasets."""

import json

from raw import confined, sha256


def scene_id(episode, log, time_us, view):
    return f"{episode}/{log}/{time_us}/{view}"


def read_selection(folder, manifest):
    seen, included, excluded = set(), {"train": [], "validation": []}, []
    for name in ("train", "validation", "excluded"):
        filename = f"{name}_scenes.jsonl"
        listing = confined(folder, filename)
        if listing.is_symlink() or manifest["lists"][filename]["sha256"] != sha256(
            listing
        ):
            raise ValueError(f"Mutated {name} scene list")
        rows = [
            json.loads(line)
            for line in listing.read_text(encoding="utf-8").splitlines()
        ]
        if len(rows) != manifest["lists"][filename]["rows"]:
            raise ValueError(f"Wrong number of {name} scene rows")
        for row in rows:
            source = manifest["sources"][row["collection"]]
            if row["id"] in seen or row["id"] != scene_id(
                row["episode_id"], row["log"], row["anchor_us"], row["view"]
            ):
                raise ValueError("Duplicate or malformed scene identity")
            if (
                row["episode_id"] != source["episode_id"]
                or row["split"] != source["split"]
                or (name != "excluded" and row["split"] != name)
            ):
                raise ValueError("Scene episode or split mismatch")
            if row["view"] not in ("normal_view", "perturbated_view"):
                raise ValueError("Unknown sensor view")
            seen.add(row["id"])
        if name in included:
            included[name] = rows
        else:
            excluded = rows
    return included, excluded
