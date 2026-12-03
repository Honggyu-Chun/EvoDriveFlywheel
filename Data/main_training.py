"""Run pinned official or deployed collected TFv6 training in a Slurm step."""

import argparse
import csv
from datetime import timedelta
from hashlib import sha256 as parameter_hash
import importlib.metadata
from itertools import islice
import json
import math
import os
from pathlib import Path
import random
import resource
import sys
from time import monotonic, perf_counter, sleep

import lightning.pytorch as pl
from lightning.pytorch.callbacks import ModelCheckpoint
from lightning.pytorch.loggers import CSVLogger
from lightning.pytorch.plugins.io import TorchCheckpointIO
from lightning.pytorch.strategies import DDPStrategy
import numpy as np
import torch
from lead.common.image_decoders import decode_jpeg, decode_png
from lead.training import run_config
from lead.training.train import (
    CosineAnnealingWarmRestartsWithWarmup,
    LeadLightningModule,
)
from py123d.common.io.camera.jpeg_camera_io import set_jpeg_decoder
from py123d.common.io.camera.png_camera_io import set_png_decoder
from torch.utils.data import DataLoader, DistributedSampler

from deploy import active_replica, code_revision, refresh_research_approval
from publication import scene_id
from raw import sha256
from samples import ExactDataset, ExactScenes, NORMAL, validate_sample
from store import sync_path
from train import ROOT, dataset_for

sys.path.insert(0, str(ROOT / "TFv6/tools"))
from fetch_training_data import REPO, REVISION, matches  # noqa: E402
from rank_contract import check_collective, verify_placement  # noqa: E402
from train_phase4 import (
    DATA,
    INITIAL,
    INITIAL_SHA,
    MeasuredLEAD,
    build_config,
    load_identical_model,
)  # noqa: E402
from verify_baseline import FILES  # noqa: E402


OFFICIAL_MANIFEST = ROOT / "docs/phase4/dataset_manifest.json"
OFFICIAL_MANIFEST_SHA = (
    "b524f762184041d181d18c4b1fc4ae3f1725bf5c12b946534984876598398b4a"
)
OFFICIAL_EXPERT_CONFIG_SHA = (
    "d8bc4ae9300821c6ffd3019741af587e62bc2e9c4d7e0bad4a58c6259838f224"
)
PLANNING_LOSSES = {
    "loss_spatio_temporal_waypoints",
    "loss_target_speed",
    "loss_spatial_route",
}


def official_selection(path, expected):
    if sha256(path) != expected:
        raise ValueError("Official manifest SHA-256 mismatch")
    manifest = json.loads(path.read_text())
    if manifest["repository"] != REPO or manifest["revision"] != REVISION:
        raise ValueError("Unexpected official dataset revision")
    logs = {"train": [], "validation": []}
    seen = set()
    for entry in manifest["logs"]:
        if entry["view"] != NORMAL:
            continue
        name = entry["log"]
        if name in seen:
            raise ValueError(
                "Duplicate official log or overlap between train and validation"
            )
        seen.add(name)
        logs[entry["split"]].append(name)
    if not all(logs.values()):
        raise ValueError("Official training and validation both require pinned logs")
    entries = manifest["shared_files"] + [
        spec for log in manifest["logs"] for spec in log["files"]
    ]
    for spec in entries:
        path = DATA / spec["path"]
        if (
            path.resolve() != path
            or not path.is_relative_to(DATA)
            or not matches(path, spec)
        ):
            raise ValueError(
                f"Official dataset file failed verification: {spec['path']}"
            )
    if sha256(DATA / "config.yaml") != OFFICIAL_EXPERT_CONFIG_SHA:
        raise ValueError("Official dataset Expert config SHA-256 mismatch")
    return logs


def official_dataset(model, config, names):
    config.training.data.py123d_log_names = names
    loader = model.build_scene_loader()
    rows = [
        (scene_id("official", log, time, NORMAL), loader, index, NORMAL)
        for index, (log, time) in enumerate(loader.scenes.anchor_keys())
    ]
    if {row[0].split("/")[1] for row in rows} != set(names):
        raise ValueError("An official manifest log has no resolvable scenes")
    return ExactDataset(config, ExactScenes(rows))


def identity_map(dataset):
    result = {identity: view for identity, _, _, view in dataset._scene_loader.rows}
    if len(result) != len(dataset):
        raise ValueError("Duplicate scene identities")
    return result


