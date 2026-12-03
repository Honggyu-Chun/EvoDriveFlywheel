#!/usr/bin/env bash
# Run the isolated DATA verification tools with project-local runtime paths.
set -euo pipefail

fail() {
    printf '%s\n' "$1" >&2
    exit 2
}

approved_root=${EVO_PHASE6_DATA_ROOT:-}
if [[ "$approved_root" != /* || "$approved_root" == / ]] ||
   ! project=$(realpath -e -- "$approved_root") ||
   [[ "$project" != "$approved_root" || ! -d "$project" ]]; then
    fail 'Set EVO_PHASE6_DATA_ROOT to the approved DATA project’s direct, absolute path.'
fi

source_path=${BASH_SOURCE[0]}
[[ "$source_path" = /* ]] || source_path="$PWD/$source_path"
if [[ "$source_path" == */../* ]] ||
   ! script=$(realpath -se -- "$source_path") ||
   [[ ! -f "$script" || "$script" != "$(realpath -e -- "$source_path")" ]]; then
    fail 'Use a direct Phase 6 launcher path.'
fi
checkout=${script%/Data/phase6_run.sh}
case "$checkout" in
    "$project/.phase6-data-w3"|"$project/.phase6-data-live-ingest"|"$project/.phase6-data-native-capture"|\
    "$project/.phase6-data-video-tiers"|"$project/.phase6-data-native-diagnosis-review"|\
    "$project/.phase6-data-reference-handoff") ;;
    *) fail 'Phase 6 checkout is outside its approved DATA workspace.' ;;
esac

in_project() {
    local path=$1 actual
    if [[ "$path" == "$project/"* ]] && actual=$(realpath -m -- "$path") && [[ "$actual" == "$project/"* ]]; then
        printf '%s\n' "$actual"
    else
        fail "Path outside the approved DATA project: $path"
    fi
}

direct_project_path() {
    local path=$1 actual
    actual=$(in_project "$path")
    [[ "$actual" == "$path" ]] || fail "Use a direct DATA project path: $path"
}

transfer="$project/.phase6-data-w3-transfer"
runtime="$transfer/runtime"
paths=(
    "$transfer" "$transfer/incoming" "$transfer/evaluation" "$transfer/proof"
    "$transfer/feature-exchange" "$runtime" "$runtime/tmp" "$runtime/logs"
    "$runtime/output" "$runtime/config" "$runtime/state" "$runtime/data"
    "$runtime/cache" "$runtime/cache/huggingface" "$runtime/cache/huggingface/hub"
    "$runtime/cache/huggingface/datasets" "$runtime/cache/huggingface/assets"
    "$runtime/cache/huggingface/xet" "$runtime/cache/torch" "$runtime/cache/matplotlib"
    "$runtime/cache/numba" "$runtime/cache/pycache"
)
for path in "${paths[@]}"; do
    direct_project_path "$path"
done

venv="$project/TFv6/.venv"
jpeg="$project/TFv6/phase4-local"
lead_data="$project/Lead_Data"
direct_project_path "$venv/bin"
direct_project_path "$jpeg"
direct_project_path "$lead_data"
direct_project_path "$checkout/TFv6/tools"
python=$(in_project "$venv/bin/python")
[[ "$python" == "$venv/"* && -f "$python" && -x "$python" ]] ||
    fail 'Phase 6 requires a project-local Python executable inside TFv6/.venv.'
in_project "$jpeg/libturbojpeg.so.0" >/dev/null
if [[ -n ${EVO_TEST_RAW:-} ]]; then
    direct_project_path "$EVO_TEST_RAW"
    [[ -d "$EVO_TEST_RAW" ]] || fail "Missing regression input: $EVO_TEST_RAW"
    export EVO_TEST_RAW
fi

umask 077
mkdir -p -- "${paths[@]}"
export TMPDIR="$runtime/tmp" TMP="$runtime/tmp" TEMP="$runtime/tmp"
export XDG_CACHE_HOME="$runtime/cache" XDG_CONFIG_HOME="$runtime/config"
export XDG_STATE_HOME="$runtime/state" XDG_DATA_HOME="$runtime/data"
export HF_HOME="$XDG_CACHE_HOME/huggingface" HF_HUB_CACHE="$XDG_CACHE_HOME/huggingface/hub"
export HF_DATASETS_CACHE="$HF_HOME/datasets" HF_ASSETS_CACHE="$HF_HOME/assets" HF_XET_CACHE="$HF_HOME/xet"
export TORCH_HOME="$XDG_CACHE_HOME/torch" MPLCONFIGDIR="$XDG_CACHE_HOME/matplotlib"
export NUMBA_CACHE_DIR="$XDG_CACHE_HOME/numba" PYTHONPYCACHEPREFIX="$XDG_CACHE_HOME/pycache"
export LEAD_OUTPUT_DIR_ROOT="$runtime/output" PY123D_DATA_ROOT="$lead_data"
export VIRTUAL_ENV="$venv" LD_LIBRARY_PATH="$jpeg" PYTHONNOUSERSITE=1
export PYTHONPATH="$checkout/Data:$checkout/TFv6/tools"
export CUDA_VISIBLE_DEVICES='' LEAD_RUNTIME_TYPE_CHECKING=false OMP_NUM_THREADS=1
unset LEAD_CONFIG PYTHONHOME TRANSFORMERS_CACHE HUGGINGFACE_HUB_CACHE

cd -- "$checkout"
# Invoke the venv entry point so Python continues using its venv configuration.
[[ "$python" == "$(realpath -e -- "$venv/bin/python")" ]] ||
    fail 'The project-local Python executable changed during setup.'
exec "$venv/bin/python" -B "$@"
