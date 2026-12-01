"""Validate and fine-tune the pinned official LEAD policy under Slurm."""

import argparse
from dataclasses import fields
import hashlib
import json
import math
import os
from pathlib import Path
import resource
from time import perf_counter
from unittest.mock import patch

import lightning.pytorch as pl
import numpy as np
import timm
import torch
import yaml

from lead.api.abstract_policy import build_policy
from lead.common.image_decoders import decode_jpeg, decode_png
from lead.config import load_lead_config
from lead.policy.transfuser.network.planning_decoder import encode_two_hot
from lead.training import run_config
from lead.training.train import LeadLightningModule, _build_trainer
from py123d.common.io.camera.jpeg_camera_io import set_jpeg_decoder
from py123d.common.io.camera.png_camera_io import set_png_decoder

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "Lead_Data"
INITIAL = ROOT / "TFv6/checkpoints/visiononly_resnet34_v1.5.1/seed0/model_0030.pth"
INITIAL_SHA = "807839b53d82347da7911a94a44b7d9dd23afbbb0080ca6c04360d91713c71d3"
CHECKED_PREFIXES = ("backbone.", "planning_decoder.")


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(2**20), b""):
            checksum.update(block)
    return checksum.hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def build_config(
    args, names, out, weights=INITIAL, *, data_root=DATA, config_file=None
):
    config = load_lead_config(
        loaded_config=yaml.safe_load(
            (config_file or weights.with_name("config.yaml")).read_text()
        ),
        dataset_expert_config=yaml.safe_load((data_root / "config.yaml").read_text()),
        raise_on_unknown_key=False,
    )
    config.apply_overrides(
        {
            "training": {
                "experiment": {
                    "initial_weights_file": str(weights),
                    "resume_from_last_checkpoint": False,
                    "output_dir": str(out),
                    "seed": 0,
                    "log_wandb": False,
                    "visualize_dataset": False,
                    "visualize_training": False,
                },
                "optimization": {
                    "batch_size": args.batch,
                    "learning_rate": 1e-5,
                    "lr_min": 0.0,
                    "lr_warmup_fraction": 0.0,
                    "num_epochs": args.epochs,
                    "use_torch_compile": False,
                    "use_mixed_precision_training": True,
                    "save_model_checkpoint": True,
                },
                "lightning": {
                    "accelerator": "gpu",
                    "devices": args.gpus,
                    "num_nodes": 1,
                    "strategy": "auto",
                    "max_steps": args.steps,
                    "limit_train_batches": 1.0,
                    "accumulate_grad_batches": 1,
                    "benchmark": False,
                    "enable_progress_bar": False,
                    "enable_model_summary": False,
                },
                "num_assigned_cpu_cores": 1,
                "data": {
                    "py123d_data_root": str(data_root),
                    "py123d_split": "normal_view",
                    "py123d_log_names": names,
                    "max_num_scenes": args.samples,
                    "workers_per_cpu_core": args.workers,
                    "use_sensor_perturbation": False,
                    "sensor_perturbation_probability": 0.0,
                    "use_color_augmentation": False,
                    "read_from_cache_store": False,
                },
            },
        },
        is_user_override=True,
    )
    policy = config.policy.transfuser
    assert policy.LTF and policy.use_planning_decoder and not policy.is_pretraining
    assert policy.use_semantic and policy.use_depth and policy.use_bev_semantic
    assert (
        policy.detect_boxes
        and not policy.freeze_backbone
        and not policy.use_radar_detection
    )
    return config


def load_identical_model(config, weights, trained=False, module_type=None):
    # Every tensor is restored strictly below. Skip the transient ImageNet
    # initialization used when constructing the stock model from scratch.
    create_model = timm.create_model

    def constructor(name, *args, **kwargs):
        if kwargs.get("pretrained"):
            if name != "resnet34":
                raise ValueError(f"Unexpected pretrained backbone {name}")
            kwargs["pretrained"] = False
        return create_model(name, *args, **kwargs)

    if trained and module_type is None:
        module_type = MeasuredLEAD
    with patch.object(timm, "create_model", side_effect=constructor):
        result = module_type(config) if module_type else build_policy(config)
    model = result._raw_model if module_type else result
    state = torch.load(weights, map_location="cpu", weights_only=True)
    model.load_state_dict(state, strict=True)
    assert sum(p.numel() for p in model.parameters()) == 64_044_368
    return result


