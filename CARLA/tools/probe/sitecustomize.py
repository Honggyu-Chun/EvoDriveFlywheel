"""Attach timing to the pinned official evaluator in its own Python process."""

import atexit
from functools import wraps
import importlib
import json
import os
from pathlib import Path
import sys
from time import perf_counter, time


def install_probe(module, output):
    import torch
    from lead.api.py123d_log_api import LEAD_INDEX_BY_CAMERA_ID
    from lead.evaluation.inference.policy_runner import PolicyRunner
    from lead.policy.transfuser.transfuser import Transfuser
    from srunner.scenariomanager.timer import GameTime

    rows = []
    observations = []
    current = None
    observed_moving = False
    start_event = torch.cuda.Event(enable_timing=True)
    end_event = torch.cuda.Event(enable_timing=True)

    def record_duration(cls, method, field):
        original = getattr(cls, method)

        @wraps(original)
        def timed(self, *args, **kwargs):
            if current is None:
                return original(self, *args, **kwargs)
            started = perf_counter()
            result = original(self, *args, **kwargs)
            current[field] = (perf_counter() - started) * 1000
            return result

        setattr(cls, method, timed)

    base = module.AbstractDrivingAgent
    agent_cls = module.TransfuserAgent
    record_duration(base, "tick", "tick_input_ms")
    record_duration(base, "build_scene_data", "scene_ms")
    record_duration(Transfuser, "build_features", "features_ms")
    record_duration(Transfuser, "features_to_batch", "batch_device_ms")
    record_duration(agent_cls, "compute_control", "control_ms")
    record_duration(agent_cls, "save_step_visualizations", "visualization_ms")

    original_forward = PolicyRunner.forward

    @wraps(original_forward)
    def forward(self, batch):
        if current is None:
            return original_forward(self, batch)
        start_event.record()
        start = perf_counter()
        result = original_forward(self, batch)
        current["forward_submit_ms"] = (perf_counter() - start) * 1000
        end_event.record()
        return result

    PolicyRunner.forward = forward
    original_step = agent_cls.run_step

    @wraps(original_step)
    def run_step(self, inputs, timestamp, *args, **kwargs):
        nonlocal current, observed_moving
        frame = GameTime.get_frame()
        game_time = GameTime.get_time()
        # Capture sensor frames and shapes before upstream mutates the input.
        ids = self.policy.input_cameras
        frames = [inputs[f"rgb_{LEAD_INDEX_BY_CAMERA_ID[key]}"][0] for key in ids]
        speed = float(inputs["speed"][1]["speed"])
        capture = not observations or (speed > 1.0 and not observed_moving)
        raw_shapes = (
            [
                list(inputs[f"rgb_{LEAD_INDEX_BY_CAMERA_ID[key]}"][1].shape)
                for key in ids
            ]
            if capture
            else None
        )
        current = {
            "frame": frame,
            "sim_s": game_time,
            "camera_frame_min": int(min(frames)),
            "camera_frame_max": int(max(frames)),
            "speed_mps": speed,
        }
        started = perf_counter()
        current["start_wall_s"] = started
        current["epoch_s"] = time()
        try:
            action = original_step(self, inputs, timestamp, *args, **kwargs)
            current["agent_ms"] = (perf_counter() - started) * 1000
            current["control"] = [
                float(action.steer),
                float(action.throttle),
                float(action.brake),
            ]
            if "forward_submit_ms" in current:
                if end_event.query():
                    current["forward_gpu_ms"] = start_event.elapsed_time(end_event)
                if capture:
                    observed_moving |= speed > 1.0
                    batch = self.features
                    result = self.agent_prediction.prediction
                    observations.append(
                        {
                            "frame": frame,
                            "speed_mps": speed,
                            "camera_order": [key.name for key in ids],
                            "raw_camera_shapes": raw_shapes,
                            "input": {
                                key: {
                                    "shape": list(value.shape),
                                    "dtype": str(value.dtype),
                                    "device": str(value.device),
                                }
                                for key, value in batch.items()
                                if isinstance(value, torch.Tensor)
                                and key
                                in (
                                    "rgb",
                                    "speed",
                                    "previous_target_point",
                                    "target_point",
                                    "next_target_point",
                                    "rasterized_lidar",
                                    "radar",
                                )
                            },
                            "targets_m": {
                                key: batch[key][0].float().cpu().tolist()
                                for key in (
                                    "previous_target_point",
                                    "target_point",
                                    "next_target_point",
                                )
                            },
                            "route_m": result.route[0].float().cpu().tolist(),
                            "waypoints_m": result.future_waypoints[0]
                            .float()
                            .cpu()
                            .tolist(),
                            "speed_logits": result.target_speed_distribution[0]
                            .float()
                            .cpu()
                            .tolist(),
                            "target_speed_mps": float(
                                self.agent_prediction.target_speed.item()
                            ),
                            "control": current["control"],
                            "latent_bev": self.lead_config.policy.transfuser.LTF,
                            "autocast_dtype": str(
                                self.lead_config.training.optimization.torch_dtype
                            ),
                        }
                    )
            rows.append(current)
            return action
        finally:
            current = None

    agent_cls.run_step = run_step

    @atexit.register
    def write_results():
        payload = {
            "evaluator_pid": os.getpid(),
            "ticks": rows,
            "observations": observations,
        }
        if torch.cuda.is_initialized():
            payload["peak_allocated_mib"] = torch.cuda.max_memory_allocated() / 2**20
            payload["peak_reserved_mib"] = torch.cuda.max_memory_reserved() / 2**20
        output.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")


output = os.environ.get("EVO_CARLA_PROBE_OUTPUT")
if (
    output
    and "CHECKPOINT_DIR" in os.environ
    and Path(sys.argv[0]).name == "leaderboard_evaluator.py"
):
    import_module = importlib.import_module

    @wraps(import_module)
    def observe_agent_import(name, package=None):
        imported = import_module(name, package)
        if name == "transfuser_agent":
            importlib.import_module = import_module
            install_probe(imported, Path(output))
            context = os.environ.get("EVO_PHASE6_CONTEXT")
            route_xml = os.environ.get("EVO_PHASE6_ROUTE_XML")
            if context and route_xml:
                try:
                    from phase6_hooks import install

                    install(imported, Path(context), Path(route_xml))
                except Exception as error:
                    print(
                        f"Phase 6 sidecar setup failed: {type(error).__name__}",
                        file=sys.stderr,
                        flush=True,
                    )
        return imported

    importlib.import_module = observe_agent_import
