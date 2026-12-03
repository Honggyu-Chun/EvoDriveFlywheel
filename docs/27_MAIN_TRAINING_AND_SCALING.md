# 27 · 본 학습 운영과 확장 검증

`TFv6/tools/submit_training.sh`는 명시한 서버 프로필에서 한 노드에 GPU당 Slurm Task 한 개를 요청한다. `validation-3gpu`는 `gpu`·`a5000`과 P2P 비활성화가 기본이다. `main-8gpu`는 `occ`·`rtx_a5000`과 1·2·4·8장을 지원하며 기본 요청은 1장, Local Batch 2, worker 2다. `--dry-run`은 명령을 출력하고 `--test-only`는 Slurm의 예약 가능 시각을 조회한다. 이 프로필에서는 각 rank가 Job의 GPU 전체를 보고 `SLURM_LOCALID`로 장치를 선택한다. rank당 한 장만 보이는 별도 마스킹 모드는 시작 단계에서 차단한다.

```bash
TFv6/tools/submit_training.sh main-8gpu official TFv6/phase4-local/run-001 \
  --gpus 1 --cpus-per-task 4 --memory 24G --time 00:15:00 \
  --local-batch 2 --workers 2 --accumulate 1 --mode benchmark -- \
  --steps 2 --save-every 2
```

출력 경로는 저장소 안의 새 디렉터리를 사용한다. 수집 데이터는 `collected`로 선택하고 아래와 같이 배포 ID를 고정한다.

```bash
TFv6/tools/submit_training.sh main-8gpu collected Collected_Data/runs/run-002 \
  --gpus 2 --cpus-per-task 4 --memory 32G --time 02:00:00 --mode production -- \
  --purpose research --version "$version" --manifest-sha256 "$manifest_sha" \
  --bundle-sha256 "$bundle_sha" --canonical-host "$canonical_ssh" \
  --canonical-project "$canonical_project" --canonical-python "$canonical_python" \
  --epochs 5 --learning-rate 0.00001 --weight-decay 0.01 --scheduler cosine \
  --warmup-fraction 0.05 --seed 0 --precision bf16-mixed --save-every 100 --validate-every 1
```

Global Batch는 GPU 수 × Local Batch이고 Effective Batch는 여기에 gradient accumulation을 곱한다. 훈련 sampler와 DataLoader는 rank 간 중복을 피하기 위해 남는 항목을 버리고 epoch 마지막의 불완전한 accumulation 구간도 제외한다. 한 번의 optimizer update를 만들 수 없으면 중단한다. Train과 Validation은 독립적인 목록 및 배치 게이트를 사용한다. Validation은 모든 rank에서 같은 목록 순으로 실행하고, 검증 표본의 padding이나 랜덤 학습 augmentation 없이 weighted planning·perception·total loss와 공개되는 모델 Metric을 계산한다. Benchmark 기본 검증은 rank당 2 Batch이고 Production은 전체 Validation을 사용한다.

Benchmark는 첫 optimizer update의 Gradient와 Backbone·Planning Decoder 변화, rank 간 일치, CUDA Event 시간을 기록한다. Production은 CSV에 손실을 기록하고 배치별 Scene/View 기록을 점진적으로 남긴다. 두 모드는 실행 계약과 rank 배치를 저장한다. CUDA·NCCL 초기 검증은 학습 전에 한 번 실행한다. 정확한 Scene/View 계약이 적용된 Cache는 후속 검증 전까지 비활성 상태다.

체크포인트는 Lightning 전체 상태 `.ckpt`와 평가용 `model_final.pth`로 제공한다. 저장 간격과 Validation 간격을 설정한다. `last.ckpt`는 epoch 종료 시 갱신하며 Step 체크포인트와 검증 손실 최저 체크포인트도 별도로 저장한다. 새 출력 경로에서 `--resume <checkpoint> --resume-sha256 <sha256>`를 전달하고 기존 실험 설정과 Manifest를 유지한다. Checkpoint의 모델·optimizer·scheduler·loop·RNG 상태를 복원한다. 누락되거나 변조된 checkpoint와 다른 Dataset Version은 시작을 차단한다.

분산 sampler는 Seed와 Epoch로 재구성한다. Prefetch 중인 데이터와 worker별 진행 상태, Slurm SIGKILL 직전의 미저장 작업은 복원되지 않는다. 강제 종료 후에는 디스크에 완전히 저장된 직전 checkpoint를 선택한다. 정확한 연속 학습과의 일치 범위는 실제 검증 결과에 기록한다. [Phase 5.2 검증 기록](28_PHASE5_2_VERIFICATION.md)

