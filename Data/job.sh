#!/usr/bin/env bash
set -euo pipefail
source ./TFv6/tools/phase4_env.sh
test "$PWD" = "$phase4_root"
test -n "${SLURM_JOB_ID:-}"
srun --kill-on-bad-exit=1 --ntasks="$SLURM_NTASKS" \
    TFv6/.venv/bin/python -Bu Data/train.py --gpus "$SLURM_NTASKS" "$@"
