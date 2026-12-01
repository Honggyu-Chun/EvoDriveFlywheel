#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/../TFv6/tools/phase4_env.sh"
cd -- "$phase4_root"
if (( $# < 2 )); then
    echo 'Usage: Data/submit.sh VERSION MANIFEST_SHA256 [training options]' >&2
    exit 2
fi
version=$1
manifest=$2
shift 2
if ! [[ "$version" =~ ^v[0-9]{4,}$ && "$manifest" =~ ^[a-f0-9]{64}$ ]]; then
    echo 'Provide a published version ID and its lowercase SHA-256 digest.' >&2
    exit 2
fi
read -r gpus batch workers < <(TFv6/.venv/bin/python - <<'PY'
import json
with open('TFv6/training-speed.json', encoding='utf-8') as stream:
    profile = json.load(stream)
print(profile['gpus'], profile['local_batch'], profile['workers_per_rank'])
PY
)
run="Collected_Data/runs/${version}-$(date -u +%Y%m%dT%H%M%S)-$RANDOM"
mkdir -p -- "$run"
sbatch --parsable --partition=gpu --gres="gpu:a5000:$gpus" --nodes=1 \
    --ntasks-per-node="$gpus" --cpus-per-task=4 --mem=72G --time=02:00:00 \
    --chdir="$phase4_root" --output="$run/slurm-%j.log" --error="$run/slurm-%j.log" \
    --job-name=evodrive-manifest Data/job.sh --data-root Collected_Data --version "$version" \
    --manifest-sha256 "$manifest" --local-batch "$batch" --workers "$workers" --output "$run" "$@"