def cuda_event():
    event = torch.cuda.Event(enable_timing=True)
    event.record()
    return event


class MeasuredLEAD(LeadLightningModule):
    """Keep the official trainer and add timing and first-step checks."""

    def __init__(self, config):
        super().__init__(config)
        self.events = {}
        self.steps = []
        self.first_update = {}
        self.batch_ready = None
        self.losses = {}
        self.representatives = {
            prefix.rstrip("."): (name, parameter)
            for prefix in CHECKED_PREFIXES
            for name, parameter in [
                next(
                    (name, parameter)
                    for name, parameter in self._raw_model.named_parameters()
                    if name.startswith(prefix)
                    and parameter.requires_grad
                    and parameter.ndim > 1
                )
            ]
        }
        self._raw_model.register_forward_pre_hook(self.measure_forward_start)
        self._raw_model.register_forward_hook(self.measure_forward_end)

    def measure_forward_start(self, module, inputs):
        if self.batch_ready is not None:
            self.events["forward_start"] = cuda_event()

    def measure_forward_end(self, module, inputs, output):
        if self.batch_ready is not None:
            self.events["forward_end"] = cuda_event()

    def on_train_start(self):
        super().on_train_start()
        self.last_batch_end = perf_counter()
        torch.cuda.reset_peak_memory_stats()

    def transfer_batch_to_device(self, batch, device, dataloader_idx):
        if self.training:
            self.events = {}
            self.batch_ready = perf_counter()
        return super().transfer_batch_to_device(batch, device, dataloader_idx)

    def _log_scalars(self, losses, extra_metrics, batch):
        self.events["loss_end"] = cuda_event()
        self.losses = {name: value.detach().float() for name, value in losses.items()}
        super()._log_scalars(losses, extra_metrics, batch)

    def on_before_backward(self, loss):
        self.events["backward_start"] = cuda_event()

    def on_after_backward(self):
        self.events["backward_end"] = cuda_event()

    def compare_ranks(self, tensor):
        if self.trainer.world_size == 1:
            return None
        tensor = tensor.detach().contiguous()
        gathered = [torch.empty_like(tensor) for _ in range(self.trainer.world_size)]
        torch.distributed.all_gather(gathered, tensor)
        return all(torch.equal(value, gathered[0]) for value in gathered)

    def on_before_optimizer_step(self, optimizer):
        super().on_before_optimizer_step(optimizer)
        if self.global_step == 0:
            norms = torch.stack(
                [
                    torch.linalg.vector_norm(parameter.grad.detach().float())
                    for parameter in self.parameters()
                    if parameter.grad is not None
                ]
            )
            assert torch.isfinite(norms).all(), "Nonfinite gradients"
            self.global_grad_norm = float(torch.linalg.vector_norm(norms).item())
            for prefix, (_, parameter) in self.representatives.items():
                self.first_update[prefix] = {
                    "reference": parameter.detach().clone(),
                    "grad_norm": float(parameter.grad.norm().item()),
                    "grad_equal_across_ranks": self.compare_ranks(parameter.grad),
                }
        self.events["optimizer_start"] = cuda_event()

    def on_train_batch_end(self, outputs, batch, batch_idx):
        end = cuda_event()
        end.synchronize()
        finished = perf_counter()
        if self.global_step == 1 and "optimizer_start" in self.events:
            for prefix, (name, parameter) in self.representatives.items():
                row = self.first_update[prefix]
                before = row.pop("reference")
                delta = (parameter.detach() - before).abs().flatten()
                index = int(delta.argmax().item())
                row.update(
                    parameter=name,
                    before=float(before.flatten()[index].item()),
                    after=float(parameter.detach().flatten()[index].item()),
                    coordinate=index,
                    max_abs_delta=float(delta[index].item()),
                    weights_equal_across_ranks=self.compare_ranks(parameter),
                )
                assert row["max_abs_delta"] > 0 and row["grad_norm"] > 0
                assert row["grad_equal_across_ranks"] is not False
                assert row["weights_equal_across_ranks"] is not False
        events = self.events
        row = {
            "step": int(self.global_step),
            "total_loss": float(outputs["loss"].item()),
            "losses": {
                name: float(value.item()) for name, value in self.losses.items()
            },
            "loader_wait_ms": (self.batch_ready - self.last_batch_end) * 1000,
            "sample_loading_ms": float(batch["loading_time"].float().mean().item())
            * 1000,
            "forward_ms": events["forward_start"].elapsed_time(events["forward_end"]),
            "loss_ms": events["forward_end"].elapsed_time(events["loss_end"]),
            "backward_ms": events["backward_start"].elapsed_time(
                events["backward_end"]
            ),
            "optimizer_ms": (
                events["optimizer_start"].elapsed_time(end)
                if "optimizer_start" in events else None
            ),
            "iteration_ms": (finished - self.last_batch_end) * 1000,
        }
        assert all(
            math.isfinite(value)
            for value in (row["total_loss"], *row["losses"].values())
        )
        self.steps.append(row)
        self.batch_ready = None
        super().on_train_batch_end(outputs, batch, batch_idx)
        self.last_batch_end = perf_counter()


