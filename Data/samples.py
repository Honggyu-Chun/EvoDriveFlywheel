"""Resolve exact scene and view pairs with the pinned LEAD sample builders."""

from pathlib import Path

import numpy as np
import torch
import yaml
from lead.api.py123d_log_api import NORMAL_SENSOR_VIEW, PERTURBATED_SENSOR_VIEW
from lead.common.image_decoders import decode_jpeg, decode_png
from lead.config import load_lead_config
from lead.log_reader.scene_loader import SceneLoader
from lead.policy.transfuser.dataloader.dataset import TransfuserDataset
from lead.policy.transfuser.network.planning_decoder import encode_two_hot
from py123d.api.map.arrow.arrow_map_api import get_lru_cached_map_api
from py123d.api.scene.arrow import arrow_scene_api
from py123d.api.scene.scene_filter import SceneFilter
from py123d.common.io.camera.jpeg_camera_io import set_jpeg_decoder
from py123d.common.io.camera.png_camera_io import set_png_decoder
from py123d.datatypes.sensors.base_camera import CameraID


ROOT = Path(__file__).resolve().parents[1]
INITIAL = ROOT / "TFv6/checkpoints/visiononly_resnet34_v1.5.1/seed0/model_0030.pth"
NORMAL = NORMAL_SENSOR_VIEW
PERTURBATED = PERTURBATED_SENSOR_VIEW
_map_paths = {}
_original_map_api = arrow_scene_api.get_map_api_for_log


def _collection_map_api(log_dir, metadata):
    path = _map_paths.get(Path(log_dir).resolve())
    if path is None:
        return _original_map_api(log_dir, metadata)
    expected = f"{metadata.dataset}_{metadata.location}.arrow"
    if path.name != expected:
        raise ValueError(f"Log metadata and collection map disagree: {expected}")
    return get_lru_cached_map_api(path)


def config_for(data, checkpoint=INITIAL, config_file=None):
    config = load_lead_config(
        loaded_config=yaml.safe_load(
            (config_file or checkpoint.with_name("config.yaml")).read_text()
        ),
        dataset_expert_config=yaml.safe_load((data / "config.yaml").read_text()),
        raise_on_unknown_key=False,
    )
    config.apply_overrides(
        {
            "training": {
                "data": {
                    "py123d_data_root": str(data),
                    "read_from_cache_store": False,
                    "use_color_augmentation": False,
                    "shuffle_scenes": False,
                }
            }
        },
        is_user_override=True,
    )
    return config


def bind_map(root, manifest):
    _map_paths[(root / manifest["normal_log"]).resolve()] = root / manifest["map"]
    arrow_scene_api.get_map_api_for_log = _collection_map_api


def loader_for(root, manifest, config, *, training=True, perturbated=False):
    bind_map(root, manifest)
    set_jpeg_decoder(decode_jpeg)
    set_png_decoder(decode_png)
    policy = config.policy.transfuser
    log_name = Path(manifest["normal_log"]).name
    return SceneLoader(
        root,
        SceneFilter(
            split_names=[NORMAL],
            log_names=[log_name],
            history_num_iterations=policy.required_history_num_iterations
            if training
            else 0,
            future_num_iterations=policy.future_window_num_iterations
            if training
            else 0,
            required_scene_modalities=policy.required_scene_modalities
            if training
            else None,
        ),
        perturbation_probability=float(perturbated),
        camera_ids=[CameraID(camera) for camera in policy.input_cameras],
        past_tick_ages=policy.past_lidar_tick_ages,
        target_point_pop_distance=policy.target_point_pop_distance,
    )


def scene_id(episode, log, time_us, view):
    return f"{episode}/{log}/{time_us}/{view}"


def check_view(loader, index, view, anchor_key=None):
    if view == NORMAL:
        return
    if view != PERTURBATED:
        raise ValueError(f"Unknown view {view}")
    log, time = (
        anchor_key if anchor_key is not None else loader.scenes.anchor_keys()[index]
    )
    pairing = loader._perturbated_view_pairing
    if pairing is None or pairing.scene_at(log, time) is None:
        raise ValueError(f"No exact perturbated view for {log} at {time}")


class ExactScenes:
    def __init__(self, rows):
        # Each record holds (stable id, official loader, official index, explicit view).
        self.rows = tuple(rows)

    def __len__(self):
        return len(self.rows)

    def draw_sensor_view(self, index):
        return self.rows[index][3]

    def read(self, index, perturbated, spec):
        _, loader, original, view = self.rows[index]
        if perturbated != (view == PERTURBATED):
            raise ValueError("View does not match the selected scene")
        return loader.read(original, perturbated, spec)


