"""Build review-only H.264 playback from the original Dev10 JPEGs and camera packs."""

import argparse
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

import av
import cv2
import numpy as np

from phase6_diagnostic_inputs import SealedAttempt
from phase6_export import project_source

sys.path.insert(0, str(Path(__file__).resolve().parent / "probe"))
from phase6_video import BoundedFile  # noqa: E402


TIERS = "phase6-tiers"
CLIPS = "phase6-evidence/clips.jsonl"
CAMERAS = ("rgb_1", "rgb_2", "rgb_3", "rgb_6", "rgb_5", "rgb_4")
CLOCK = ("world_frame", "simulation_time_us", "route_time_us")
INCIDENTS = {25378: "YIELD_TO_EMERGENCY_VEHICLE", 17569: "COLLISION_VEHICLE"}
H264_TIME_BASE = Fraction(1, 1000)
PACK_LIMIT = 2 * 1024**2
VIDEO_LIMIT = 16 * 1024**2


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read_rows(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def record(path, maximum):
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"unexpected source path: {path}")
    if path.stat().st_size > maximum:
        raise ValueError(f"source exceeds byte limit: {path}")
    data = path.read_bytes()
    return data, {"path": str(path), "bytes": len(data), "sha256": sha(data)}


def exact_clock(row):
    values = tuple(row[key] for key in CLOCK)
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError("invalid native clock")
    return values


def index_clocks(rows):
    if not rows or len(rows) > 1024:
        raise ValueError("empty or oversized source index")
    values = [exact_clock(row) for row in rows]
    if any(not all(x < y for x, y in zip(a, b)) for a, b in zip(values, values[1:])):
        raise ValueError("source clocks are repeated or reversed")
    return {key[0]: row for key, row in zip(values, rows, strict=True)}


def mux_review(target, data_rows, dimensions):
    origin = data_rows[0][0]["simulation_time_us"]
    width, height = dimensions
    pending = target.with_suffix(".partial")
    with pending.open("x+b") as stream:
        with av.open(
            BoundedFile(stream, VIDEO_LIMIT),
            "w",
            format="mp4",
            options={"movflags": "+faststart"},
        ) as output:
            video = output.add_stream("libx264", rate=4)
            video.width, video.height, video.pix_fmt = width, height, "yuv420p"
            video.codec_context.time_base = H264_TIME_BASE
            video.codec_context.thread_count = 1
            video.codec_context.max_b_frames = 0
            video.options = {"preset": "veryfast", "crf": "18"}
            for row, payload in data_rows:
                decoded = cv2.imdecode(
                    np.frombuffer(payload, np.uint8), cv2.IMREAD_COLOR
                )
                if decoded is None or decoded.shape != (height, width, 3):
                    raise ValueError(
                        f"unreadable or unexpected JPEG at World Frame {row['world_frame']}"
                    )
                frame = av.VideoFrame.from_ndarray(decoded, format="bgr24")
                pts = (
                    Fraction(row["simulation_time_us"] - origin, 1000000)
                    / H264_TIME_BASE
                )
                if pts.denominator != 1:
                    raise ValueError(
                        "the observed source clock cannot be preserved on this time base"
                    )
                frame.pts, frame.time_base = int(pts), H264_TIME_BASE
                for packet in video.encode(frame):
                    output.mux(packet)
            for packet in video.encode():
                output.mux(packet)
    mapping = []
    with av.open(str(pending), "r") as reopened:
        stream = reopened.streams.video[0]
        for decoded, (row, payload) in zip(
            reopened.decode(stream), data_rows, strict=True
        ):
            expected = Fraction(row["simulation_time_us"] - origin, 1000000)
            if (
                decoded.pts * decoded.time_base != expected
                or (decoded.width, decoded.height) != dimensions
            ):
                raise ValueError(
                    "decoded H.264 PTS or dimensions disagree with the source"
                )
            mapping.append(
                {
                    **row,
                    "source_jpeg_sha256": sha(payload),
                    "display_pts": decoded.pts,
                    "display_time_base": str(decoded.time_base),
                }
            )
    pending.replace(target)
    _, artifact = record(target, VIDEO_LIMIT)
    return {
        "asset": artifact,
        "codec": "H.264",
        "size_px": dimensions,
        "source_simulation_origin_us": origin,
        "frames": len(mapping),
        "frame_map": mapping,
    }


