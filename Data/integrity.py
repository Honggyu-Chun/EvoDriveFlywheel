"""Check Arrow IPC, clock alignment, camera observations and recorded GT."""

import collections
from pathlib import Path

import numpy as np
import pyarrow as pa
from lead.common.image_decoders import decode_jpeg, decode_png
from lead.api.py123d_log_api import (
    CARLA_LINCOLN_MKZ_2020_METADATA,
    CarlaBoxDetectionLabel,
)
from py123d.api.map.arrow.arrow_map_api import get_lru_cached_map_api
from py123d.common.utils.msgpack_utils import msgpack_decode_with_numpy
from py123d.datatypes.vehicle_state.ego_state_metadata import imu_se3_to_center_se3
from py123d.geometry import BoundingBoxSE2, BoundingBoxSE3, PoseSE3
from scipy.spatial.transform import Rotation


CAMERAS = ("pcam_l0", "pcam_f0", "pcam_r0", "pcam_r1", "pcam_b0", "pcam_l1")
IMAGE_TYPES = ("camera", "camera_depth", "camera_semantic", "camera_instance")
GT = (
    "ego_state_se3",
    "box_detections_se3",
    "traffic_light_detections",
    "custom.driving_meta",
    "lidar.lidar_top",
)
TICK_US = 50_000
ANCHOR_US = 250_000


def read_arrow(path):
    with pa.memory_map(str(path)) as handle:
        return pa.ipc.open_file(handle).read_all()


def times(table, name):
    return table[f"{name}.timestamp_us"].to_numpy()


def valid_pose_rows(rows):
    return np.isfinite(rows).all(axis=1) & np.isclose(
        np.linalg.norm(rows[:, 3:], axis=1), 1, atol=1e-4
    )


def check_pose(rows):
    return valid_pose_rows(rows).all()


def camera_calibration(table, camera, camera_poses, imu_poses):
    metadata = msgpack_decode_with_numpy(table.schema.metadata[b"metadata"])
    metadata = metadata.get("camera_metadata", metadata)
    intrinsics = np.asarray(metadata["intrinsics"])
    relative = np.asarray(metadata["camera_to_imu_se3"], dtype=float)
    if (
        metadata.get("camera_name") != f"CameraID.{camera.upper()}"
        or (metadata["width"], metadata["height"]) != (384, 384)
        or intrinsics.shape != (5,)
        or not np.isfinite(intrinsics).all()
        or min(intrinsics[:2]) <= 0
        or relative.shape != (7,)
        or not check_pose(relative[None, :])
    ):
        raise ValueError(f"Invalid camera intrinsics or extrinsics: {camera}")
    imu = Rotation.from_quat(np.roll(imu_poses[:, 3:], -1, axis=1))
    expected_pos = imu_poses[:, :3] + imu.apply(relative[:3])
    expected_rot = imu * Rotation.from_quat(np.roll(relative[3:], -1))
    valid = valid_pose_rows(camera_poses)
    actual = camera_poses[valid]
    observed_rot = (
        Rotation.from_quat(np.roll(actual[:, 3:], -1, axis=1)) if len(actual) else None
    )
    if observed_rot is not None:
        dislocated = (
            ~np.isclose(expected_pos[valid], actual[:, :3], atol=1e-4, rtol=0).all(
                axis=1
            )
        ) | ((expected_rot[valid].inv() * observed_rot).magnitude() > 1e-4)
        valid[valid.copy()] = ~dislocated
    return metadata, valid


