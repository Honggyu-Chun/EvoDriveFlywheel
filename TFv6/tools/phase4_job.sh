#!/usr/bin/env bash
set -euo pipefail
test -n "${SLURM_JOB_ID:-}"
source ./TFv6/tools/phase4_env.sh

test "$PWD" = "$phase4_root"
mode=$1
gpus=$2
output=$3
shift 3
output=$(realpath -m -- "$output")
case "$output" in
    "$phase4_root"/*) ;;
    *) exit 2 ;;
esac
mkdir -p "$output"
export NCCL_DEBUG=INFO
printf 'SLURM_JOB_ID=%s CUDA_VISIBLE_DEVICES=%s\n' "$SLURM_JOB_ID" "${CUDA_VISIBLE_DEVICES:-}"
nvidia-smi --query-gpu=index,memory.used,utilization.gpu --format=csv
nvidia-smi --query-gpu=timestamp,index,utilization.gpu,memory.used --format=csv,nounits -l 1 > "$output/gpu.csv" &
monitor=$!
trap 'kill "$monitor" 2>/dev/null || true; wait "$monitor" 2>/dev/null || true' EXIT
if test "$mode" = cuda; then
    "$phase4_root/TFv6/.venv/bin/python" -Bu - <<'PY'
import importlib.metadata as metadata
import json
import os
import torch
import lightning
import pyarrow
import py123d

assert torch.cuda.device_count() == 1
assert torch.cuda.is_bf16_supported(including_emulation=False)
x = torch.randn((256, 256), device="cuda", dtype=torch.bfloat16)
assert torch.isfinite(x @ x).all().item()
print(json.dumps({
    "torch": torch.__version__, "cuda": torch.version.cuda,
    "bf16": True, "gpu": torch.cuda.get_device_name(),
    "nccl": torch.cuda.nccl.version(), "arrow": pyarrow.__version__,
    "lightning": lightning.__version__,
    "py123d": metadata.version("py123d"),
    "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
}))
PY
else
    srun --kill-on-bad-exit=1 --ntasks="$gpus" \
        "$phase4_root/TFv6/.venv/bin/python" -Bu TFv6/tools/train_phase4.py "$mode" \
        --gpus "$gpus" --output "$output" "$@"
fi