def check_batch(batch, approved):
    ids, views = batch["approved_scene_id"], batch["approved_view"]
    if (
        not ids
        or len(ids) != len(views)
        or any(
            identity not in approved or approved[identity] != view
            for identity, view in zip(ids, views, strict=True)
        )
    ):
        raise ValueError("A batch contains a scene or view outside its pinned split.")
    return ids, views


def batches_per_epoch(size, global_batch, accumulate):
    batches = size // global_batch
    if batches < accumulate:
        raise ValueError("The pinned split cannot supply a complete effective batch.")
    # Avoid a short gradient accumulation window at the epoch boundary.
    return batches - batches % accumulate


def record_research_approval(args):
    job = (
        "preflight"
        if args.preflight
        else (f"{os.environ['SLURM_JOB_ID']}-{os.environ['SLURM_STEP_ID']}")
    )
    path = args.output / f"canonical-approval-{job}.json"
    if args.preflight or os.environ["SLURM_PROCID"] == "0":
        record = refresh_research_approval(
            args.canonical_host,
            args.canonical_project,
            args.canonical_python,
            args.version,
            args.manifest_sha256,
        )
        temp = path.with_suffix(".part")
        temp.write_text(json.dumps(record, ensure_ascii=False) + "\n")
        os.replace(temp, path)
    else:
        deadline = monotonic() + 180
        while not path.is_file():
            if monotonic() > deadline:
                raise RuntimeError("Canonical research approval did not arrive.")
            sleep(0.5)
        record = json.loads(path.read_text())
    if (record["purpose"], record["version"], record["sha256"]) != (
        "research",
        args.version,
        args.manifest_sha256,
    ):
        raise ValueError("Canonical research approval differs from the pinned run.")


def check_resume(path, expected, contract):
    if not expected or sha256(path) != expected:
        raise ValueError("Resume checkpoint SHA-256 mismatch")
    state = torch.load(path, map_location="cpu", weights_only=False)
    if state.get("evodrive_contract") != contract:
        raise ValueError("Resume dataset, manifest or training configuration changed.")
    for field in (
        "state_dict",
        "optimizer_states",
        "lr_schedulers",
        "loops",
        "evodrive_rng",
    ):
        if not state.get(field):
            raise ValueError(f"Missing resume state: {field}")
    return state["global_step"]


class AtomicCheckpointIO(TorchCheckpointIO):
    def save_checkpoint(self, checkpoint, path, storage_options=None):
        path = Path(path)
        temp = path.with_suffix(f".{os.getpid()}.part")
        try:
            super().save_checkpoint(checkpoint, temp, storage_options=storage_options)
            sync_path(temp)
            os.replace(temp, path)
            sync_path(path.parent)
        finally:
            temp.unlink(missing_ok=True)


class RunChecks(pl.Callback):
    def __init__(self, args, contract):
        self.args = args
        self.contract = contract

    def on_fit_start(self, trainer, module):
        check_collective(torch, trainer, module, self.args.gpus, self.args.output)

    def on_train_batch_end(self, trainer, module, outputs, batch, batch_idx):
        trainer.train_dataloader.batches_consumed += 1

    def on_train_end(self, trainer, module):
        if self.args.mode != "benchmark":
            return
        digest = parameter_hash()
        for name, parameter in module.named_parameters():
            digest.update(name.encode("utf-8") + b"\0")
            digest.update(parameter.detach().cpu().contiguous().numpy().tobytes())
        module.parameter_sha256 = digest.hexdigest()
        if trainer.world_size > 1:
            gathered = [None] * trainer.world_size
            torch.distributed.all_gather_object(gathered, module.parameter_sha256)
            if len(set(gathered)) != 1:
                raise RuntimeError("Final parameter digest differs between DDP ranks.")

    def on_save_checkpoint(self, trainer, module, checkpoint):
        rng = {
            "python": random.getstate(),
            "numpy": np.random.get_state(),
            "torch": torch.get_rng_state(),
            "cuda": torch.cuda.get_rng_state(module.device),
        }
        if trainer.world_size > 1:
            gathered = [None] * trainer.world_size
            torch.distributed.all_gather_object(gathered, rng)
        else:
            gathered = [rng]
        checkpoint["evodrive_contract"] = self.contract
        checkpoint["evodrive_rng"] = gathered

    def on_load_checkpoint(self, trainer, module, checkpoint):
        if checkpoint["evodrive_contract"] != self.contract:
            raise ValueError("Resume data or settings changed")
        self.resume_rng = checkpoint["evodrive_rng"][trainer.global_rank]

    def on_train_start(self, trainer, module):
        if hasattr(self, "resume_rng"):
            rng = self.resume_rng
            random.setstate(rng["python"])
            np.random.set_state(rng["numpy"])
            torch.set_rng_state(rng["torch"].cpu())
            torch.cuda.set_rng_state(rng["cuda"].cpu(), module.device)
            # Lightning skips the epoch-start hook on a mid-epoch restart.
            module.on_train_epoch_start()


