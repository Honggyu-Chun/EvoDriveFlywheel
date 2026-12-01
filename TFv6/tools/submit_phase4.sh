#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/phase4_env.sh"
cd -- "$phase4_root"
mode=$1
gpus=$2
run=$3
shift 3
case "$gpus" in 1|2|3) ;; *) exit 2 ;; esac
[[ "$run" =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*$ ]]
output="$phase4_local/$run"
mkdir -p "$output"
sbatch --parsable --partition=gpu --gres="gpu:a5000:$gpus" --nodes=1 \
    --ntasks-per-node="$gpus" --cpus-per-task=3 --mem=24G --time=00:30:00 \
    --job-name="evodrive-$run" --chdir="$phase4_root" \
    --output="$output/slurm-%j.out" --error="$output/slurm-%j.err" \
    TFv6/tools/phase4_job.sh "$mode" "$gpus" "$output" "$@"
