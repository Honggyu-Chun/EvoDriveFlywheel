"""CPU-only review media derived from sealed, exact-time camera observations."""

import argparse
from collections import Counter
from fractions import Fraction
import fcntl
import hashlib
from io import BytesIO
import json
from math import atan2, degrees, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from lead.api.py123d_log_api import CARLA_LINCOLN_MKZ_2020_METADATA
import numpy as np
from PIL import Image, ImageDraw
from py123d.common.utils.msgpack_utils import msgpack_decode_with_numpy

from integrity import ANCHOR_US, TICK_US, read_arrow
from raw import COLLECTION_ID, confined, read_json, verify, write_json
from samples import NORMAL, PERTURBATED

CAMERAS = ("pcam_l0", "pcam_f0", "pcam_r0", "pcam_l1", "pcam_b0", "pcam_r1")
VIEWS = (NORMAL, PERTURBATED)
SCHEMA = 2
CELL = 288
CLOCK = Fraction(1, 1_000_000)


def directory(root, report, quality, view):
    if view not in VIEWS or not any(row["view"] == view for row in report["scenes"]):
        raise ValueError("이 주행에 선택한 유형의 기록이 없습니다.")
    digest = hashlib.sha256(
        f'{SCHEMA}/{report["source_hash"]}/{quality}/{view}'.encode()
    ).hexdigest()
    return confined(root, "review_media", report["collection_id"], view, digest)


def unique_rows(table, name):
    times = table[f"{name}.timestamp_us"].to_pylist()
    counts = Counter(times)
    return {time: index for index, time in enumerate(times) if counts[time] == 1}


def arrow_fields(folder, name, *fields):
    table = read_arrow(confined(folder, f"{name}.arrow"))
    columns = [table[f"{name}.{field}"] for field in fields]
    return {
        time: tuple(col[index].as_py() for col in columns)
        for time, index in unique_rows(table, name).items()
    }


def scalar(value, digits=4):
    if isinstance(value, (int, float, np.number)) and isfinite(value):
        return round(float(value), digits)
    return None


def polyline(meta, key, xy):
    if key not in meta:
        return []
    route = np.asarray(meta[key])[:, :2]
    near = int(np.argmin(np.linalg.norm(route - xy, axis=1))) if len(route) else 0
    window = route[max(0, near - 5):near + 65]
    return np.round(window[np.isfinite(window).all(axis=1)], 3).tolist()


def actor_boxes(boxes, tracks, labels, position):
    nearby = []
    for box, actor, label in zip(boxes, tracks, labels, strict=True):
        x, y, z, w, qx, qy, qz, length, width, _ = box
        distance = (x - position[0]) ** 2 + (-y - position[1]) ** 2
        if distance > 45 ** 2 or abs(z - position[2]) > 4 or not all(map(isfinite, box)):
            continue
        yaw = -degrees(atan2(2 * (w * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz)))
        nearby.append((distance, [str(actor), label, scalar(x), scalar(-y),
                                  scalar(yaw, 2), scalar(length, 2), scalar(width, 2)]))
    return [box for _, box in sorted(nearby, key=lambda item: item[0])[:30]]


def same_lane_timing(tick, speed, heading):
    ego = tick["ego"]
    candidates = []
    if speed > 0.5:
        for lead in tick.get("stopped_leads", []):
            if (lead["road_id"], lead["lane_id"]) != (ego["road_id"], ego["lane_id"]):
                continue
            gap = (np.asarray(lead["position"][:2]) - ego["position"][:2]) @ heading
            if gap > 0:
                candidates.append((gap, lead))
    if not candidates:
        return None, None
    gap, lead = min(candidates, key=lambda pair: pair[0])
    closing = speed - np.asarray(lead["velocity"][:2]) @ heading
    return scalar(gap / speed), scalar(gap / closing) if closing > 0.5 else None


