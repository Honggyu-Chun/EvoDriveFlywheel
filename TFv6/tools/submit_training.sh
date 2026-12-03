#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd -- "$root"
usage() {
    echo 'Usage: TFv6/tools/submit_training.sh PROFILE official|collected|collective OUTPUT [resource options] -- [training options]' >&2
    exit 2
}
fail() { echo "$*" >&2; exit 2; }
(( $# >= 3 )) || usage
profile=$1
data_mode=$2
output=$(realpath -m -- "$3")
shift 3
case "$profile" in
    validation-3gpu)
        partition=gpu gres=a5000 gpus=3 cpus=4 memory=72G time=02:00:00
        batch=8 workers=2 p2p=disabled cpu_bind=default mem_bind=default
        ;;
    main-8gpu)
        export PATH="/opt/slurm/25.05.9/bin:/opt/slurm/25.05.9/sbin:$PATH"
        partition=occ gres=rtx_a5000 gpus=1 cpus=4 memory=16G time=00:30:00
        batch=2 workers=2 p2p=disabled cpu_bind=cores mem_bind=default
        ;;
    *) fail "Unknown training profile: $profile" ;;
esac
case "$data_mode" in official|collected|collective) ;; *) usage ;; esac
[[ "$output" == "$root/"* && "$output" != *%* ]] || fail 'Output must be inside the workspace and cannot contain %.'
nodes=1 tasks= accumulate=1 mode=benchmark dry_run=0 test_only=0 wait_job=0 enforce_gres=0
while (( $# )); do
    case "$1" in
        --) shift; break ;;
        --dry-run) dry_run=1; shift; continue ;;
        --test-only) test_only=1; shift; continue ;;
        --wait) wait_job=1; shift; continue ;;
        --enforce-gres-binding) enforce_gres=1; shift; continue ;;
    esac
    (( $# >= 2 )) || usage
    case "$1" in
        --gpus) gpus=$2 ;;
        --partition) [[ "$2" == "$partition" ]] || fail "Profile requires partition $partition" ;;
        --gres-type) [[ "$2" == "$gres" ]] || fail "Profile requires GRES type $gres" ;;
        --nodes) nodes=$2 ;;
        --tasks) tasks=$2 ;;
        --cpus-per-task) cpus=$2 ;;
        --memory) memory=$2 ;;
        --time) time=$2 ;;
        --local-batch) batch=$2 ;;
        --workers) workers=$2 ;;
        --accumulate) accumulate=$2 ;;
        --p2p) p2p=$2 ;;
        --cpu-bind) cpu_bind=$2 ;;
        --mem-bind) mem_bind=$2 ;;
        --mode) mode=$2 ;;
        *) fail "Unknown resource option: $1" ;;
    esac
    shift 2
done
case "$profile:$gpus" in
    validation-3gpu:1|validation-3gpu:2|validation-3gpu:3|main-8gpu:1|main-8gpu:2|main-8gpu:4|main-8gpu:8) ;;
    *) fail 'GPU count is unsupported by the selected profile.' ;;
esac
[[ "$nodes" == 1 && "${tasks:-$gpus}" == "$gpus" ]] || fail 'Request one node and one task per GPU.'
for number in "$cpus" "$batch" "$accumulate"; do
    [[ "$number" =~ ^[1-9][0-9]{0,4}$ ]] || fail 'Invalid CPU, batch or gradient accumulation count.'
done
[[ "$workers" =~ ^(0|[1-9][0-9]{0,4})$ && "$workers" -lt "$cpus" ]] || fail 'Reserve one CPU per rank for training.'
[[ "$memory" =~ ^[1-9][0-9]*[KMGT]?$ && "$time" =~ ^([0-9]+-)?[0-9]+(:[0-9]{2}){0,2}$ ]] || fail 'Invalid memory or time limit.'
case "$p2p" in disabled|auto|NODE|SYS) ;; *) fail 'Invalid NCCL P2P mode.' ;; esac
[[ "$profile" != validation-3gpu || "$p2p" == disabled ]] || fail 'The validation server requires P2P disabled.'
case "$cpu_bind" in default|none|cores|threads|sockets|ldoms) ;; *) fail 'Invalid CPU binding.' ;; esac
case "$mem_bind" in default|none|local) ;; *) fail 'Invalid memory binding.' ;; esac
case "$mode" in benchmark|production) ;; *) fail 'Invalid training mode.' ;; esac
if [[ "$data_mode" == collective && ( "$gpus" == 1 || "$mode" != benchmark ) ]]; then
    fail 'Collective benchmarks require multiple GPUs and benchmark mode.'
fi
for arg in "$@"; do
    case "${arg%%=*}" in
        --gpus|--batch|--local-batch|--workers|--accumulate|--output)
            fail "Pass training resources before --: $arg" ;;
    esac
done
command=(sbatch --parsable "--partition=$partition" "--gres=gpu:$gres:$gpus"
    --nodes=1 "--ntasks-per-node=$gpus" "--cpus-per-task=$cpus" "--mem=$memory" "--time=$time"
    --job-name=evodrive-training "--chdir=$root" "--output=$output/slurm-%j.log" "--error=$output/slurm-%j.log")
(( ! test_only )) || command+=(--test-only)
(( ! wait_job )) || command+=(--wait)
(( ! enforce_gres )) || command+=(--gres-flags=enforce-binding)
command+=(TFv6/tools/training_job.sh "$profile" "$data_mode" "$output" "$gpus" "$batch" "$workers"
    "$accumulate" "$p2p" "$cpu_bind" "$mem_bind" "$mode" "$@")
if (( dry_run )); then
    printf '%q ' "${command[@]}"
    printf '\n'
    exit
fi
sinfo -h -p "$partition" -o '%a|%G' |
    awk -F'|' -v type="gpu:$gres" -v count="$gpus" '
        $1 == "up" { n=split($2, entries, ",gpu:")
            for (i=1; i<=n; i++) {
                entry=entries[i]
                if (i>1) entry="gpu:" entry
                if (index(entry, type ":")==1 && substr(entry,length(type)+2)+0 >= count) found=1
            }
        }
        END { exit !found }
    ' || fail 'Slurm did not report the requested partition and typed GPU capacity.'
if (( ! test_only )); then
    mkdir -p -- "$(dirname -- "$output")"
    mkdir -- "$output"
fi
exec "${command[@]}"
