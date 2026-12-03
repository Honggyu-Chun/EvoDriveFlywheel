"""Read-only calibration, model input and world context for sampled evidence."""

import hashlib
import heapq
from itertools import islice
from math import isfinite

import numpy as np


CAMERAS = ("rgb_1", "rgb_2", "rgb_3", "rgb_6", "rgb_5", "rgb_4")
MODEL_RAW_CAP = 16 * 1024**2
MODEL_PNG_CAP = 1024**2
ACTOR_RADIUS_M = 40.0
ACTOR_LIMIT = 24
ACTOR_SCAN_LIMIT = 4096
AUXILIARY = {
    "semantic": "use_semantic",
    "depth": "use_depth",
    "bounding_box": "detect_boxes",
    "bev_semantic": "use_bev_semantic",
    "radar_features": "use_radar_detection",
    "radar_predictions": "use_radar_detection",
}


def calibration(agent):
    from lead.api.py123d_log_api import CAMERA_ID_BY_LEAD_INDEX, LEAD_INDEX_BY_CAMERA_ID

    model_ids = list(agent.policy.input_cameras)
    active = agent.sensor_interface._sensors_objects
    rig = agent.lead_config.expert.sensor_rig.cameras
    cameras = {}
    for index, camera_id in CAMERA_ID_BY_LEAD_INDEX.items():
        tag = f"rgb_{index}"
        if tag not in active:
            cameras[tag] = {
                "state": "missing",
                "reason": "camera not registered by the official Agent",
            }
            continue
        metadata = agent._camera_metadatas[camera_id]
        item = rig[index - 1]
        intrinsics = metadata.intrinsics
        cameras[tag] = {
            "state": "available",
            "camera_id": camera_id.name,
            "width": int(item["width"]),
            "height": int(item["height"]),
            "hfov_deg": float(item["fov"]),
            "carla_ego_mount_xyz_m": [float(value) for value in item["pos"]],
            "carla_ego_mount_roll_pitch_yaw_deg": [
                float(value) for value in item["rot"]
            ],
            "intrinsics_fx_fy_cx_cy": [
                float(getattr(intrinsics, k)) for k in ("fx", "fy", "cx", "cy")
            ],
            "camera_to_imu_4x4": np.asarray(
                metadata.camera_to_imu_se3.transformation_matrix
            ).tolist(),
            "distortion": None,
            "distortion_reason": "LEAD unperturbed pinhole metadata has no distortion",
        }
    return {
        "state": "available"
        if all(row["state"] == "available" for row in cameras.values())
        else "partial",
        "source": "registered official Agent sensors and LEAD PinholeCameraMetadata",
        "transform_convention": "OpenCV camera to ISO 8855 IMU as returned by LEAD",
        "mount_axes": ["forward", "right", "up"],
        "model_stitch_order": [
            f"rgb_{LEAD_INDEX_BY_CAMERA_ID[camera]}" for camera in model_ids
        ],
        "official_model_jpeg_quality": int(
            agent.lead_config.evaluation.inference.jpeg_quality
        ),
        "cameras": cameras,
    }


def collect_model(batch):
    """Record actual forward input identity and opportunistically retain an exact compact RGB payload."""
    if not isinstance(batch, dict):
        return {
            "state": "missing",
            "reason": "PolicyRunner forward batch not observed as a mapping",
        }, None
    import cv2

    facts = {}
    rgb_png = None
    for name, tensor in batch.items():
        if (
            name == "town"
            and isinstance(tensor, (list, tuple))
            and all(isinstance(s, str) for s in tensor)
        ):
            facts[name] = {"state": "available", "values": list(tensor)}
            continue
        shape, dtype = getattr(tensor, "shape", None), getattr(tensor, "dtype", None)
        if shape is None or dtype is None:
            facts[name] = {
                "state": "unavailable",
                "reason": "input has no tensor metadata",
            }
            continue
        entry = {
            "shape": list(shape),
            "runtime_dtype": str(dtype),
            "device": str(getattr(tensor, "device", "cpu")),
        }
        facts[name] = entry
        size = (
            tensor.numel() * tensor.element_size()
            if hasattr(tensor, "numel")
            else tensor.nbytes
        )
        if size > (MODEL_RAW_CAP if name == "rgb" else 512):
            entry.update(state="metadata_only", reason="tensor byte budget")
            continue
        try:
            cpu = (
                tensor.detach().contiguous().cpu().numpy()
                if hasattr(tensor, "detach")
                else tensor
            )
            array = np.ascontiguousarray(cpu)
            entry.update(
                numpy_dtype=array.dtype.str,
                bytes=int(array.nbytes),
                sha256=hashlib.sha256(array).hexdigest(),
            )
        except (TypeError, ValueError, RuntimeError) as error:
            entry.update(
                state="metadata_only",
                reason=f"tensor byte view unavailable: {type(error).__name__}",
            )
            continue
        if name != "rgb":
            entry.update(
                state="exact_inline",
                encoding="C-order bytes, hex",
                hex=array.tobytes().hex(),
            )
            continue
        entry.update(
            state="digest_only",
            reason="RGB values have no retained lossless representation",
        )
        if (
            array.ndim == 4
            and array.shape[:2] == (1, 3)
            and array.dtype == np.float32
            and float(array.min()) >= 0
            and float(array.max()) <= 255
            and not np.signbit(array).any()
        ):
            numeric = array[0].astype(np.uint8)
            if np.array_equal(array[0], numeric):
                compact = np.ascontiguousarray(numeric.transpose(1, 2, 0))
                ok, encoded = cv2.imencode(
                    ".png", compact, [cv2.IMWRITE_PNG_COMPRESSION, 1]
                )
                if ok and encoded.nbytes <= MODEL_PNG_CAP:
                    rgb_png = encoded.tobytes()
                    entry.update(
                        state="exact_pack",
                        reason=None,
                        path="model-rgb.png",
                        encoding="PNG numeric HWC to C-order NCHW float32",
                        payload_sha256=hashlib.sha256(rgb_png).hexdigest(),
                        payload_bytes=len(rgb_png),
                    )
                else:
                    entry["reason"] = (
                        "lossless RGB packing exceeded its encoder or byte budget"
                    )
    return {
        "state": "observed",
        "source": "PolicyRunner.forward actual arguments before inference",
        "fields": facts,
    }, rgb_png


