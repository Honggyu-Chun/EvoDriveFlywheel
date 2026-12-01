"""Check Slurm rank placement before Lightning initializes a CUDA process group."""

import json
import os
from pathlib import Path
from time import monotonic, sleep


def rank_placement(env, gpus, visible_count):
    if not env.get("SLURM_JOB_ID") or not env.get("SLURM_STEP_ID"):
        raise ValueError("Run training inside a Slurm job step.")
    rank, local_rank, world, nodes = (
        int(env[name])
        for name in (
            "SLURM_PROCID",
            "SLURM_LOCALID",
            "SLURM_NTASKS",
            "SLURM_JOB_NUM_NODES",
        )
    )
    if nodes != 1 or world != gpus or not 0 <= rank == local_rank < gpus:
        raise ValueError("Slurm ranks must match the single-node GPU request.")
    if gpus > 1 and visible_count == 1:
        raise ValueError(
            "Per-task GPU masking found. This Lightning launcher needs shared job visibility."
        )
    if visible_count != gpus:
        raise ValueError(
            f"CUDA visibility differs from the Slurm GPU request. Expected {gpus}, "
            f"CUDA reports {visible_count}, visible IDs are {env.get('CUDA_VISIBLE_DEVICES')!r}."
        )
    step_devices = (env.get("SLURM_STEP_GPUS") or env.get("SLURM_JOB_GPUS", "")).split(
        ","
    )
    if len(set(step_devices)) != gpus or not all(
        item.isdecimal() for item in step_devices
    ):
        raise ValueError("Slurm step GRES IDs differ from the requested GPU count.")
    return rank, local_rank


def check_placements(records, gpus):
    if len(records) != gpus or {record["rank"] for record in records} != set(
        range(gpus)
    ):
        raise ValueError("Missing or duplicate Slurm ranks.")
    if len({record["gpu_uuid"] for record in records}) != gpus:
        raise ValueError("Multiple ranks selected the same GPU UUID.")


def verify_placement(torch, gpus, output):
    job = os.environ.get("SLURM_JOB_ID", "")
    memberships = Path("/proc/self/cgroup").read_text().splitlines()
    if not job.isdecimal() or not any(
        f"job_{job}" in line.split(":", 2)[-1].split("/") for line in memberships
    ):
        raise ValueError("Process does not belong to its Slurm job cgroup.")
    rank, local_rank = rank_placement(os.environ, gpus, torch.cuda.device_count())
    ident = f"{os.environ['SLURM_JOB_ID']}-{os.environ['SLURM_STEP_ID']}"
    placement = {
        "rank": rank,
        "local_rank": local_rank,
        "world_size": gpus,
        "job_id": os.environ["SLURM_JOB_ID"],
        "step_id": os.environ["SLURM_STEP_ID"],
        "gpu_uuid": str(torch.cuda.get_device_properties(local_rank).uuid),
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "slurm_step_gpus": os.environ.get("SLURM_STEP_GPUS"),
        "slurm_job_gpus": os.environ.get("SLURM_JOB_GPUS"),
        "slurm_cpu_bind": os.environ.get("SLURM_CPU_BIND"),
        "slurm_mem_bind": os.environ.get("SLURM_MEM_BIND"),
        "device_files": [
            path.name
            for path in sorted(Path("/dev").glob("nvidia[0-9]*"))
            if os.access(path, os.R_OK | os.W_OK)
        ],
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
        "numa_memory_allowed": next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/self/status").read_text().splitlines()
            if line.startswith("Mems_allowed_list:")
        ),
        "p2p_disabled": os.environ.get("NCCL_P2P_DISABLE"),
        "p2p_level": os.environ.get("NCCL_P2P_LEVEL"),
    }
    if len(placement["device_files"]) != gpus:
        raise ValueError("Device cgroup access differs from the requested GPU count.")
    allowed_uuids = set()
    for device in Path("/proc/driver/nvidia/gpus").glob("*/information"):
        values = dict(
            line.split(":", 1)
            for line in device.read_text().splitlines()
            if ":" in line
        )
        if (
            f"nvidia{values.get('Device Minor', '').strip()}"
            in placement["device_files"]
        ):
            allowed_uuids.add(values["GPU UUID"].strip().removeprefix("GPU-").lower())
    if placement["gpu_uuid"].lower().removeprefix("gpu-") not in allowed_uuids:
        raise ValueError(
            "CUDA GPU UUID is outside the rank's cgroup device allocation."
        )
    output.mkdir(parents=True, exist_ok=True)
    path = output / f"placement-{ident}-{rank}.json"
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(placement, stream, indent=2)
    os.link(temp, path)
    temp.unlink()

    paths = [output / f"placement-{ident}-{index}.json" for index in range(gpus)]
    deadline = monotonic() + 120
    while not all(candidate.is_file() for candidate in paths):
        if monotonic() > deadline:
            raise RuntimeError("Slurm ranks did not all report GPU placement.")
        sleep(0.2)
    check_placements([json.loads(path.read_text()) for path in paths], gpus)


def check_collective(torch, trainer, module, gpus, output):
    if trainer.world_size != gpus or module.device.index != int(
        os.environ["SLURM_LOCALID"]
    ):
        raise ValueError("Lightning rank, device or world size differs from Slurm.")
    with torch.cuda.device(module.device):
        bf16 = torch.cuda.is_bf16_supported(including_emulation=False)
    if trainer.precision == "bf16-mixed" and not bf16:
        raise ValueError("Native BF16 is unavailable on this rank.")
    x = torch.ones(
        (64, 64), device=module.device, dtype=torch.bfloat16 if bf16 else torch.float32
    )
    result = (x @ x)[0, 0].float() + trainer.global_rank
    backend = None
    if gpus > 1:
        backend = torch.distributed.get_backend()
        if backend != "nccl":
            raise ValueError("GPU DDP must initialize NCCL.")
        torch.distributed.all_reduce(result)
    expected = 64 * gpus + gpus * (gpus - 1) // 2
    if result.item() != expected:
        raise RuntimeError("CUDA or NCCL collective returned an incorrect result.")
    (output / f"collective-rank-{trainer.global_rank}.json").write_text(
        json.dumps(
            {
                "backend": backend,
                "nccl_version": torch.cuda.nccl.version(),
                "result": result.item(),
                "bf16": bf16,
            }
        )
        + "\n",
        encoding="utf-8",
    )
