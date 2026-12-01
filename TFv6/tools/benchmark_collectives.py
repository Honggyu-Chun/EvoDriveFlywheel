"""Measure NCCL AllReduce under the same Slurm GPU placement as training."""

import argparse
from datetime import timedelta
import json
import os
from pathlib import Path

import torch

from rank_contract import verify_placement


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--gpus", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mib", nargs="+", type=int, default=[1, 16, 64])
    parser.add_argument("--repeats", type=int, default=50)
    args = parser.parse_args()
    if (
        args.gpus < 2
        or not 1 <= args.repeats <= 500
        or not all(1 <= size <= 256 for size in args.mib)
    ):
        parser.error("Use two or more GPUs, 1–500 repeats, and 1–256 MiB per buffer.")
    verify_placement(torch, args.gpus, args.output)
    rank = int(os.environ["SLURM_PROCID"])
    device = torch.device("cuda", int(os.environ["SLURM_LOCALID"]))
    torch.cuda.set_device(device)
    rendezvous = args.output / f"collective-{os.environ['SLURM_JOB_ID']}.store"
    torch.distributed.init_process_group(
        backend="nccl",
        init_method=rendezvous.as_uri(),
        rank=rank,
        world_size=args.gpus,
        timeout=timedelta(seconds=120),
        device_id=device,
    )
    measurements = []
    try:
        for mib in args.mib:
            size = mib * 2**20
            value = torch.empty(size // 4, dtype=torch.float32, device=device)
            samples = []
            for index in range(args.repeats + 5):
                value.fill_(rank + 1)
                start = torch.cuda.Event(enable_timing=True)
                end = torch.cuda.Event(enable_timing=True)
                start.record()
                torch.distributed.all_reduce(value)
                end.record()
                if index >= 5:
                    samples.append((start, end))
            torch.cuda.synchronize(device)
            expected = args.gpus * (args.gpus + 1) // 2
            if not torch.all(value == expected).item():
                raise RuntimeError(
                    "AllReduce output differs from the expected rank sum."
                )
            average = sum(start.elapsed_time(end) for start, end in samples) / len(
                samples
            )
            measurements.append(
                {
                    "mib": mib,
                    "mean_ms": average,
                    "algorithm_gb_s": size / (average * 1e6),
                    "bus_gb_s": size
                    / (average * 1e6)
                    * 2
                    * (args.gpus - 1)
                    / args.gpus,
                    "expected_sum": expected,
                }
            )
        (args.output / f"allreduce-rank-{rank}.json").write_text(
            json.dumps(
                {
                    "rank": rank,
                    "nccl": torch.cuda.nccl.version(),
                    "repeats": args.repeats,
                    "measurements": measurements,
                },
                indent=2,
            )
            + "\n"
        )
    finally:
        torch.distributed.destroy_process_group()


if __name__ == "__main__":
    main()