def inspect_gt(root, manifest, folder, anchors):
    light_key = "traffic_light_detections"
    lights = read_arrow(folder / f"{light_key}.arrow")
    measured_lanes = {
        lane for tick in lights[f"{light_key}.lane_id"].to_pylist() for lane in tick
    }
    map_api = get_lru_cached_map_api(root / manifest["map"])
    if measured_lanes.difference(map_api.get_all_map_object_ids_in_layer("lane")):
        raise ValueError(
            "Traffic light GT references a lane absent from the collection map"
        )
    key = "box_detections_se3"
    boxes = read_arrow(folder / f"{key}.arrow")
    poses = read_arrow(folder / "ego_state_se3.arrow")[
        "ego_state_se3.imu_se3"
    ].to_pylist()
    actor_classes = {
        CarlaBoxDetectionLabel.CAR.value,
        CarlaBoxDetectionLabel.WALKER.value,
        CarlaBoxDetectionLabel.BICYCLE.value,
        CarlaBoxDetectionLabel.STATIC.value,
        CarlaBoxDetectionLabel.STATIC_PROP_CAR.value,
    }
    ego_meta = CARLA_LINCOLN_MKZ_2020_METADATA
    clearance = {}
    total = 0
    for timestamp, box_list, ids, labels, counts, pose in zip(
        times(boxes, key),
        boxes[f"{key}.bounding_box_se3"].to_pylist(),
        boxes[f"{key}.track_token"].to_pylist(),
        boxes[f"{key}.label"].to_pylist(),
        boxes[f"{key}.num_lidar_points"].to_pylist(),
        poses,
        strict=True,
    ):
        array = np.asarray(box_list, dtype=np.float64).reshape(-1, 10)
        if not (
            len(ids) == len(set(ids)) == len(array) == len(labels) == len(counts)
        ) or not check_pose(array[:, :7]):
            raise ValueError(f"Invalid object GT identity or pose at {timestamp} µs")
        if (
            not np.isfinite(array[:, 7:]).all()
            or (array[:, 7:] <= 0).any()
            or any(value is not None and value < -1 for value in counts)
        ):
            raise ValueError(
                f"Invalid size or LiDAR visibility count at {timestamp} µs"
            )
        total += len(array)
        if timestamp not in anchors or not len(array):
            continue
        ego = imu_se3_to_center_se3(PoseSE3.from_array(np.asarray(pose)), ego_meta)
        ego_shape = BoundingBoxSE2(
            ego.pose_se2, ego_meta.length, ego_meta.width
        ).shapely_polygon
        closest = {}
        counts_by_class = collections.Counter()
        for row, actor, category in zip(array, ids, labels, strict=True):
            if actor == "ego_vehicle" or category not in actor_classes:
                continue
            if (
                abs(row[2] - ego.z) > (row[9] + ego_meta.height) / 2
                or np.linalg.norm(row[:2] - ego.array[:2]) > 45
            ):
                continue
            source = (
                "map_static"
                if category == CarlaBoxDetectionLabel.STATIC_PROP_CAR.value
                or (actor.isdigit() and int(actor) >= 100_000_000)
                else "tracked"
            )
            if source == "tracked" and category in (
                CarlaBoxDetectionLabel.CAR.value,
                CarlaBoxDetectionLabel.WALKER.value,
                CarlaBoxDetectionLabel.BICYCLE.value,
            ):
                counts_by_class[CarlaBoxDetectionLabel(category).name] += 1
            footprint = BoundingBoxSE3.from_array(row).bounding_box_se2.shapely_polygon
            distance = float(footprint.distance(ego_shape))
            if source not in closest or distance < closest[source]["distance_m"]:
                closest[source] = {
                    "actor_id": actor,
                    "distance_m": distance,
                    "vertical_center_gap_m": float(abs(row[2] - ego.z)),
                    "overlap_m2": float(footprint.intersection(ego_shape).area)
                    if distance == 0
                    else 0.0,
                }
        clearance[int(timestamp)] = {
            **closest,
            "road_user_counts": dict(counts_by_class),
            "horizontal_bound_m": 45,
        }
    return clearance, {
        "checked_boxes": total,
        "traffic_light_lanes_matched": len(measured_lanes),
    }


