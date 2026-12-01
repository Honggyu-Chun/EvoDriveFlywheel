"""Run the four validators and write detached quality, scene and taxonomy evidence."""

import argparse
import collections
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import numpy as np
import pyarrow as pa
from py123d.api.map.arrow.arrow_map_api import get_lru_cached_map_api

import expert
import integrity
import scenario
import taxonomy
from raw import MANIFEST, read_json, sha256, verify, write_json
from samples import (
    ExactDataset,
    ExactScenes,
    NORMAL,
    PERTURBATED,
    check_view,
    config_for,
    loader_for,
    scene_id,
    validate_future,
    validate_sample,
)


POLICY_PATH = Path(__file__).with_name("policy.json")
STATUS_ORDER = {"PASS": 0, "REVIEW": 1, "NOT TESTED": 2, "FAIL": 3}


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    candidate = path.with_name(f".{path.name}.{uuid4().hex}")
    try:
        write_json(candidate, value)
        os.replace(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)


def rule(identity, scope, status, expected, observed, evidence, reason=None):
    return {
        "rule_id": identity,
        "rule_version": "1",
        "scope": scope,
        "status": status,
        "severity": {
            "PASS": "INFORMATIONAL",
            "REVIEW": "SOFT WARNING",
            "FAIL": "HARD FAILURE",
            "NOT TESTED": "REQUIRED EVIDENCE MISSING",
        }[status],
        "expected": expected,
        "observed": observed,
        "evidence": evidence,
        "reason": reason,
    }


def worst(checks):
    return max((row["status"] for row in checks), key=STATUS_ORDER.get)