def telemetry(raw, folder, anchors):
    meta_data = arrow_fields(folder, "custom.driving_meta", "data")
    dynamics = arrow_fields(folder, "ego_state_se3", "dynamic_state_se3")
    boxes = arrow_fields(folder, "box_detections_se3", "bounding_box_se3", "track_token", "label")
    ticks, paths = [], {}
    anchors = set(anchors)
    previous = None
    with confined(raw, "events.jsonl").open(encoding="utf-8") as source:
        for line in source:
            tick = json.loads(line)
            if tick["event"] != "tick":
                continue
            time = tick["expert_step"] * TICK_US
            ego = tick["ego"]
            position = ego["position"]
            meta = msgpack_decode_with_numpy(meta_data[time][0]) if time in meta_data else {}
            acceleration = dynamics.get(time, ([],))[0][3:6]
            yaw = np.deg2rad(ego["yaw"])
            heading = np.array([np.cos(yaw), np.sin(yaw)])
            speed = np.linalg.norm(ego["velocity"][:2])
            along = np.asarray([acceleration[0], -acceleration[1]]) @ heading if acceleration else None
            headway, ttc = same_lane_timing(tick, speed, heading)
            jerk = None
            if along is not None and previous is not None and time - previous[0] == TICK_US:
                jerk = (along - previous[1]) / (TICK_US / 1_000_000)
            previous = (time, along) if along is not None else None
            actor = meta.get("speed_reduced_by_obj_id")
            targets = boxes.get(time)
            ticks.append({
                "t": time, "frame": tick["frame"], "xy": [scalar(v) for v in position[:2]],
                "yaw": scalar(ego["yaw"]), "speed": scalar(speed),
                "target": scalar(meta.get("target_speed")), "throttle": scalar(meta.get("throttle")),
                "brake": meta.get("brake") if isinstance(meta.get("brake"), bool) else scalar(meta.get("brake")),
                "accel": scalar(along), "route_error": scalar(meta.get("distance_ego_to_route")),
                "actor": int(actor) if actor not in (None, -1) else None,
                "jerk": scalar(jerk), "headway": headway, "ttc": ttc,
                "boxes": actor_boxes(*targets, position) if targets else [],
            })
            if time in anchors:
                paths[str(time)] = [polyline(meta, key, position[:2]) for key in ("route_original", "route")]
    vehicle = CARLA_LINCOLN_MKZ_2020_METADATA
    return {
        "ticks": sorted(ticks, key=lambda tick: tick["t"]),
        "paths": paths,
        "vehicle": {"length": vehicle.length, "width": vehicle.width},
    }


def encode(path, tables, frames):
    import av

    with av.open(str(path), "w", options={"movflags": "+faststart", "video_track_timescale": "1000000"}) as output:
        stream = output.add_stream("libx264", rate=4)
        stream.width, stream.height = CELL * 3, CELL * 2
        stream.pix_fmt = "yuv420p"
        stream.time_base = stream.codec_context.time_base = CLOCK
        stream.codec_context.thread_count = 2
        stream.options = {"preset": "veryfast", "crf": "21", "bf": "0", "tune": "zerolatency"}
        intervals = {
            frame["pts_us"]: frame["duration_us"] for frame in frames
        }

        def mux(packets):
            for packet in packets:
                if packet.time_base != CLOCK:
                    raise ValueError("Video encoder did not preserve the microsecond clock.")
                packet.duration = intervals[packet.pts]
                output.mux(packet)

        for item in frames:
            canvas = Image.new("RGB", (stream.width, stream.height))
            draw = ImageDraw.Draw(canvas)
            for index, (camera, data, rows) in enumerate(tables):
                x, y = index % 3 * CELL, index // 3 * CELL
                with Image.open(BytesIO(data[rows[item["anchor_us"]]].as_py())) as image:
                    canvas.paste(image.convert("RGB").resize((CELL, CELL), Image.Resampling.LANCZOS), (x, y))
                draw.rectangle((x + 5, y + 5, x + 34, y + 20), fill="#141b24")
                draw.text((x + 8, y + 7), camera.removeprefix("pcam_").upper(), fill="white")
            frame = av.VideoFrame.from_image(canvas)
            frame.pts, frame.time_base = item["pts_us"], CLOCK
            mux(stream.encode(frame))
        mux(stream.encode())