CARLA 평가 전 학습 서버와 E2E PC에서 `sha256sum`을 대조한다. `model_final.pth`는 평가 실행 디렉터리에서 `model_0030.pth` 이름으로 배치하고 같은 실행의 `config.yaml`을 사용한다. 두 공식 Route `27529`, `25975`를 동일한 Seed 0 설정으로 평가한다. [기존 CARLA 실행 명령](16_FINE_TUNING_BASELINE_VERIFICATION.md#재현)

```bash
# 승인된 전송 경로와 비어 있는 평가 디렉터리를 사용한다.
sha256sum "$run/model_final.pth"
rsync -a -- "$run/model_final.pth" "$approved_e2e_ssh:$eval_dir/model_0030.pth"
rsync -a -- "$run/config.yaml" "$approved_e2e_ssh:$eval_dir/config.yaml"

# E2E PC에서 실행한다.
sha256sum "$eval_dir/model_0030.pth"
for route in 27529 25975; do
  NUMBA_NUM_THREADS=2 TFv6/.venv/bin/python -Bu CARLA/tools/run_carla_baseline.py \
    --route "$route" --checkpoint-dir "$eval_dir" --runs-dir CARLA/runs/phase52
done
```

## 확장 및 로더 실측

RTX A5000에서 NCCL 2.27.3, 1·16·64 MiB, 준비 5회와 본 측정 50회로 AllReduce를 실행했다. 4장 비교는 동일 NUMA였고 8장은 두 NUMA를 사용했다. Slurm의 `--cpu-bind cores --mem-bind local`과 rank별 CPU 목록을 확인했다. 64 MiB의 rank 중앙값 bus bandwidth는 다음과 같다.

| P2P 설정 | 4-GPU Job · GB/s | 8-GPU Job · GB/s | 실제 NCCL 전송 로그 |
|---|---:|---:|---|
| 비활성 | 3558 · 14.65 | 3562 · 7.94 | `SHM/direct/direct` |
| 자동 | 3559 · 14.69 | 3563 · 7.93 | `SHM/direct/direct` |
| NODE | 3560 · 14.67 | 3565 · 7.94 | `SHM/direct/direct` |
| SYS | 3561 · 21.35 | 3566 · 21.78 | `P2P/CUMEM` |

```bash
TFv6/tools/submit_training.sh main-8gpu collective TFv6/phase4-local/sweep-8-sys \
  --gpus 8 --p2p SYS --cpus-per-task 6 --memory 64G --mem-bind local -- --repeats 50
```

4장, P2P 비활성, 검증 한 Batch 및 학습 6 Step에서 다음 후보를 측정했다. 배치 처리율은 rank별 첫 Batch를 제외한 중앙값 중 가장 느린 rank로 계산했다. Fit 처리율은 초기화·검증·저장을 포함한다.

| Job | Local Batch | worker/rank | 배치 samples/s | Fit samples/s | 최대 rank VRAM |
|---:|---:|---:|---:|---:|---:|
| 3567 | 2 | 1 | 60.79 | 5.01 | 3,535 MiB |
| 3568 | 2 | 2 | 54.44 | 4.95 | 3,535 MiB |
| 3569 | 2 | 4 | 59.87 | 4.75 | 3,535 MiB |
| 3570 | 4 | 2 | 76.36 | 9.18 | 5,462 MiB |
| 3571 | 8 | 2 | 88.45 | 16.06 | 9,295 MiB |
| 3572 | 12 | 2 | 91.57 | 20.85 | 13,127 MiB |
| 3573 | 16 | 2 | 92.49 | 26.00 | 16,927 MiB |

4장에서는 Local Batch 8과 worker 2를 장시간 파일럿의 시작점으로 잡았다. 이 조합은 batch 16의 짧은 배치 처리율의 약 96%를 보였고 GPU당 메모리 여유가 컸다. worker 1·2·4의 비교는 Local Batch 2 조건에 한정된다. 검증 서버는 기존 P2P 비활성 설정 및 Phase 4에서 확인한 worker 설정을 유지한다.

Global Batch를 바꾼 첫 1·2·4·8장 검증과 별도로, Effective Batch를 16으로 고정한 실험에서 각 optimizer step의 16개 Scene/View 목록이 네 구성 모두 일치했고 padding 중복은 없었다. Job 3574·3576·3577·3578의 배치 구간 처리율은 각각 21.10·35.73·55.02·66.01 samples/s였다. 1장 기준 배치 구간의 확장 효율은 2장 84.7%, 4장 65.2%, 8장 39.1%였다. Fit 처리율은 각각 3.38·3.39·3.32·3.17 samples/s였으며, 두 optimizer step만 실행하는 짧은 시험에서는 초기화·검증·저장의 비중이 크다.

동일 시각에 시작한 두 4-GPU Job 3587·3588은 서로 다른 NUMA 그룹에서 각각 6 optimizer step을 완료했다. 이 경우 `--enforce-gres-binding --mem-bind local`을 사용했다. 한 노드의 모든 GPU를 쓰는 실험과 두 독립 실험 사이에서 스케줄링 목적에 맞춰 선택할 수 있다. 8-GPU `--p2p SYS`는 Job 3581의 실제 학습에서도 검증되었으므로 같은 서버의 장시간 통신 성능 비교에 우선 사용할 수 있다.
