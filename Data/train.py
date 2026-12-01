"""Fine-tune official Seed 0 using a registered, pinned set of approved views."""

import argparse
import json
import os
from pathlib import Path
import sys

import lightning.pytorch as pl
import torch
from lead.training import run_config
from lead.training.train import _build_trainer

from raw import confined, read_json, sha256, verify
from samples import (
    ExactDataset,
    ExactScenes,
    INITIAL,
    PERTURBATED,
    check_view,
    loader_for,
    scene_id,
    validate_sample,
)
from store import POLICY, Repository, VERSION


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "TFv6/tools"))
from train_phase4 import INITIAL_SHA, MeasuredLEAD, build_config, load_identical_model  # noqa: E402


def parse_pinned(repo, version, purpose, expected, split):
    if not VERSION.fullmatch(version) or purpose not in ("research", "verification"):
        raise ValueError("Unknown dataset version")
    with repo.session() as db:
        registration = db.execute(
            "SELECT sha256 FROM publications WHERE purpose=? AND version=?",
            (purpose, version),
        ).fetchone()
    if not registration or registration["sha256"] != expected:
        raise ValueError("Version is not registered with the requested manifest hash")
    folder = confined(
        repo.root, "datasets" if purpose == "research" else "verification", version
    )
    path = confined(folder, "manifest.json")
    if path.is_symlink() or sha256(path) != expected:
        raise ValueError("Dataset manifest SHA-256 mismatch")
    manifest = read_json(path)
    if manifest["version"] != version or manifest["purpose"] != purpose:
        raise ValueError("Manifest version or purpose mismatch")
    if manifest["policy_sha256"] != sha256(POLICY):
        raise ValueError("Manifest requires review under the current quality policy")
    for collection, source in manifest["sources"].items():
        _, quality_hash = repo.report(collection)
        if quality_hash != source["quality_hash"]:
            raise ValueError(
                f"Revalidated source requires a newly approved version: {collection}"
            )
    seen, included = set(), {"train": [], "validation": []}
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
            seen.add(row["id"])
        if name in included:
            included[name] = rows
    if not included[split]:
        raise ValueError(f"No approved scenes in {split}")
    return manifest, included


def dataset_for(repo, manifest, rows, config):
    loaders = {}
    for collection, source in manifest["sources"].items():
        root = confined(repo.root, "raw", collection)
        raw = verify(root, source["source_hash"])
        if (
            raw["files"] != source["files"]
            or raw["lead_revision"] != source["lead_revision"]
        ):
            raise ValueError(f"Raw contract mismatch: {collection}")
        relevant = [row for row in rows if row["collection"] == collection]
        if not relevant:
            continue
        loader = loader_for(
            root,
            raw,
            config,
            perturbated=any(row["view"] == PERTURBATED for row in relevant),
        )
        keys = loader.scenes.anchor_keys()
        indices = {key: i for i, key in enumerate(keys)}
        if len(indices) != len(keys):
            raise ValueError("Ambiguous official Scene sequence")
        loaders[collection] = loader, indices
    resolved = []
    for row in rows:
        loader, indices = loaders[row["collection"]]
        index = indices.get((row["log"], row["anchor_us"]))
        if index is None or loader.scenes[index].log_name != row["log"]:
            raise ValueError(
                f"Manifest Scene missing from official Dataset: {row['id']}"
            )
        check_view(loader, index, row["view"], (row["log"], row["anchor_us"]))
        resolved.append((row["id"], loader, index, row["view"]))
    return ExactDataset(config, ExactScenes(resolved))