def build(root, report, quality, view):
    """Publish a complete media bundle atomically, including across processes."""
    target = directory(root, report, quality, view)
    target.parent.mkdir(parents=True, exist_ok=True)
    with confined(target.parent, ".generation.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.is_dir():
            return
        started = perf_counter()
        raw = confined(root, "raw", report["collection_id"])
        manifest = verify(raw, report["source_hash"])
        normal = Path(manifest["normal_log"])
        log = normal if view == NORMAL else Path("logs", view, *normal.parts[2:])
        folder = confined(raw, *log.parts)
        cameras = []
        for camera in CAMERAS:
            name = f"camera.{camera}"
            table = read_arrow(confined(folder, f"{name}.arrow"))
            cameras.append((camera, table[f"{name}.data"], unique_rows(table, name)))
        anchors = sorted(set.intersection(*(set(rows) for _, _, rows in cameras)))
        if not anchors:
            raise ValueError("같은 시각에 관측된 카메라 6대의 RGB 프레임이 없습니다.")
        scenes = {
            row["anchor_us"]: row for row in report["scenes"] if row["view"] == view
        }
        # Extra or missing observations remain visible as a timeline gap. The
        # exact scene is available for review only when it exists in the report.
        frames = [
            {"anchor_us": time, "pts_us": time - anchors[0],
             "duration_us": anchors[i + 1] - time if i + 1 < len(anchors) else ANCHOR_US,
             "scene_id": scenes.get(time, {}).get("id")}
            for i, time in enumerate(anchors)
        ]
        with TemporaryDirectory(dir=target.parent, prefix=".building-") as temporary:
            stage = Path(temporary)
            movie = stage / "mosaic.mp4"
            encode(movie, cameras, frames)
            data = telemetry(raw, confined(raw, *normal.parts), anchors)
            write_json(stage / "timeline.json", data)
            write_json(stage / "manifest.json", {
                "schema": SCHEMA, "collection": report["collection_id"], "view": view,
                "episode_id": report["episode_id"], "log": str(log),
                "source_hash": report["source_hash"], "quality_hash": quality,
                "origin_us": anchors[0], "observation_us": ANCHOR_US, "frames": frames,
                "duration_us": frames[-1]["pts_us"] + ANCHOR_US,
                "file_bytes": movie.stat().st_size, "generation_seconds": round(perf_counter() - started, 2),
            })
            stage.rename(target)


def manifest_for(target):
    return read_json(confined(target, "manifest.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data_root", type=Path)
    parser.add_argument("collection")
    parser.add_argument("--view", choices=VIEWS, action="append")
    args = parser.parse_args()
    root = args.data_root.resolve(strict=True)
    root.relative_to(Path(__file__).resolve().parents[1])
    if not COLLECTION_ID.fullmatch(args.collection):
        parser.error("Invalid collection ID")
    path = confined(root, "quality_reports", f"{args.collection}.json")
    report_bytes = path.read_bytes()
    report = json.loads(report_bytes)
    if report["collection_id"] != args.collection:
        parser.error("Report and collection do not match")
    quality = hashlib.sha256(report_bytes).hexdigest()
    for view in args.view or sorted({row["view"] for row in report["scenes"]}):
        build(root, report, quality, view)
        manifest = manifest_for(directory(root, report, quality, view))
        print(json.dumps({key: manifest[key] for key in (
            "collection", "view", "generation_seconds", "file_bytes", "duration_us", "quality_hash",
        )}, ensure_ascii=False))


if __name__ == "__main__":
    main()
