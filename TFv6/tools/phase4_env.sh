# Source this in the training workspace or a Slurm job.
phase4_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
phase4_local="$phase4_root/TFv6/phase4-local"
mkdir -p "$phase4_local/tmp" "$phase4_local/cache"
export PY123D_DATA_ROOT="$phase4_root/Lead_Data"
export LEAD_OUTPUT_DIR_ROOT="$phase4_local"
export TMPDIR="$phase4_local/tmp" XDG_CACHE_HOME="$phase4_local/cache"
export HF_HOME="$phase4_local/cache/huggingface"
export TORCH_HOME="$phase4_local/cache/torch"
export MPLCONFIGDIR="$phase4_local/cache/matplotlib"
export LD_LIBRARY_PATH="$phase4_local${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export MPLBACKEND=Agg WANDB_MODE=disabled
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export NUMBA_NUM_THREADS=1 NUMBA_THREADING_LAYER=workqueue
export NUMBA_CACHE_DIR="$phase4_local/cache/numba"
export LEAD_RUNTIME_TYPE_CHECKING=false
export NCCL_P2P_DISABLE=1
unset LEAD_CONFIG PYTHONPATH PYTHONHOME