class ManifestLEAD(MeasuredLEAD):
    def on_train_batch_start(self, batch, batch_idx):
        ids, views = batch["approved_scene_id"], batch["approved_view"]
        if (
            not ids
            or len(ids) != len(views)
            or any(
                self.approved.get(identity) != view
                for identity, view in zip(ids, views, strict=True)
            )
        ):
            raise ValueError("Trainer received a sample outside the pinned manifest")
        path = self.audit_output / f"batches-rank-{self.global_rank}.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "step": self.global_step,
                        "manifest_sha256": self.manifest_hash,
                        "scene_ids": ids,
                        "views": views,
                    }
                )
                + "\n"
            )
        super().on_train_batch_start(batch, batch_idx)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument(
        "--purpose", default="research", choices=("research", "verification")
    )
    parser.add_argument("--split", choices=("train", "validation"), default="train")
    parser.add_argument("--checkpoint", type=Path, default=INITIAL)
    parser.add_argument("--checkpoint-sha256", default=INITIAL_SHA)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpus", type=int, default=3)
    parser.add_argument("--local-batch", type=int, default=8)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--steps", type=int, default=2)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    for path in (
        args.data_root.resolve(),
        args.checkpoint.resolve(),
        args.output.resolve(),
        *([args.config.resolve()] if args.config else []),
    ):
        path.relative_to(ROOT)
    if args.gpus < 1 or args.local_batch < 1 or args.workers < 0 or args.steps < 1:
        raise ValueError("Invalid resource or training parameters")
    if args.split != "train" and not args.preflight:
        raise ValueError("Validation split cannot be submitted as training")
    repo = Repository(args.data_root)
    manifest, splits = parse_pinned(
        repo, args.version, args.purpose, args.manifest_sha256, args.split
    )
    rows = splits[args.split]
    if sha256(args.checkpoint) != args.checkpoint_sha256:
        raise ValueError("Initial checkpoint hash mismatch")
    args.batch = args.local_batch * args.gpus
    args.epochs = max(2, args.steps)
    args.samples = 0
    if len(rows) < args.batch and not args.preflight:
        raise ValueError(
            "Approved training set is smaller than a complete global batch"
        )
    data = repo.root / "raw" / rows[0]["collection"]
    config = build_config(
        args,
        [],
        args.output.resolve(),
        args.checkpoint.resolve(),
        data_root=data,
        config_file=args.config,
    )
    config.training.lightning.ddp_gradient_as_bucket_view = True
    datasets = {
        split: dataset_for(repo, manifest, selected, config)
        for split, selected in splits.items()
        if selected
    }
    dataset = datasets[args.split]
    if args.preflight:
        for index in range(len(dataset)):
            validate_sample(dataset[index], config)
        print(
            json.dumps(
                {"version": args.version, "split": args.split, "checked": len(dataset)}
            ),
            flush=True,
        )
        return
    validate_sample(dataset[0], config)
    if not os.environ.get("SLURM_JOB_ID") or torch.cuda.device_count() != args.gpus:
        raise ValueError(
            "Run training in a Slurm allocation with the requested GPU count"
        )
    if not torch.cuda.is_bf16_supported():
        raise ValueError("Training requires BF16")
    pl.seed_everything(0, workers=True)
    torch.set_num_threads(1)
    torch.set_float32_matmul_precision("high")
    args.output.mkdir(parents=True, exist_ok=True)
    if int(os.environ.get("SLURM_PROCID", "0")) == 0:
        run_config.save_config(config)
    module = load_identical_model(
        config, args.checkpoint, trained=True, module_type=ManifestLEAD
    )
    module._raw_model.build_dataset = lambda: dataset
    module.audit_output = args.output
    module.approved = {row["id"]: row["view"] for row in rows}
    module.manifest_hash = args.manifest_sha256
    trainer = _build_trainer(config)
    trainer.fit(module)
    if trainer.global_step < 1 or not module.first_update:
        raise RuntimeError("Training did not perform an optimizer update")
    evidence = {
        "rank": trainer.global_rank,
        "world_size": trainer.world_size,
        "steps": trainer.global_step,
        "manifest_sha256": args.manifest_sha256,
        "version": args.version,
        "purpose": args.purpose,
        "local_batch": args.local_batch,
        "workers_per_rank": args.workers,
        "sampling": type(trainer.train_dataloader.sampler).__name__,
        "global_grad_norm": module.global_grad_norm,
        "first_update": module.first_update,
        "measured_steps": module.steps,
    }
    if trainer.is_global_zero:
        checkpoint = sorted(args.output.glob("model_*.pth"))[-1]
        state = torch.load(checkpoint, map_location="cpu", weights_only=True)
        module._raw_model.load_state_dict(state, strict=True)
        evidence.update(
            checkpoint=checkpoint.name,
            checkpoint_sha256=sha256(checkpoint),
            initial_checkpoint_sha256=args.checkpoint_sha256,
            strict_reload=True,
        )
    (args.output / f"rank-{trainer.global_rank}.json").write_text(
        json.dumps(evidence, indent=2, allow_nan=False) + "\n"
    )


if __name__ == "__main__":
    main()