def describe_sample(sample):
    output = {}
    for field in fields(sample):
        value = getattr(sample, field.name)
        if isinstance(value, np.ndarray):
            if not np.isfinite(value).all():
                raise ValueError(f"Nonfinite values in {field.name}")
            output[field.name] = {
                "shape": list(value.shape),
                "dtype": str(value.dtype),
                "range": [float(value.min()), float(value.max())]
                if value.size
                else None,
            }
    return output


def plot_sample(sample, path):
    import matplotlib.pyplot as plt

    figure = plt.figure(figsize=(12, 8), layout="constrained")
    grid = figure.add_gridspec(3, 3)
    camera = figure.add_subplot(grid[0, :])
    camera.imshow(sample.rgb.transpose(1, 2, 0))
    camera.set_title("Official six-camera RGB")
    camera.axis("off")
    route = figure.add_subplot(grid[1:, 0])
    for points, style, name in (
        (sample.route, "o-", "Expert spatial route"),
        (sample.future_waypoints, "s--", "Future ego waypoints"),
    ):
        route.plot(points[:, 1], points[:, 0], style, label=name, markersize=3)
    targets = np.stack(
        (sample.previous_target_point, sample.target_point, sample.next_target_point)
    )
    nearby = targets[np.linalg.norm(targets, axis=1) <= 35]
    route.scatter(nearby[:, 1], nearby[:, 0], marker="x", label="Navigation")
    if len(nearby) < len(targets):
        route.set_title("Navigation within 35 m")
    route.set(xlabel="Right (m)", ylabel="Forward (m)", aspect="equal")
    route.grid(alpha=0.25)
    route.legend(fontsize=7)
    for cell, values, name, cmap in zip(
        (grid[1, 1], grid[1, 2], grid[2, 1], grid[2, 2]),
        (
            sample.semantic,
            sample.depth,
            sample.bev_semantic,
            sample.center_net_heatmap.max(0),
        ),
        ("Semantic label", "Depth code", "BEV semantic label", "CenterNet heatmap"),
        ("tab20", "viridis", "tab20", "magma"),
    ):
        axis = figure.add_subplot(cell)
        axis.imshow(values, cmap=cmap, interpolation="nearest")
        axis.set_title(name)
        axis.axis("off")
    figure.savefig(path, dpi=110)
    plt.close(figure)