class ExactDataset(TransfuserDataset):
    def postprocess_outputs(self, outputs, scene_index, loading_seconds):
        outputs = super().postprocess_outputs(outputs, scene_index, loading_seconds)
        identity, _, _, view = self._scene_loader.rows[scene_index]
        if bool(outputs["perturbate_sensor"]) != (view == PERTURBATED):
            raise ValueError("Official sample used a different sensor view")
        outputs.update(approved_scene_id=identity, approved_view=view)
        return outputs


def validate_sample(sample, config):
    expected = {
        "rgb": ((3, 384, 2304), np.uint8),
        "semantic": ((384, 2304), np.uint8),
        "depth": ((384, 2304), np.unsignedinteger),
        "bev_semantic": ((320, 384), np.uint8),
        "route": ((10, 2), np.floating),
        "future_waypoints": ((8, 2), np.floating),
        "previous_target_point": ((2,), np.floating),
        "target_point": ((2,), np.floating),
        "next_target_point": ((2,), np.floating),
    }
    for name, (shape, dtype) in expected.items():
        array = getattr(sample, name)
        if (
            array is None
            or array.shape != shape
            or not np.issubdtype(array.dtype, dtype)
        ):
            raise ValueError(
                f"{name}: expected {shape}/{dtype}, got {getattr(array, 'shape', None)}/{getattr(array, 'dtype', None)}"
            )
    for name, array in vars(sample).items():
        if isinstance(array, np.ndarray) and not np.isfinite(array).all():
            raise ValueError(f"{name}: non-finite model data")
    for name in (
        "center_net_heatmap",
        "center_net_wh",
        "center_net_offset",
        "center_net_yaw_class",
        "center_net_yaw_res",
        "center_net_pixel_weight",
        "center_net_avg_factor",
    ):
        if getattr(sample, name) is None:
            raise ValueError(f"{name}: missing CenterNet target")
    heatmap = sample.center_net_heatmap
    shape = heatmap.shape[1:]
    mask = sample.center_net_pixel_weight
    if (
        heatmap.ndim != 3
        or not np.issubdtype(heatmap.dtype, np.floating)
        or np.any((heatmap < 0) | (heatmap > 1))
        or mask.shape != (2, *shape)
        or not np.isin(mask, (0, 1)).all()
        or not np.array_equal(mask[0], mask[1])
        or np.any((mask[0] > 0) & (heatmap.max(axis=0) < 0.999))
        or any(
            getattr(sample, key).shape != (2, *shape)
            for key in ("center_net_wh", "center_net_offset")
        )
        or sample.center_net_yaw_class.shape != shape
        or sample.center_net_yaw_res.shape != (1, *shape)
        or not np.issubdtype(sample.center_net_yaw_class.dtype, np.integer)
    ):
        raise ValueError("CenterNet targets disagree on valid object cells")
    if not np.isfinite(sample.speed):
        raise ValueError("Non-finite ego speed")
    target = sample.extras["target_speed"]
    brake = sample.extras["brake"]
    if not np.isfinite(target) or target < 0 or brake not in (0, 1):
        raise ValueError("Invalid Expert speed/brake label")
    classes = torch.tensor(
        config.policy.transfuser.target_speed_classes, dtype=torch.float32
    )
    label = encode_two_hot(
        torch.tensor([target], dtype=torch.float32),
        classes,
        torch.tensor([bool(brake)]),
    )
    if (
        not torch.isfinite(label).all()
        or bool((label < 0).any())
        or not torch.allclose(label.sum(1), torch.ones(1))
    ):
        raise ValueError("Invalid two-hot speed distribution")
    if brake and float(label[0, 0]) != 1.0:
        raise ValueError("Invalid brake class")


def validate_future(sample, config, ticks, metadata, anchor):
    """Reconstruct TFv6's future target from independent CARLA world snapshots."""
    pose = np.asarray(metadata[anchor]["localized_ego_state_se3"])
    yaw = np.arctan2(pose[1, 0], pose[0, 0])
    c, s = np.cos(yaw), np.sin(yaw)
    origin = np.asarray(ticks[anchor]["ego"]["position"][:2])
    offsets = config.policy.transfuser.future_ego_pose_iterations
    points = np.asarray(
        [ticks[anchor + 50_000 * i]["ego"]["position"][:2] for i in offsets]
    )
    expected = (points - origin) @ np.array([[c, -s], [s, c]])
    lateral = sample.extras["perturbation_translation"]
    angle = np.deg2rad(sample.extras["perturbation_rotation"])
    c, s = np.cos(angle), np.sin(angle)
    expected = (expected - [0, lateral]) @ np.array([[c, -s], [s, c]])
    maximum = float(np.linalg.norm(expected - sample.future_waypoints, axis=1).max())
    if not np.isfinite(maximum) or maximum > 0.03:
        raise ValueError(
            f"Temporal waypoint differs from CARLA snapshots by {maximum:.4f} m"
        )
    return maximum