class RestartSampler(DistributedSampler):
    start_index = 0

    def __iter__(self):
        start = self.start_index
        self.start_index = 0
        return islice(super().__iter__(), start, None)


class RestartLoader(DataLoader):
    batches_consumed = 0

    def __init__(self, *args, epoch_batches, **kwargs):
        super().__init__(*args, **kwargs)
        self.epoch_batches = epoch_batches

    def state_dict(self):
        if self.batches_consumed == self.epoch_batches:
            return {"epoch": self.sampler.epoch + 1, "batches": 0}
        return {"epoch": self.sampler.epoch, "batches": self.batches_consumed}

    def load_state_dict(self, state):
        if not 0 <= state["batches"] < self.epoch_batches:
            raise ValueError("Checkpoint sampler position is outside the pinned epoch.")
        self.sampler.set_epoch(state["epoch"])
        self.batches_consumed = state["batches"]
        self.sampler.start_index = self.batches_consumed * self.batch_size

    def __iter__(self):
        if self.batches_consumed == self.epoch_batches:
            self.batches_consumed = 0
        return super().__iter__()


class PinnedLearning:
    def configure_run(self, args, datasets, approved, total_batches):
        self.args = args
        self.datasets = datasets
        self.approved = approved
        self.total_batches = total_batches

    def _loader(self, split):
        dataset = self.datasets[split]
        training = split == "train"
        options = {}
        loader = DataLoader
        if training:
            self._num_workers = self.args.workers
            loader = RestartLoader
            options["epoch_batches"] = self.total_batches
            options["sampler"] = RestartSampler(
                dataset,
                num_replicas=self.trainer.world_size,
                rank=self.global_rank,
                shuffle=True,
                seed=self.args.seed,
                drop_last=True,
            )
        return loader(
            dataset,
            batch_size=self.args.local_batch,
            drop_last=training,
            num_workers=self.args.workers,
            collate_fn=getattr(dataset, "collate_fn", None),
            pin_memory=True,
            **options,
        )

    def train_dataloader(self):
        return self._loader("train")

    def val_dataloader(self):
        # Identical, unpadded validation on all ranks keeps the aggregates exact.
        return self._loader("validation")

    def configure_optimizers(self):
        optimization = self.config.training.optimization
        optimizer = torch.optim.AdamW(
            self.model.parameters(),
            lr=optimization.learning_rate,
            weight_decay=optimization.weight_decay,
            betas=(self.args.adam_beta1, self.args.adam_beta2),
            eps=self.args.adam_eps,
            amsgrad=self.args.adam_amsgrad,
            fused=self.args.adam_fused,
        )
        # The batch budget is known before Lightning restores its train loader.
        total_steps = self.total_batches // self.args.accumulate * self.args.epochs
        if self.args.steps > 0:
            total_steps = min(total_steps, self.args.steps)
        if self.args.scheduler == "constant":
            warmup = int(self.args.warmup_fraction * total_steps)
            scheduler = torch.optim.lr_scheduler.LambdaLR(
                optimizer,
                lambda step: min(1.0, (step + 1) / max(1, warmup)),
            )
        else:
            scheduler = CosineAnnealingWarmRestartsWithWarmup(
                optimizer,
                T_0=max(1, total_steps // self.args.epochs),
                T_mult=2,
                warmup_fraction=optimization.lr_warmup_fraction,
                eta_min=optimization.lr_min,
            )
        return {
            "optimizer": optimizer,
            "lr_scheduler": {"scheduler": scheduler, "interval": "step"},
        }

    def _audit(self, split, batch):
        ids, views = check_batch(batch, self.approved[split])
        if split == "train" or self.trainer.is_global_zero:
            with (self.args.output / f"{split}-rank-{self.global_rank}.jsonl").open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(
                    json.dumps(
                        {
                            "step": self.global_step,
                            "epoch": self.current_epoch,
                            "manifest_sha256": self.args.manifest_sha256,
                            "scene_ids": ids,
                            "views": views,
                        }
                    )
                    + "\n"
                )

    def on_train_batch_start(self, batch, batch_idx):
        self._audit("train", batch)
        super().on_train_batch_start(batch, batch_idx)

    def validation_step(self, batch, batch_idx):
        self._audit("validation", batch)
        batch["current_gradient_step"] = self.global_step
        predictions = self.model(batch)
        losses, metrics = self.model.compute_loss(predictions, batch)
        weights = self._raw_model.per_task_loss_weights(self.current_epoch)
        denominator = sum(weights.values())
        weighted = {
            key: loss.float() * weights[key] / denominator
            for key, loss in losses.items()
        }
        planning = sum(
            value for key, value in weighted.items() if key in PLANNING_LOSSES
        )
        perception = sum(
            value for key, value in weighted.items() if key not in PLANNING_LOSSES
        )
        report = {
            "val/total": planning + perception,
            "val/planning_weighted": planning,
            "val/perception_weighted": perception,
        }
        report.update({f"val/{key}": value.float() for key, value in losses.items()})
        report.update(
            {
                f"val_metric/{key}": value.float().mean()
                if isinstance(value, torch.Tensor)
                else value
                for key, value in metrics.items()
                if isinstance(value, (int, float, torch.Tensor))
            }
        )
        self.log_dict(
            report,
            on_step=False,
            on_epoch=True,
            sync_dist=True,
            batch_size=len(batch["approved_scene_id"]),
        )


class ProductionLearning(PinnedLearning, LeadLightningModule):
    def _measure_flops_per_batch(self, batch):
        # Production keeps the normal copy-stream fence and skips the extra forward.
        pass


class BenchmarkLearning(PinnedLearning, MeasuredLEAD):
    pass


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("data_mode", choices=("official", "collected"))
    parser.add_argument(
        "--mode", choices=("benchmark", "production"), default="benchmark"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=OFFICIAL_MANIFEST)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--data-root", type=Path, default=ROOT / "Collected_Data")
    parser.add_argument(
        "--purpose", choices=("verification", "research"), default="research"
    )
    parser.add_argument("--version")
    parser.add_argument("--bundle-sha256")
    parser.add_argument("--canonical-host")
    parser.add_argument("--canonical-project")
    parser.add_argument("--canonical-python")
    parser.add_argument("--checkpoint", type=Path, default=INITIAL)
    parser.add_argument("--checkpoint-sha256", default=INITIAL_SHA)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--config-sha256")
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--resume-sha256")
    parser.add_argument("--gpus", type=int, default=1)
    parser.add_argument("--local-batch", type=int, default=2)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--accumulate", type=int, default=1)
    parser.add_argument("--learning-rate", type=float, default=1e-5)
    parser.add_argument("--weight-decay", type=float, default=0.01)
    parser.add_argument("--adam-beta1", type=float, default=0.9)
    parser.add_argument("--adam-beta2", type=float, default=0.999)
    parser.add_argument("--adam-eps", type=float, default=1e-8)
    parser.add_argument(
        "--adam-amsgrad", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument(
        "--adam-fused", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument("--lr-min", type=float, default=0.0)
    parser.add_argument("--scheduler", choices=("cosine", "constant"), default="cosine")
    parser.add_argument("--warmup-fraction", type=float, default=0.0)
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--steps", type=int)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--precision", choices=("bf16-mixed", "32-true"), default="bf16-mixed"
    )
    parser.add_argument("--save-every", type=int, default=100)
    parser.add_argument("--validate-every", type=int, default=1, help="Epoch interval")
    parser.add_argument(
        "--validation-batches", type=int, help="Benchmark limit per rank"
    )
    parser.add_argument(
        "--train-batches-per-epoch", type=int, help="Maximum batches per rank"
    )
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    args.steps = (
        args.steps if args.steps is not None else 2 if args.mode == "benchmark" else -1
    )
    if args.mode == "benchmark" and args.validation_batches is None:
        args.validation_batches = 2
    if args.validation_batches is not None and (
        args.validation_batches < 1 or args.mode != "benchmark"
    ):
        parser.error(
            "positive validation batch limit is available only in benchmark mode"
        )
    if args.data_mode == "official" and not args.manifest_sha256:
        if args.manifest.resolve() != OFFICIAL_MANIFEST:
            parser.error("nondefault official manifests require --manifest-sha256")
        args.manifest_sha256 = OFFICIAL_MANIFEST_SHA
    if args.data_mode == "collected" and not all(
        (args.version, args.manifest_sha256, args.bundle_sha256)
    ):
        parser.error(
            "collected replicas require version, manifest SHA-256 and bundle SHA-256"
        )
    if (
        min(
            args.gpus,
            args.local_batch,
            args.accumulate,
            args.epochs,
            args.save_every,
            args.validate_every,
        )
        < 1
    ):
        parser.error("batch, allocation and interval values must be positive")
    if (
        args.steps == 0
        or args.steps < -1
        or args.workers < 0
        or not 0 <= args.seed < 2**32
    ):
        parser.error("invalid steps, workers or seed")
    if (
        not math.isfinite(args.learning_rate)
        or args.learning_rate <= 0
        or not math.isfinite(args.weight_decay)
        or args.weight_decay < 0
        or not all(0 <= beta < 1 for beta in (args.adam_beta1, args.adam_beta2))
        or not math.isfinite(args.adam_eps)
        or args.adam_eps <= 0
        or not 0 <= args.lr_min <= args.learning_rate
        or not 0 <= args.warmup_fraction < 1
    ):
        parser.error("invalid optimizer settings")
    if args.train_batches_per_epoch is not None and (
        args.train_batches_per_epoch < args.accumulate
        or args.train_batches_per_epoch % args.accumulate
    ):
        parser.error(
            "training batches per epoch must contain complete accumulation windows"
        )
    if args.resume and (args.mode != "production" or not args.resume_sha256):
        parser.error("resume requires production mode and a trusted checkpoint SHA-256")
    if bool(args.resume) != bool(args.resume_sha256):
        parser.error("resume path and SHA-256 must be supplied together")
    for field in ("output", "manifest", "data_root", "checkpoint", "config", "resume"):
        path = getattr(args, field)
        if path is not None:
            path = path.resolve()
            path.relative_to(ROOT)
            setattr(args, field, path)
    return args


def run_trainer(args, config, module, contract):
    lightning = config.training.lightning
    strategy = "auto"
    if args.gpus > 1:
        strategy = DDPStrategy(
            broadcast_buffers=lightning.ddp_broadcast_buffers,
            # PyTorch 2.8 static DDP cannot start with an accumulation no_sync batch.
            static_graph=lightning.ddp_static_graph and args.accumulate == 1,
            gradient_as_bucket_view=lightning.ddp_gradient_as_bucket_view,
            timeout=timedelta(seconds=lightning.ddp_timeout_seconds),
        )
    checkpoint_folder = args.output / "checkpoints"
    periodic = ModelCheckpoint(
        dirpath=checkpoint_folder,
        every_n_train_steps=args.save_every,
        filename="step-{step}",
        save_top_k=1,
        monitor="step",
        mode="max",
    )
    latest = ModelCheckpoint(
        dirpath=checkpoint_folder,
        every_n_epochs=1,
        save_on_train_epoch_end=True,
        filename="epoch-{epoch}-step-{step}",
        save_top_k=0,
        save_last=True,
    )
    best = ModelCheckpoint(
        dirpath=checkpoint_folder,
        monitor="val/total",
        mode="min",
        filename="best-{epoch}-{step}",
        auto_insert_metric_name=False,
        save_top_k=1,
        save_on_train_epoch_end=False,
    )
    logger = CSVLogger(args.output, name="metrics", version=0)
    trainer = pl.Trainer(
        accelerator="gpu",
        devices=args.gpus,
        num_nodes=1,
        strategy=strategy,
        precision=args.precision,
        max_epochs=args.epochs,
        max_steps=args.steps,
        accumulate_grad_batches=args.accumulate,
        use_distributed_sampler=False,
        limit_train_batches=module.total_batches,
        limit_val_batches=args.validation_batches
        if args.validation_batches is not None
        else 1.0,
        check_val_every_n_epoch=args.validate_every,
        num_sanity_val_steps=0,
        callbacks=[RunChecks(args, contract), periodic, latest, best],
        plugins=[AtomicCheckpointIO()],
        enable_checkpointing=True,
        logger=logger,
        log_every_n_steps=1,
        enable_progress_bar=False,
        enable_model_summary=False,
        default_root_dir=args.output,
    )
    before = (
        check_resume(args.resume, args.resume_sha256, contract) if args.resume else 0
    )
    started = perf_counter()
    cpu_before = resource.getrusage(resource.RUSAGE_SELF)
    worker_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    trainer.fit(
        module, ckpt_path=args.resume, weights_only=False if args.resume else None
    )
    wall_seconds = perf_counter() - started
    cpu_after = resource.getrusage(resource.RUSAGE_SELF)
    worker_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if trainer.global_step <= before:
        raise RuntimeError("Training did not perform a new optimizer update")
    result = {
        "step": trainer.global_step,
        "new_optimizer_steps": trainer.global_step - before,
        "global_batch": args.local_batch * args.gpus,
        "effective_batch": args.local_batch * args.gpus * args.accumulate,
        "sampler_padding": False,
        "validation_replicated_per_rank": True,
        "wall_seconds": wall_seconds,
        "optimizer_steps_per_second": (trainer.global_step - before) / wall_seconds,
        "samples_per_second": (trainer.global_step - before)
        * args.local_batch
        * args.gpus
        * args.accumulate
        / wall_seconds,
        "peak_allocated_mib": torch.cuda.max_memory_allocated() / 2**20,
        "peak_rank_rss_mib": cpu_after.ru_maxrss / 1024,
        "peak_worker_rss_mib": worker_after.ru_maxrss / 1024,
        "cpu_seconds": sum(
            after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
            for before, after in (
                (cpu_before, cpu_after),
                (worker_before, worker_after),
            )
        ),
        "filesystem_input_blocks": (
            cpu_after.ru_inblock
            - cpu_before.ru_inblock
            + worker_after.ru_inblock
            - worker_before.ru_inblock
        ),
    }
    if args.mode == "benchmark":
        if not module.first_update:
            raise RuntimeError("Benchmark did not measure an optimizer update")
        result.update(
            gradient_norm=module.global_grad_norm,
            first_update=module.first_update,
            measured_steps=module.steps,
            parameter_sha256=module.parameter_sha256,
        )
    if trainer.is_global_zero:
        raw = args.output / "model_final.pth"
        temp = raw.with_suffix(".part")
        torch.save(module._raw_model.state_dict(), temp)
        sync_path(temp)
        os.replace(temp, raw)
        sync_path(raw.parent)
        module._raw_model.load_state_dict(
            torch.load(raw, map_location="cpu", weights_only=True), strict=True
        )
        result.update(
            checkpoint_sha256=sha256(raw),
            strict_reload=True,
            checkpoints={
                path.name: sha256(path) for path in checkpoint_folder.glob("*.ckpt")
            },
        )
        metric_row = None
        metrics_file = Path(logger.log_dir) / "metrics.csv"
        if metrics_file.exists():
            with metrics_file.open(newline="") as stream:
                for row in csv.DictReader(stream):
                    if row.get("val/total"):
                        metric_row = row
        result["validation_metrics"] = metric_row
    (args.output / f"rank-{trainer.global_rank}.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n"
    )


def main():
    args = parse_args()
    if args.preflight:
        args.output.mkdir(parents=True, exist_ok=True)
    if not args.preflight:
        verify_placement(torch, args.gpus, args.output)
    if sha256(args.checkpoint) != args.checkpoint_sha256:
        raise ValueError("Initial checkpoint SHA-256 mismatch")
    config_file = args.config or args.checkpoint.with_name("config.yaml")
    config_digest = sha256(config_file)
    expected_config = args.config_sha256 or (
        FILES["config.yaml"][1]
        if config_file == INITIAL.with_name("config.yaml")
        else None
    )
    if config_digest != expected_config:
        raise ValueError("Model config SHA-256 mismatch")
    if args.data_mode == "official":
        data_root = DATA
        logs = official_selection(args.manifest, args.manifest_sha256)
    else:
        if args.purpose == "research":
            record_research_approval(args)
        repo, manifest, rows, verified = active_replica(
            args.data_root,
            args.purpose,
            args.version,
            args.manifest_sha256,
            args.bundle_sha256,
        )
        data_root = repo.root / "raw" / rows["train"][0]["collection"]
    set_jpeg_decoder(decode_jpeg)
    set_png_decoder(decode_png)
    args.batch = args.local_batch * args.gpus
    args.samples = 0
    args.output.mkdir(parents=True, exist_ok=True)
    config = build_config(
        args,
        [],
        args.output,
        args.checkpoint,
        data_root=data_root,
        config_file=config_file,
    )
    config.apply_overrides(
        {
            "training": {
                "experiment": {"seed": args.seed, "initial_weights_file": None},
                "optimization": {
                    "learning_rate": args.learning_rate,
                    "weight_decay": args.weight_decay,
                    "lr_warmup_fraction": args.warmup_fraction,
                    "lr_min": args.lr_min,
                    "save_model_checkpoint": False,
                    "use_mixed_precision_training": args.precision == "bf16-mixed",
                },
                "lightning": {
                    "accumulate_grad_batches": args.accumulate,
                    "ddp_gradient_as_bucket_view": True,
                },
                "data": {"shuffle_scenes": False, "copy_batch_on_side_stream": False},
            },
        },
        is_user_override=True,
    )
    pl.seed_everything(args.seed, workers=True)
    torch.set_num_threads(1)
    torch.set_float32_matmul_precision("high")
    module_type = BenchmarkLearning if args.mode == "benchmark" else ProductionLearning
    module = load_identical_model(config, args.checkpoint, module_type=module_type)
    if args.data_mode == "official":
        datasets = {
            split: official_dataset(module._raw_model, config, names)
            for split, names in logs.items()
        }
        config.training.data.py123d_log_names = logs["train"]
    else:
        datasets = {
            split: dataset_for(repo, manifest, selected, config, verified=verified)
            for split, selected in rows.items()
        }
    approved = {split: identity_map(dataset) for split, dataset in datasets.items()}
    if (
        not approved["validation"]
        or approved["train"].keys() & approved["validation"].keys()
    ):
        raise ValueError("Training requires a separate nonempty validation split")
    total_batches = batches_per_epoch(
        len(datasets["train"]), args.batch, args.accumulate
    )
    if args.train_batches_per_epoch is not None:
        total_batches = min(total_batches, args.train_batches_per_epoch)
    if args.mode == "benchmark" and args.steps > 0:
        total_batches = min(total_batches, args.steps * args.accumulate)
    for dataset in datasets.values():
        validate_sample(dataset[0], config)
    contract = {
        "contract_version": 2,
        "code_revision": code_revision(),
        "lead_revision": "3764f79698922896638638df8062f2e064034610",
        "py123d_revision": json.loads(
            importlib.metadata.distribution("py123d").read_text("direct_url.json")
        )["vcs_info"]["commit_id"],
        "data_mode": args.data_mode,
        "purpose": args.purpose if args.data_mode == "collected" else "official",
        "version": args.version,
        "manifest_sha256": args.manifest_sha256,
        "bundle_sha256": args.bundle_sha256,
        "initial_sha256": args.checkpoint_sha256,
        "model_config_sha256": config_digest,
        **{
            name: getattr(args, name)
            for name in (
                "mode",
                "gpus",
                "local_batch",
                "workers",
                "accumulate",
                "learning_rate",
                "weight_decay",
                "adam_beta1",
                "adam_beta2",
                "adam_eps",
                "adam_amsgrad",
                "adam_fused",
                "scheduler",
                "lr_min",
                "warmup_fraction",
                "epochs",
                "steps",
                "seed",
                "precision",
                "save_every",
                "validate_every",
                "validation_batches",
                "train_batches_per_epoch",
            )
        },
    }
    if args.preflight or os.environ.get("SLURM_PROCID") == "0":
        (args.output / "run-contract.json").write_text(
            json.dumps(contract, indent=2) + "\n"
        )
        run_config.save_config(config)
    if args.preflight:
        print(
            json.dumps(
                {
                    "scenes": {key: len(value) for key, value in approved.items()},
                    "batches_per_rank_per_epoch": total_batches,
                }
            )
        )
        return
    module.configure_run(args, datasets, approved, total_batches)
    run_trainer(args, config, module, contract)


if __name__ == "__main__":
    main()