def validate_dataset(args, manifest):
    config = build_config(args, [manifest["logs"][0]["log"]], args.output)
    model = load_identical_model(config, INITIAL)
    counts = {}
    for entry in manifest["logs"]:
        if entry["view"] != "normal_view":
            continue
        name = entry["log"]
        config.training.data.py123d_log_names = [name]
        dataset = model.build_dataset()
        assert len(dataset) > 0, name
        sample = dataset[min(40, len(dataset) - 1)]
        fields_by_name = describe_sample(sample)
        assert fields_by_name["rgb"]["shape"] == [3, 384, 2304]
        assert fields_by_name["route"]["shape"] == [10, 2]
        assert fields_by_name["future_waypoints"]["shape"] == [8, 2]
        for key in ("semantic", "depth", "bev_semantic", "center_net_heatmap"):
            assert key in fields_by_name
        batch = dataset.collate_fn([sample])
        two_hot = encode_two_hot(
            batch["target_speed"],
            torch.tensor(config.policy.transfuser.target_speed_classes),
            batch["brake"].bool(),
        )
        assert torch.isfinite(two_hot).all() and torch.allclose(
            two_hot.sum(-1), torch.ones(1)
        )
        assert torch.count_nonzero(two_hot) <= 2
        counts[name] = {
            "valid_scenes": len(dataset),
            "fields": fields_by_name,
            "cameras": [
                str(camera) for camera in config.policy.transfuser.input_cameras
            ],
            "future_ticks": model.build_scene_filter().future_num_iterations,
            "example": {
                "ego_speed_mps": float(sample.speed),
                "desired_speed_mps": float(batch["target_speed"][0]),
                "brake": bool(batch["brake"][0]),
                "two_hot_speed": two_hot[0].tolist(),
            },
        }
        if len(counts) == 1:
            plot_sample(sample, args.output / "official-training-sample.jpg")
    write_json(args.output / "dataset.json", counts)
    print({key: val["valid_scenes"] for key, val in counts.items()}, flush=True)


def train(args, names):
    if not os.getenv("SLURM_JOB_ID"):
        raise RuntimeError("Run the GPU workload in a Slurm allocation")
    torch.set_num_threads(1)
    torch.set_float32_matmul_precision("high")
    if torch.cuda.device_count() != args.gpus or args.batch % args.gpus:
        raise ValueError(
            "GPU allocation and global batch must match the requested ranks"
        )
    config = build_config(args, names, args.output)
    pl.seed_everything(0, workers=True)
    run_config.save_config(config)
    module = load_identical_model(config, INITIAL, trained=True)
    trainer = _build_trainer(config)
    cpu_before = cpu_seconds()
    fit_start = perf_counter()
    trainer.fit(module)
    fit_wall = perf_counter() - fit_start
    cpu_used = cpu_seconds() - cpu_before
    result = {
        "world_size": trainer.world_size,
        "rank": trainer.global_rank,
        "gpu": torch.cuda.get_device_name(),
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "nccl": torch.cuda.nccl.version(),
        "bf16": torch.cuda.is_bf16_supported(),
        "global_batch": args.batch,
        "local_batch": args.batch // args.gpus,
        "sampler": type(trainer.train_dataloader.sampler).__name__,
        "global_grad_norm_first_step": module.global_grad_norm,
        "first_update": module.first_update,
        "peak_allocated_mib": torch.cuda.max_memory_allocated() / 2**20,
        "peak_reserved_mib": torch.cuda.max_memory_reserved() / 2**20,
        "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
        "fit_wall_s": fit_wall,
        "fit_cpu_s": cpu_used,
        "fit_cpu_pct": 100 * cpu_used / fit_wall,
        "optimizer_steps": trainer.global_step,
        "steps": module.steps,
    }
    if trainer.is_global_zero:
        checkpoint = sorted(args.output.glob("model_*.pth"))[-1]
        state = torch.load(checkpoint, map_location="cpu", weights_only=True)
        module._raw_model.load_state_dict(state, strict=True)
        result["checkpoint_sha256"] = digest(checkpoint)
        result["initial_checkpoint_sha256"] = INITIAL_SHA
        result["checkpoint"] = checkpoint.name
        initial = torch.load(INITIAL, map_location="cpu", weights_only=True)
        result["changed_parameters"] = sum(
            not torch.equal(state[key], initial[key])
            for key, _ in module._raw_model.named_parameters()
        )
        assert result["changed_parameters"] > 0
    write_json(args.output / f"rank-{trainer.global_rank}.json", result)