def auxiliary(prediction, agent):
    config = getattr(getattr(agent, "policy", None), "config", None)
    result = {}
    for name, flag in AUXILIARY.items():
        enabled = getattr(config, flag, None)
        value = getattr(prediction, name, None)
        if value is None:
            # A NULL return alone does not prove that a head was disabled.
            reason = (
                "disabled by official policy configuration"
                if enabled is False
                else "no value observed in actual Prediction return"
            )
            result[name] = {
                "state": "configured_off" if enabled is False else "not_returned",
                "reason": reason,
            }
        else:
            result[name] = {
                "state": "present_metadata_only",
                "reason": "auxiliary tensor values outside detailed payload policy",
                "type": type(value).__name__,
                "shape": list(value.shape) if hasattr(value, "shape") else None,
                "dtype": str(value.dtype) if hasattr(value, "dtype") else None,
            }
    return result


def xyz(vector):
    return [float(vector.x), float(vector.y), float(vector.z)]


def neighborhood(snapshot, world, ego_id, lane, town):
    ego = snapshot.find(ego_id)
    if ego is None:
        return {
            "state": "missing",
            "reason": "Ego not in this world snapshot",
            "town": town,
            "lane": lane,
        }
    origin = ego.get_transform().location
    nearest = []
    checked = 0
    truncated = False
    for entry in islice(iter(snapshot), ACTOR_SCAN_LIMIT + 1):
        if checked == ACTOR_SCAN_LIMIT:
            truncated = True
            break
        checked += 1
        if entry.id != ego_id:
            distance = entry.get_transform().location.distance(origin)
            if distance <= ACTOR_RADIUS_M:
                nearest.append((float(distance), int(entry.id), entry))
    picked = heapq.nsmallest(ACTOR_LIMIT, nearest)
    try:
        native = {
            int(actor.id): actor
            for actor in world.get_actors([entry[1] for entry in picked])
        }
    except RuntimeError:
        native = {}
    actors = []
    for distance, actor_id, entry in picked:
        actor = native.get(actor_id)
        transform = entry.get_transform()
        kind = actor.type_id if actor is not None else None
        box = getattr(actor, "bounding_box", None)
        center = extent = None
        bbox_reason = "native bounding box unavailable"
        if box is not None:
            center, extent = xyz(box.location), xyz(box.extent)
            invalid = []
            if not all(map(isfinite, center)):
                center = None
                invalid.append("center")
            if not all(map(isfinite, extent)):
                extent = None
                invalid.append("half_extent")
            bbox_reason = (
                "native bounding box non-finite: " + ", ".join(invalid)
                if invalid
                else None
            )
        actors.append(
            {
                "actor_id": actor_id,
                "type_id": kind,
                "type_missing_reason": None
                if kind
                else "native metadata unavailable for observed Actor",
                "distance_m": distance,
                "origin_world_m": xyz(transform.location),
                "pitch_yaw_roll_deg": [
                    float(v)
                    for v in (
                        transform.rotation.pitch,
                        transform.rotation.yaw,
                        transform.rotation.roll,
                    )
                ],
                "velocity_world_mps": xyz(entry.get_velocity()),
                "bbox_local_center_m": center,
                "bbox_half_extent_m": extent,
                "bbox_missing_reason": bbox_reason,
            }
        )
    return {
        "state": "observed",
        "source": "same CARLA WorldSnapshot and selected native Actor metadata",
        "town": town,
        "lane": lane,
        "lane_missing_reason": None if lane is not None else "no exact driving lane",
        "coordinate_frame": "carla_world",
        "ego_actor_id": int(ego_id),
        "radius_m": ACTOR_RADIUS_M,
        "actors_examined": checked,
        "actors_in_radius_among_examined": len(nearest),
        "scan_truncated": truncated,
        "selection_truncated": len(nearest) > ACTOR_LIMIT,
        "actors": actors,
    }
