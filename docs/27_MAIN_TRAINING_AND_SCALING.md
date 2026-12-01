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