def episode_group(spec):
    waypoints = [
        tuple(round(float(point[axis]), 1) for axis in ("x", "y", "z"))
        for point in spec["waypoints"]
    ]
    if len(waypoints) < 2:
        raise ValueError("No usable route geometry for split grouping")
    direction_independent = min(waypoints, waypoints[::-1])
    encoded = json.dumps(
        [spec["town"].removesuffix("_Opt"), direction_independent]
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def check(root, checkpoint=None):
    start = perf_counter()
    manifest = verify(root)
    policy = read_json(POLICY_PATH)
    spec = read_json(root / "scenario.json")
    result = read_json(root / manifest["result"])["_checkpoint"]["records"]
    result = result[0] if len(result) == 1 else None
    with (root / "events.jsonl").open(encoding="utf-8") as stream:
        events = [json.loads(line) for line in stream]
    ordered = [row for row in events if row["event"] == "tick"]
    ticks = {row["expert_step"] * 50_000: row for row in ordered}
    episode_checks = []
    elapsed = np.asarray([row["world_seconds"] for row in ordered], dtype=float)
    stated = np.asarray([row["delta_seconds"] for row in ordered], dtype=float)
    dt = np.diff(elapsed)
    valid_time = bool(
        len(ordered) > 2
        and len(ordered) == len(ticks)
        and (np.diff(list(ticks)) == 50_000).all()
        and (np.diff([row["frame"] for row in ordered]) == 1).all()
        and np.allclose(stated, 0.05, atol=0.0001, rtol=0)
        and np.allclose(dt, 0.05, atol=0.0001, rtol=0)
    )
    episode_checks.append(
        rule(
            "integrity.timing",
            "Episode",
            "PASS" if valid_time else "FAIL",
            "Contiguous 20 Hz world ticks with exact expert-step identity",
            {
                "world_tick_count": len(ordered),
                "distinct_expert_ticks": len(ticks),
                "world_delta_min_seconds": float(dt.min())
                if len(dt) and np.isfinite(dt).all()
                else None,
                "world_delta_max_seconds": float(dt.max())
                if len(dt) and np.isfinite(dt).all()
                else None,
            },
            "events.jsonl",
        )
    )
    views = {}
    for view in (NORMAL, PERTURBATED) if spec["perturbated"] else (NORMAL,):
        try:
            source = integrity.inspect(root, manifest, ticks, view == PERTURBATED)
            views[view] = source
            if view == NORMAL:
                world_frames = [ticks[t]["frame"] for t in source["clock"]]
                if any(b != a + 1 for a, b in zip(world_frames, world_frames[1:])):
                    raise ValueError(
                        "Non-contiguous CARLA world frames among recorded GT ticks"
                    )
            status, evidence = "PASS", source["stats"]
        except (ValueError, KeyError, FileNotFoundError, pa.ArrowException) as error:
            status, evidence = "FAIL", str(error)
            views.pop(view, None)
        if view == NORMAL:
            episode_checks.append(
                rule(
                    "integrity.normal",
                    "Episode",
                    status,
                    "Valid normal Arrow stream contract",
                    evidence,
                    manifest["normal_log"],
                )
            )
    normal = views.get(NORMAL, {})
    status, scenario_result = scenario.inspect(
        spec, list(ticks.values()), normal.get("meta", {}), result
    )
    episode_checks.append(
        rule(
            "scenario.observed",
            "Episode",
            status,
            "Configured scenario resolved in CARLA",
            scenario_result,
            "scenario.json + events.jsonl + custom.driving_meta",
        )
    )
    status, expert_result = expert.inspect(result, list(ticks.values()))
    episode_checks.append(
        rule(
            "expert.official",
            "Episode",
            status,
            "100% completion, no safety infraction",
            expert_result,
            manifest["result"],
        )
    )
    intervals, physical = [], {}
    if valid_time and len(normal.get("clock", [])) > 2:
        motion, physical = expert.motion(
            ticks,
            normal["acceleration"],
            normal["meta"],
            normal["clearance"],
            scenario_result,
            policy["motion_review"],
        )
        intervals = motion["intervals"]
        episode_checks.append(
            rule(
                "expert.motion",
                "Episode",
                "REVIEW" if intervals else "PASS",
                policy["motion_review"],
                motion,
                "CARLA ticks + Arrow ego/object GT",
            )
        )
    scenes = []
    label_start = perf_counter()
    if normal:
        config = (
            config_for(root) if checkpoint is None else config_for(root, checkpoint)
        )
        try:
            loader = loader_for(
                root, manifest, config, perturbated=PERTURBATED in views
            )
            indices = {
                time: i for i, (_, time) in enumerate(loader.scenes.anchor_keys())
            }
        except RuntimeError as error:
            if "no scenes under" not in str(error):
                raise
            loader, indices = None, {}
        end = max(normal["clock"])
        log = normal["log"]
        map_api = get_lru_cached_map_api(root / manifest["map"])
        lane_cache = {}

        def find_lane(tick):
            frame = tick["frame"]
            if frame not in lane_cache:
                lane_cache[frame] = taxonomy.match_lane(map_api, tick)
            return lane_cache[frame]

        for anchor in normal["anchors"]:
            for view in (NORMAL, PERTURBATED) if spec["perturbated"] else (NORMAL,):
                view_data = views.get(view, {})
                identity = scene_id(spec["episode_id"], log, anchor, view)
                sensor_errors = view_data.get("errors", {}).get(anchor, [])
                if anchor not in view_data.get("anchors", []):
                    sensor_errors = [
                        *sensor_errors,
                        "No exact available anchor for this view",
                    ]
                checks = [
                    rule(
                        "integrity.anchor",
                        "View",
                        "FAIL" if sensor_errors else "PASS",
                        "Six complete aligned camera observations",
                        sensor_errors,
                        manifest["normal_log"],
                    )
                ]
                future_error = None
                if anchor + 2_000_000 > end:
                    structural, sample_status, reason = (
                        True,
                        "NOT TESTED",
                        "Future two-second window extends past log end",
                    )
                elif anchor not in indices or sensor_errors:
                    structural, sample_status, reason = (
                        False,
                        "FAIL",
                        "Anchor fails official loader or sensor contract",
                    )
                else:
                    structural = False
                    try:
                        index = indices[anchor]
                        check_view(loader, index, view, (log, anchor))
                        if loader.scenes[index].log_name != log:
                            raise ValueError(
                                "Official Scene metadata log name disagrees with the exact ID"
                            )
                        dataset = ExactDataset(
                            config, ExactScenes([(identity, loader, index, view)])
                        )
                        sample = dataset[0]
                        validate_sample(sample, config)
                        future_error = validate_future(
                            sample, config, ticks, normal["meta"], anchor
                        )
                        sample_status, reason = "PASS", None
                    except (
                        ValueError,
                        KeyError,
                        AssertionError,
                        RuntimeError,
                        TypeError,
                    ) as error:
                        sample_status, reason = (
                            "FAIL",
                            f"{type(error).__name__}: {error}",
                        )
                checks.append(
                    rule(
                        "training.sample",
                        "View",
                        sample_status,
                        "Official TFv6 feature and label sample",
                        {
                            "anchor_us": anchor,
                            "future_position_max_error_m": future_error,
                        },
                        "Official SceneLoader and TransfuserDataset",
                        reason,
                    )
                )
                warnings = view_data.get("warnings", {}).get(anchor, [])
                if warnings:
                    checks.append(
                        rule(
                            "integrity.image",
                            "View",
                            "REVIEW",
                            "Image and recorded actor visibility are consistent",
                            warnings,
                            "Encoded camera images + box_attributes",
                        )
                    )
                nearby = [
                    entry
                    for entry in intervals
                    if entry["start_us"] - 125_000
                    <= anchor
                    <= entry["end_us"] + 125_000
                ]
                if nearby and not structural:
                    checks.append(
                        rule(
                            "expert.motion_interval",
                            "Anchor",
                            "REVIEW",
                            "Review-window measurements within proposed thresholds",
                            nearby,
                            "CARLA ticks + Arrow ego/object GT",
                        )
                    )
                tag = taxonomy.classify(
                    anchor,
                    view,
                    ticks,
                    normal["meta"],
                    scenario_result,
                    policy,
                    find_lane,
                )
                if "physical" in tag:
                    distance = normal["clearance"].get(anchor, {})
                    tag["physical"].update(physical.get(anchor, {}))
                    acceleration = tag["physical"].get("accel_mps2")
                    if acceleration is not None:
                        tag["physical"]["decel_mps2"] = max(0.0, -acceleration)
                    tag["physical"]["heading_change_deg"] = tag["surrounding"][
                        "evidence"
                    ].get("heading_degrees_carla")
                    tag["physical"]["clearance_m"] = distance.get("tracked", {}).get(
                        "distance_m"
                    )
                    tag["physical"]["clearance_context"] = distance
                    tag["environment"]["road_user_counts_45m"] = distance.get(
                        "road_user_counts", {}
                    )
                    tag["environment"]["road_geometry"] = (
                        "Junction"
                        if tag["surrounding"]["evidence"].get("junction")
                        else "Curve"
                        if tag["surrounding"]["lateral"] == "Curve Following"
                        else "Straight"
                        if tag["surrounding"]["lateral"] == "Straight"
                        else "Unknown"
                    )
                scenes.append(
                    {
                        "id": identity,
                        "log": log,
                        "anchor_us": anchor,
                        "view": view,
                        "checks": checks,
                        "status": worst(checks),
                        "structural_exclusion": structural,
                        "taxonomy": tag,
                    }
                )
    return {
        "schema": 1,
        "collection_id": spec["collection_id"],
        "episode_id": spec["episode_id"],
        "source_hash": sha256(root / MANIFEST),
        "source_bytes": sum(file["bytes"] for file in manifest["files"].values()),
        "group": episode_group(spec),
        "spec": spec,
        "policy_sha256": sha256(POLICY_PATH),
        "quality_version": policy["quality_version"],
        "taxonomy_version": policy["taxonomy_version"],
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "episode_status": worst(episode_checks),
        "episode_checks": episode_checks,
        "review_intervals": intervals,
        "behavior_events": taxonomy.events(scenario_result, ticks),
        "scenes": scenes,
        "counts": dict(collections.Counter(item["status"] for item in scenes)),
        "labels_wall_seconds": perf_counter() - label_start,
        "wall_seconds": perf_counter() - start,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("collection", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--checkpoint", type=Path)
    args = cli.parse_args()
    report = check(args.collection.resolve(), args.checkpoint)
    atomic_json(args.output, report)
    print(
        json.dumps(
            {
                key: report[key]
                for key in ("collection_id", "episode_status", "counts", "wall_seconds")
            }
        )
    )


if __name__ == "__main__":
    main()
