#!/usr/bin/env bash
set -euo pipefail
test -n "${SLURM_JOB_ID:-}"
profile=$1 data_mode=$2 output=$3 gpus=$4 batch=$5 workers=$6 accumulate=$7
p2p=$8 cpu_bind=$9 mem_bind=${10} mode=${11}
shift 11
source ./TFv6/tools/phase4_env.sh
test "$PWD" = "$phase4_root"
test "${SLURM_NTASKS:?}" = "$gpus"
test "${SLURM_JOB_NUM_NODES:?}" = 1
bind=()
case "$profile:${SLURM_JOB_PARTITION:?}" in
    main-8gpu:occ)
        export PATH="/opt/slurm/25.05.9/bin:/opt/slurm/25.05.9/sbin:$PATH"
        bind+=(--gpu-bind=none "--gres=gpu:rtx_a5000:$gpus")
        ;;
    validation-3gpu:gpu) test "$p2p" = disabled ;;
    *) exit 2 ;;
esac
[[ "$cpu_bind" == default ]] || bind+=("--cpu-bind=$cpu_bind")
[[ "$mem_bind" == default ]] || bind+=("--mem-bind=$mem_bind")
unset NCCL_P2P_DISABLE NCCL_P2P_LEVEL
case "$p2p" in
    disabled) export NCCL_P2P_DISABLE=1 ;;
    auto) ;;
    NODE|SYS) export NCCL_P2P_LEVEL="$p2p" ;;
    *) exit 2 ;;
esac
export NCCL_DEBUG=WARN
if [[ "$mode" == benchmark ]]; then
    export NCCL_DEBUG=INFO NCCL_DEBUG_SUBSYS=INIT,GRAPH,P2P
    export NCCL_DEBUG_FILE="$output/nccl-%h-%p.log"
    allowed=()
    for device_info in /proc/driver/nvidia/gpus/*/information; do
        [[ -r "$device_info" ]] || continue
        minor=$(awk '/^Device Minor:/ {print $NF}' "$device_info")
        if [[ "$minor" =~ ^[0-9]+$ && -r "/dev/nvidia$minor" && -w "/dev/nvidia$minor" ]]; then
            allowed+=("$(awk '/^GPU UUID:/ {print $NF}' "$device_info")")
        fi
    done
    if (( ${#allowed[@]} == gpus )); then
        ids=$(IFS=,; printf '%s' "${allowed[*]}")
        nvidia-smi --id="$ids" --query-gpu=timestamp,uuid,memory.used,utilization.gpu \
            --format=csv,nounits -l 1 > "$output/gpu.csv" &
        monitor=$!
        trap 'kill "$monitor" 2>/dev/null || true; wait "$monitor" 2>/dev/null || true' EXIT
    fi
fi
if [[ "$data_mode" == collective ]]; then
    command=(TFv6/tools/benchmark_collectives.py --gpus "$gpus" --output "$output" "$@")
else
    command=(Data/main_training.py "$data_mode" --mode "$mode" --local-batch "$batch"
        --gpus "$gpus" --workers "$workers" --output "$output" --accumulate "$accumulate" "$@")
fi
srun --kill-on-bad-exit=1 --ntasks="$gpus" "${bind[@]}" \
    TFv6/.venv/bin/python -Bu "${command[@]}"