def cpu_seconds():
    return sum(
        usage.ru_utime + usage.ru_stime
        for usage in (
            resource.getrusage(resource.RUSAGE_SELF),
            resource.getrusage(resource.RUSAGE_CHILDREN),
        )
    )


@torch.inference_mode()
def evaluate(args, names):
    if not os.getenv("SLURM_JOB_ID") or torch.cuda.device_count() != 1:
        raise RuntimeError("Validation requires one Slurm GPU")
    if not names:
        raise ValueError("There are no diagnostic validation logs")
    device = torch.device("cuda")
    phases = {}
    for phase, weights in (("before", INITIAL), ("after", args.checkpoint.resolve())):
        config = build_config(args, names, args.output, weights)
        model = load_identical_model(config, weights).eval().to(device)
        dataset = model.build_dataset()
        assert len(dataset) > 0
        weights_by_loss = model.per_task_loss_weights(0)
        normalization = sum(weights_by_loss.values())
        rows = []
        for index in np.linspace(0, len(dataset) - 1, min(32, len(dataset)), dtype=int):
            example = dataset[int(index)]
            batch = dataset.collate_fn([example])
            batch = {
                k: v.to(device) if isinstance(v, torch.Tensor) else v
                for k, v in batch.items()
            }
            with torch.autocast("cuda", dtype=torch.bfloat16):
                prediction = model(batch)
                losses, _ = model.compute_loss(prediction, batch)
            row = {name: float(value.item()) for name, value in losses.items()}
            row["weighted_total"] = (
                sum(value * weights_by_loss[key] for key, value in row.items())
                / normalization
            )
            rows.append(row)
            if len(rows) == 1:
                phases[phase] = {
                    "spatial_route": prediction.route[0].float().tolist(),
                    "spatial_gt": example.route.tolist(),
                    "waypoints": prediction.future_waypoints[0].float().tolist(),
                    "waypoint_gt": example.future_waypoints.tolist(),
                    "target_speed_distribution": prediction.target_speed_distribution[0]
                    .float()
                    .softmax(-1)
                    .tolist(),
                    "target_speed_mps": float(prediction.target_speed_scalar.item()),
                    "desired_speed_mps": float(batch["target_speed"][0].item()),
                    "brake": bool(batch["brake"][0]),
                }
        phases[phase].update(
            scenes=len(rows),
            checkpoint_sha256=digest(weights),
            mean_losses={
                key: float(np.mean([row[key] for row in rows])) for key in rows[0]
            },
        )
        del model
    write_json(args.output / "validation.json", phases)