def inspect(root, manifest, ticks, perturbated=False):
    log = Path(manifest["normal_log"])
    if perturbated:
        log = Path("logs/perturbated_view").joinpath(*log.parts[2:])
    folder = root / log
    sync = read_arrow(folder / "sync.arrow")
    clock = times(sync, "sync")
    interval = ANCHOR_US if perturbated else TICK_US
    if len(clock) == 0 or not np.all(np.diff(clock) == interval):
        raise ValueError(f"Missing, duplicate or non-monotone sync ticks in {log}")
    per_tick = set((GT if not perturbated else ("ego_state_se3",))) | {
        "radar.radar_merged"
    }
    camera_streams = {f"{kind}.{camera}" for kind in IMAGE_TYPES for camera in CAMERAS}
    required = camera_streams | per_tick
    if missing := required.difference(sync.column_names):
        raise ValueError(f"Missing required streams: {sorted(missing)}")
    anchor_time = None
    errors = collections.defaultdict(list)
    warnings = collections.defaultdict(list)
    stats = collections.Counter()
    meta = {}
    instance_pixels = collections.defaultdict(collections.Counter)
    calibration = {}
    states = read_arrow(folder / "ego_state_se3.arrow")
    state_clock = times(states, "ego_state_se3")
    all_imu = np.asarray(states["ego_state_se3.imu_se3"].to_pylist())
    dynamics = np.asarray(states["ego_state_se3.dynamic_state_se3"].to_pylist())
    for name in sync.column_names:
        if name.startswith("sync."):
            continue
        table = read_arrow(folder / f"{name}.arrow")
        time = times(table, name)
        if (
            not len(time)
            or not np.isfinite(time).all()
            or not np.all(np.diff(time) > 0)
        ):
            raise ValueError(
                f"Unsorted, empty or duplicate stream timestamps in {name}"
            )
        if name in per_tick and not np.array_equal(clock, time):
            raise ValueError(f"{name} lacks exact tick coverage")
        indices = sync[name].to_pylist()
        expected = np.searchsorted(time, clock, side="right") - 1
        if name in camera_streams:
            expected[~np.isin(clock, time)] = -1
        for index, desired, timestamp in zip(indices, expected, clock, strict=True):
            if index != (int(desired) if desired >= 0 else None):
                raise ValueError(
                    f"{name} invalid sync index {index} at {timestamp}, expected {desired}"
                )
        if name == "ego_state_se3":
            pose = np.asarray(table[f"{name}.imu_se3"].to_pylist())
            velocity = np.asarray(table[f"{name}.dynamic_state_se3"].to_pylist())
            if not check_pose(pose) or not np.isfinite(velocity).all():
                raise ValueError("Invalid ego quaternion, pose or dynamics")
        if name == "custom.driving_meta":
            meta = {
                int(t): msgpack_decode_with_numpy(value.as_py())
                for t, value in zip(time, table[f"{name}.data"], strict=True)
            }
        if name not in camera_streams:
            continue
        if not np.all(np.diff(time) == ANCHOR_US) or not np.isin(time, clock).all():
            raise ValueError(f"Camera cadence inconsistent with sync: {name}")
        if anchor_time is not None and not np.array_equal(anchor_time, time):
            raise ValueError(f"Camera anchors disagree: {name}")
        anchor_time = time
        camera_poses = np.asarray(table[f"{name}.camera_to_global_se3"].to_pylist())
        kind, camera = name.split(".")
        match = np.searchsorted(state_clock, time)
        if (match >= len(state_clock)).any() or not np.array_equal(
            state_clock[match], time
        ):
            raise ValueError(f"Missing calibrated IMU frame: {name}")
        config, valid = camera_calibration(table, camera, camera_poses, all_imu[match])
        if calibration.setdefault(camera, config) != config:
            raise ValueError(f"Camera calibration differs between modalities: {camera}")
        stats["calibrated_camera_frames"] += int(valid.sum())
        for timestamp in time[~valid]:
            errors[int(timestamp)].append(f"{name}: calibrated camera pose mismatch")
        index = CAMERAS.index(camera) + 1
        tag = {
            "camera": "rgb",
            "camera_depth": "depth",
            "camera_semantic": "instance",
            "camera_instance": "instance",
        }[kind] + f"_{index}"
        if perturbated:
            tag += "_perturbated"
        decoder = decode_jpeg if kind == "camera" else decode_png
        previous = None
        previous_position = None
        for timestamp, entry in zip(time, table[f"{name}.data"], strict=True):
            timestamp = int(timestamp)
            row = ticks.get(timestamp)
            if row is None or row["sensor_frames"].get(tag) != row["frame"]:
                errors[timestamp].append(f"{tag} not aligned with simulator frame")
            try:
                payload = entry.as_py()
                image = decoder(payload)
                expected_shape = (384, 384, 3) if kind == "camera" else (384, 384)
                if image.shape != expected_shape or not np.issubdtype(
                    image.dtype, np.unsignedinteger
                ):
                    raise ValueError(
                        f"Unexpected shape or dtype {image.shape}/{image.dtype}"
                    )
                if kind == "camera_depth" and image.dtype != np.uint8:
                    raise ValueError(f"Unexpected depth encoding {image.dtype}")
                if kind == "camera_semantic" and int(image.max()) > 28:
                    raise ValueError(f"Unexpected semantic id {image.max()}")
                if kind == "camera_instance":
                    if image.dtype != np.uint16:
                        raise ValueError(
                            f"Unexpected instance ID encoding {image.dtype}"
                        )
                    if not perturbated:
                        pixels = np.bincount(image.ravel(), minlength=65536)
                        instance_pixels[timestamp].update(
                            {int(i): int(pixels[i]) for i in np.flatnonzero(pixels)}
                        )
                stats["decoded_images"] += 1
                position = np.asarray(row["ego"]["position"][:2]) if row else None
                if kind == "camera" and not np.any(image):
                    stats["black_rgb_frames"] += 1
                    if row and row["weather"]["sun_altitude_angle"] >= 0:
                        warnings[timestamp].append(
                            {"code": "daylight_black", "sensor": name}
                        )
                if kind == "camera" and payload == previous:
                    stats["identical_rgb_payloads"] += 1
                    if (
                        position is not None
                        and previous_position is not None
                        and np.linalg.norm(position - previous_position) > 0.35
                    ):
                        warnings[timestamp].append(
                            {"code": "repeated_in_motion", "sensor": name}
                        )
                if kind == "camera_depth" and np.mean(image == 255) > 0.98:
                    stats["saturated_depth_images"] += 1
                previous = payload
                previous_position = position
            except (ValueError, TypeError, RuntimeError) as error:
                errors[timestamp].append(f"{name}: {error}")
    clearance = {}
    if not perturbated:
        clearance, gt_stats = inspect_gt(root, manifest, folder, set(anchor_time))
        stats.update(gt_stats)
        for timestamp, counts in instance_pixels.items():
            for actor, attrs in (
                meta.get(timestamp, {}).get("box_attributes", {}).items()
            ):
                visible = attrs.get("visible_pixels")
                if (
                    not isinstance(visible, (int, np.integer))
                    or visible < 0
                    or not actor.isdigit()
                ):
                    continue
                stats["instance_actor_comparisons"] += 1
                if visible != counts[int(actor) & 0xFFFF]:
                    stats["instance_actor_mismatches"] += 1
                    warnings[timestamp].append(
                        {
                            "code": "instance_visibility_mismatch",
                            "actor_id": actor,
                            "expected": int(visible),
                            "actual": counts[int(actor) & 0xFFFF],
                        }
                    )
    return {
        "log": log.name,
        "anchors": list(map(int, anchor_time)),
        "clock": list(map(int, clock)),
        "errors": dict(errors),
        "warnings": dict(warnings),
        "stats": dict(stats),
        "meta": meta,
        "clearance": clearance,
        "acceleration": dict(zip(map(int, state_clock), dynamics[:, 3:6], strict=True)),
    }