def replay(project, attempt, bundle, digest, output):
    project, attempt, output = map(Path, (project, attempt, output))
    attempt = project_source(project, attempt)
    output = project_source(project, output)
    seal = SealedAttempt.open(project, Path(bundle), digest)
    route = seal.identity["route_id"]
    if (
        route not in INCIDENTS
        or attempt.name != seal.identity["attempt_id"]
        or attempt.parent.name != str(route)
        or attempt.parent.parent.parent.name != seal.identity["evaluation_batch_id"]
        or output.exists()
        or not output.is_relative_to(project / "CARLA/runs")
        or any(
            output.is_relative_to(p) or p.is_relative_to(output)
            for p in (attempt, seal.path)
        )
        or "attempts" in output.relative_to(project).parts
        or "sealed" in output.relative_to(project).parts
    ):
        raise ValueError(
            "expected the original incident Attempt and a new separate review output"
        )
    raw_meta, _ = record(attempt / "attempt.json", 4096)
    if sha(raw_meta) != seal.manifest["files"]["attempt.json"]["sha256"]:
        raise ValueError("raw Attempt metadata differs from the supplied seal")

    overview = read_rows(seal.path / TIERS / "route-frames.jsonl")
    frame_by_world = index_clocks(overview)
    (clip,) = read_rows(seal.path / CLIPS)
    event = clip["signal"]
    if (
        event["event_type"] != INCIDENTS[route]
        or clip["clip_id"] != sha(clip["event_id"].encode())
        or event["event_id"] != clip["event_id"]
    ):
        raise ValueError("unexpected preserved incident identity")
    front_by_frame = index_clocks(clip["pts"])
    observed = {
        row["world_frame"]: row for row in seal.journal("phase6/observations.jsonl")
    }
    overview_rows = []
    for row in overview:
        world, sim, route = exact_clock(row)
        if row["path"] != f"{world}.jpg" or exact_clock(observed[world]) != (
            world,
            sim,
            route,
        ):
            raise ValueError("overview source does not map to the sealed Observation")
        raw, facts = record(seal.path / TIERS / "route-jpeg" / row["path"], 48 * 1024)
        if facts["sha256"] != row["sha256"] or facts["bytes"] != row["bytes"]:
            raise ValueError("overview JPEG identity differs from the sealed index")
        overview_rows.append(
            (
                {
                    **dict(zip(CLOCK, (world, sim, route))),
                    "observation_id": row["capture"]["observation_id"],
                    "sensor_clocks": {
                        tag: {
                            k: val.get(k)
                            for k in ("state", "sensor_frame", "sensor_time_us")
                        }
                        for tag, val in row["capture"]["cameras"].items()
                    },
                    "missing_tiles": row["capture"]["missing_tiles"],
                },
                raw,
            )
        )

    pres = attempt / TIERS / "camera-packs"
    raw_packs = sorted(pres.iterdir())
    packs = {}
    for p in raw_packs:
        match = re.fullmatch(rf"{clip['clip_id']}-(\d+)\.frame", p.name)
        if match is None or int(match[1]) in packs:
            raise ValueError("unexpected or ambiguous source pack")
        packs[int(match[1])] = p
    if not (0 < len(packs) <= 128) or packs.keys() != front_by_frame.keys():
        raise ValueError(
            "the preserved packs need one verified front-reference frame per pack"
        )
    camera_rows = {tag: [] for tag in CAMERAS}
    pack_records = []
    for world, jpeg in front_by_frame.items():
        source = frame_by_world[world]
        clock = exact_clock(source)
        if exact_clock(jpeg) != clock:
            raise ValueError("the paired overview and front evidence clocks differ")
        path = packs[world]
        _, facts = record(path, PACK_LIMIT)
        with ZipFile(path) as pack:
            names = pack.namelist()
            required = {f"{tag}.jpg" for tag in CAMERAS}
            if len(names) != len(set(names)) or not required <= set(
                names
            ) <= required | {"model-rgb.png"}:
                raise ValueError("unknown or incomplete preserved camera members")
            listed = {}
            for name in names:
                cap = 1024**2 if name.endswith(".png") else 160 * 1024
                if pack.getinfo(name).file_size > cap:
                    raise ValueError("camera member exceeds source budget")
                raw = pack.read(name)
                listed[name] = {"bytes": len(raw), "sha256": sha(raw)}
                if name.endswith(".png"):
                    continue
                tag = name.removesuffix(".jpg")
                native = source["capture"]["cameras"][tag]
                if (
                    native["state"] != "observed"
                    or native["sensor_frame"] != world
                    or abs(native["sensor_time_us"] - clock[1]) > 1
                ):
                    raise ValueError("camera sensor clock is absent or disagrees")
                camera_rows[tag].append(
                    (
                        dict(zip(CLOCK, clock))
                        | {
                            "observation_id": source["capture"]["observation_id"],
                            "sensor_tag": tag,
                            "sensor_frame": native["sensor_frame"],
                            "sensor_time_us": native["sensor_time_us"],
                            "pack_sha256": facts["sha256"],
                            "pack_member": name,
                            "official_front_video_pts": jpeg["pts"],
                            "official_front_video_time_base": jpeg["pts_time_base"],
                        },
                        raw,
                    )
                )
        pack_records.append({**facts, **dict(zip(CLOCK, clock)), "members": listed})

    output.mkdir(mode=0o700)
    overview_display = mux_review(output / "overview.mp4", overview_rows, (384, 256))
    camera_displays = {
        tag: mux_review(output / f"{tag}.mp4", records, (384, 384))
        for tag, records in camera_rows.items()
    }
    result = {
        "schema": "phase6-preserved-tier-replay/v1",
        "identity": seal.identity,
        "source_kind": "carla_evaluation_derived_review",
        "data_role": "evaluation_only",
        "source_seal": {"path": str(seal.path), "manifest_sha256": seal.sha256},
        "source_tier_status": seal.manifest["files"][TIERS + "/status.json"],
        "source_calibration": seal.manifest["files"][TIERS + "/calibration.json"],
        "origin": "overview JPEGs from verified seal; native-size JPEGs from original unsealed packs matched by frozen path and a sealed same-frame reference",
        "incident": {
            **event,
            "requested_start_route_time_us": clip["requested_start_route_time_us"],
            "requested_end_route_time_us_exclusive": clip[
                "requested_end_route_time_us_exclusive"
            ],
            "actual_first_route_time_us": clip["actual_first_route_time_us"],
            "actual_last_route_time_us": clip["actual_last_route_time_us"],
            "official_front_clip_partial_reasons": clip["partial_reasons"],
        },
        "not_recovered": {
            "native_camera_clips_index": "the original tier finalization left no index; per-camera sensor clocks come from the sealed same-frame overview",
            "native_detail_metadata": "per-frame detail context and exact original exception were not persisted with the packs",
            "time_after_last_native_sample": "no observed frames remain past the finalized route",
        },
        "overview": overview_display,
        "camera_displays": camera_displays,
        "source_camera_packs": pack_records,
        "synthetic_frames": 0,
        "repeated_frames": 0,
    }
    path = output / "replay.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("project", "attempt", "bundle", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--seal-sha256", required=True)
    args = parser.parse_args()
    print(
        replay(args.project, args.attempt, args.bundle, args.seal_sha256, args.output)
    )


if __name__ == "__main__":
    main()