def verify_cache_and_pair(args, names):
    from lead.cache.cache_store import CacheStoreWriter, encode_tensor, write_manifest

    torch.set_num_threads(1)
    config = build_config(args, names[:1], args.output)
    cache = args.output / "store"
    config.apply_overrides({"policy": {"transfuser": {"cache_store_root": str(cache)}}})
    model = load_identical_model(config, INITIAL)
    live = model.build_dataset()
    codecs = live.cached_tensor_codecs()
    writer = CacheStoreWriter(cache)
    encoded_bytes = 0
    started = perf_counter()
    try:
        for i in range(len(live)):
            address = live.sample_cache_address(i)
            tensors = live.precompute_cached_tensors(i, "normal_view")
            for key, codec in codecs.items():
                encoded_bytes += writer.write(
                    "normal_view",
                    address.log_name,
                    address.sample_key,
                    key,
                    encode_tensor(tensors[key], codec),
                )
    finally:
        writer.close()
    build_wall = perf_counter() - started
    fingerprint = live.cache_finger_print
    write_manifest(
        cache,
        {
            "tensors": codecs,
            "views": ["normal_view"],
            "cache_finger_print": fingerprint,
        },
    )
    config.training.data.read_from_cache_store = True
    cached = model.build_dataset()
    timings = {"live": [], "cached": []}
    for i in range(1, len(live)):
        samples = {}
        for name, dataset in (("live", live), ("cached", cached)):
            start = perf_counter()
            samples[name] = dataset[i]
            timings[name].append(1000 * (perf_counter() - start))
        for field in fields(samples["live"]):
            old = getattr(samples["live"], field.name)
            if isinstance(old, np.ndarray):
                np.testing.assert_array_equal(
                    old, getattr(samples["cached"], field.name)
                )
    assert not cached._warned_about_an_uncached_sample
    loader_throughput = {}
    for name, dataset in (("live", live), ("cached", cached)):
        batches = torch.utils.data.DataLoader(
            dataset, batch_size=1, collate_fn=dataset.collate_fn, num_workers=0
        )
        begin = perf_counter()
        count = sum(1 for _ in batches)
        assert count == len(live)
        loader_throughput[name] = count / (perf_counter() - begin)
    config.training.data.read_from_cache_store = False
    config.apply_overrides(
        {
            "training": {
                "data": {
                    "use_sensor_perturbation": True,
                    "sensor_perturbation_probability": 1.0,
                }
            }
        },
        is_user_override=True,
    )
    paired = model.build_dataset()
    views = [
        i
        for i in range(len(paired))
        if "perturbated_view" in paired.sample_sensor_views(i)
    ]
    assert len(views) == len(live)
    perturbed = paired[40]
    assert perturbed.rgb.shape == (3, 384, 2304) and perturbed.route.shape == (10, 2)
    assert not np.array_equal(perturbed.rgb, live[40].rgb)
    assert np.isfinite(perturbed.route).all()
    write_json(
        args.output / "cache.json",
        {
            "log": names[0],
            "samples": len(live),
            "checked_samples": len(live) - 1,
            "encoded_bytes": encoded_bytes,
            "fingerprint": fingerprint,
            "build_s": build_wall,
            "median_sample_ms": {
                name: float(np.median(values)) for name, values in timings.items()
            },
            "paired_scenes": len(views),
            "loader_samples_per_s": loader_throughput,
            "perturbated_fields": describe_sample(perturbed),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("dataset", "train", "eval", "cache"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--batch", type=int, default=1)
    parser.add_argument("--gpus", type=int, default=1)
    parser.add_argument("--steps", type=int, default=1)
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--samples", type=int, default=0)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--checkpoint", type=Path)
    args = parser.parse_args()
    if Path(os.environ["PY123D_DATA_ROOT"]).resolve() != DATA:
        raise ValueError("Source phase4_env.sh to select the official data")
    if digest(INITIAL) != INITIAL_SHA:
        raise ValueError("Initial checkpoint checksum mismatch")
    args.output = args.output.resolve()
    args.output.relative_to(ROOT)
    args.output.mkdir(parents=True, exist_ok=True)
    set_jpeg_decoder(decode_jpeg)
    set_png_decoder(decode_png)
    manifest = json.loads(args.manifest.read_text())
    names_by_split = {
        split: [
            entry["log"]
            for entry in manifest["logs"]
            if entry["split"] == split and entry["view"] == "normal_view"
        ]
        for split in ("train", "validation")
    }
    assert names_by_split["train"] and not set(names_by_split["train"]) & set(
        names_by_split["validation"]
    )
    if args.mode == "dataset":
        validate_dataset(args, manifest)
    elif args.mode == "train":
        train(args, names_by_split["train"])
    elif args.mode == "cache":
        verify_cache_and_pair(args, names_by_split["train"])
    else:
        if args.checkpoint is None:
            parser.error("eval requires --checkpoint")
        args.checkpoint.resolve().relative_to(ROOT)
        evaluate(args, names_by_split["validation"])


if __name__ == "__main__":
    main()
