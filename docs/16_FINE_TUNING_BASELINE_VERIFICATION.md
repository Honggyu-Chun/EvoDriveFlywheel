# 16 · TFv6 fine-tuning 및 CARLA 회귀 검증

공식 seed 0에서 시작해 Slurm에서 A5000 single-GPU 학습과 3-GPU DDP를 실행했다. 독립 validation 로그의 진단과 CARLA 폐루프에는 single-GPU small run에서 생성한 체크포인트를 사용했다. [실측 JSON](phase4/results.json) · [공식 원본 manifest](phase4/dataset_manifest.json)

## 학습 설정

| 항목 | 실제 설정 |
|---|---|
| 초기 가중치 | Vision-only ResNet34 seed 0 planning 완료 공개 체크포인트 |
| 모델과 loss | 64,044,368 파라미터. Planning decoder와 seed 0의 semantic·depth·BEV semantic·CenterNet head 사용. Backbone 학습 활성 |
| Optimizer | 공식 fused AdamW, AMSGrad, 초기 LR 1e-5, cosine warm restarts, warm-up 비율 0 |
| Precision과 seed | BF16 mixed, seed 0, eager |
| 데이터 | Normal view, Live Label Builder. 센서 변형과 color augmentation 비활성 |
| 배치 | Single global/local 1. DDP global 3, local 1 |
| 반복 | Smoke 1 step, Tiny 32 anchor·64 step, Small 473 scene pool·64 step 한도, DDP 36 step |
| 로깅 | 프로젝트 로컬 로그, rank별 JSON, 외부 실험 로깅 비활성 |

## Single GPU와 DDP

Single-batch에서 공식 12개 활성 loss를 계산했다. 전체 loss는 0.18359, trainable gradient norm은 8.84972였고, 모든 gradient norm이 유한했다. 555개 파라미터 텐서가 실제로 변경됐다.

| 대표 파라미터 | Gradient norm | 학습 전 | AdamW 1 step 후 | 최대 절댓값 변화 |
|---|---:|---:|---:|---:|
| `backbone.image_encoder.conv1.weight` | 2.827792 | 0.260741621 | 0.260731578 | 1.00434e-5 |
| `planning_decoder.query` | 0.004409 | 0.488607794 | 0.488597721 | 1.00732e-5 |

표의 전후 값은 각 텐서에서 변화가 가장 컸던 같은 좌표를 선택했다. Tiny에서는 첫 8 step의 평균 weighted loss가 0.10515에서 마지막 8 step 평균 0.09131로 내려갔다. Small의 서로 다른 군집과 난도를 섞은 학습 배치에서는 0.11911에서 0.13597로 올라갔다. Tiny와 Small은 각각 공개 seed 0에서 시작했다. [Step별 기록에서 생성한 곡선](assets/phase4-loss.png)

![실제 Tiny·Small weighted 및 계획 loss 곡선. 진한 선은 8-step 이동평균이다.](assets/phase4-loss.png)

3-GPU Slurm 작업은 `CUDA_VISIBLE_DEVICES=0,1,2`에서 각 rank가 한 GPU를 사용했다. NCCL 통신과 `DistributedSampler`를 확인했다. 첫 step의 backbone과 planning decoder 대표 gradient는 모든 rank에서 일치했고, 업데이트 후 두 파라미터도 일치했다. Rank 0이 체크포인트를 기록하고 세 rank가 정상 종료했다. [DDP rank별 실측](phase4/results.json)

### 처리율과 병목

같은 473개 scene pool, BF16, eager, Live Label Builder, local batch 1, rank당 worker 1로 Single과 DDP를 각각 24 step 측정했다. 첫 3 step을 처리율 요약에서 제외했다. DDP 처리율은 step마다 가장 오래 걸린 rank를 기준으로 global sample 수를 나눴다. 표의 지연은 rank 0 중앙값이다. [전체 rank 계측](phase4/results.json)

| 항목 | Single | 3-GPU DDP |
|---|---:|---:|
| Global / local batch | 1 / 1 | 3 / 1 |
| Steady-state 처리율 | 6.67 samples/s | 8.61 samples/s |
| Step 중앙값 | 151.7 ms | 352.1 ms |
| DataLoader 대기 | 0.9 ms | 3.5 ms |
| Forward | 48.1 ms | 54.5 ms |
| Loss | 3.0 ms | 3.7 ms |
| Backward | 62.1 ms | 247.7 ms |
| Optimizer | 11.6 ms | 22.5 ms |
| GPU별 peak Torch allocated / reserved | 2,351 / 2,408 MiB | 각 2,334 / 2,822 MiB |
| Rank 0 peak RSS | 4,225 MiB | 4,461 MiB |
| Rank 0 CPU 사용률 | 103.6% | 97.8% |

측정 조건에서 DDP 전체 처리율은 1.29배였다. Backward 구간에는 gradient 동기화가 포함되며, 세 GPU 사이 토폴로지는 `SYS`였다. Rank 1/2의 DataLoader 대기는 17 ms 수준이었다. CPU 사용률은 fit wall-clock 대비 해당 rank와 종료한 자식 프로세스의 CPU time으로, 논리 코어 하나가 100%다. Slurm 작업 간 1초 GPU 표본의 peak는 Single 42%, DDP 각 100%였고 로딩·저장 구간과 장치상의 다른 프로세스 활동도 포함될 수 있다. 이 짧은 실행을 대규모 학습 시간이나 최적 배치의 추정치로 쓰지 않는다. [GPU 표본, rank별 시간과 메모리](phase4/results.json)

## 학습 전후 validation

Train과 Log 단위로 분리한 3개 validation 로그에서 고르게 뽑은 동일 32개 anchor에 공식 loss를 적용했다. 평가 시점에 학습용 augmentation을 끄고 같은 BF16과 같은 loss 가중치를 사용했다.

| 진단 loss 평균 | 공개 seed 0 | Small 64 step 후 |
|---|---:|---:|
| Spatial route | 0.06664 | 0.14804 |
| Temporal waypoint | 0.12575 | 0.15774 |
| Target speed | 0.28205 | 0.28424 |
| Perspective semantic | 0.02142 | 0.02261 |
| Depth | 1.27374 | 1.36738 |
| BEV semantic | 0.05807 | 0.05900 |
| CenterNet heatmap | 0.20187 | 0.23900 |
| Weighted total | 0.09328 | 0.11156 |

나머지 CenterNet 항목과 예측·GT 배열은 [실측 JSON](phase4/results.json)에 있다. 짧은 학습 뒤 validation loss가 악화됐다. 이 결과의 목적은 실제 가중치가 바뀌고 평가 경로까지 작동하는지 확인하는 데 있다.

![동일한 validation anchor에서 GT와 두 모델의 주행 계획](assets/phase4-validation.png)

## 체크포인트와 시뮬레이션 PC 전송

- 초기 `model_0030.pth` SHA-256은 `807839b53d82347da7911a94a44b7d9dd23afbbb0080ca6c04360d91713c71d3`이다. 서버로 보낸 직후 동일한 해시를 확인했다.
- Small `TFv6/phase4-local/small/model_0000.pth` SHA-256은 `1d154ba8322db64b99192c71ff3489d1bc5cfbda74aad8e5e97086578a84b582`다. 555개 학습 파라미터 텐서가 변경됐고 서버 strict reload를 통과했다.
- DDP `TFv6/phase4-local/ddp/model_0000.pth` SHA-256은 `619e39a16a4b030a73c89c2b8fa3a5477fbc6c05b0e0dbd73eb031ba9ce464a0`다. Rank 0 strict reload를 통과했다.
- PC의 `TFv6/phase4-local/checkpoint/`에 Small model, 해당 YAML, manifest, 학습 요약을 수신했다. 가중치 해시는 원본과 일치했다.

PC에서 공식 `PolicyRunner`의 strict load를 거친 뒤 Phase 2에서 이미 확보한 같은 8개 관측과 동일 입력 텐서를 사용했다. 새 모델의 최대 지점 차이는 spatial route 0.197 m, waypoint 0.494 m였다. scalar 목표 속도 최대 차이는 0.060 m/s, 목표 속도 logit 최대 성분 차이는 2.144였다. Camera semantic 및 BEV semantic argmax 최대 변경 비율은 각각 0.258%, 2.917%였다. Depth와 CenterNet의 유한 응답과 shape도 확인했다. [PC 비교 코드](../TFv6/tools/compare_phase4_checkpoint.py) · [동일 관측별 결과](phase4/results.json)

## CARLA 회귀

CARLA 0.9.16과 Epic 렌더링, TFv6 공식 컨트롤러, Numba 2스레드, Traffic Manager seed 0의 Phase 3 평가 조건을 사용했다. 실행기가 명시적인 `--checkpoint-dir`의 YAML과 단일 model 파일을 공식 평가기에 전달한다. [Phase 3 기준 주행](13_CARLA_BASELINE_VERIFICATION.md) · [평가 실행기](../CARLA/tools/run_carla_baseline.py)

| Town / 공식 Route | 완료율 및 점수, 기존 → 새 모델 | 저속 위반, 기존 → 새 모델 | 실제 이동 거리 | 최고 속도 | 새 계획 처리율 |
|---|---|---|---|---|---|
| Town04 27529 · PedestrianCrossing | 100% / 100 → 100% / 100 | 19 → 19 | 69.95 → 69.81 m | 8.01 → 8.20 m/s | 5.85 → 5.90 Hz |
| Town07 25975 · VanillaSignalizedTurnEncounterGreenLight | 100% / 100 → 100% / 100 | 19 → 19 | 52.63 → 52.87 m | 9.21 → 9.07 m/s | 6.42 → 6.55 Hz |

두 모델 모두 `Completed`였고 충돌, 신호 위반, 경로 이탈, 타임아웃이 0건이었다. GPU forward 중앙값은 Town04 20.20 → 18.80 ms, Town07 19.41 → 19.07 ms였다. 주행 중 예측 경로, waypoint와 목표 속도는 이동 프레임 예시로 JSON에 보존했다. 같은 두 경로의 호환성과 점수를 보는 단일 주행 비교다. [공식 평가와 계획 예시](phase4/results.json)

![두 공식 경로에서 기록한 Ego XY 궤적](assets/phase4-trajectory.png)

## 문제 해결과 판정

- 첫 Slurm 제출에서 스풀 디렉터리의 배치 스크립트가 상대 경로의 환경 파일을 찾지 못했다. `--chdir`로 지정된 프로젝트 루트에서 환경을 로드해 재제출했다.
- 진단 평가의 첫 시도는 비활성 radar 항목을 loss 결과에서 찾았다. 공식 `training_step`처럼 실제 반환된 활성 loss를 합산해 재실행했다.
- DDP에서 일부 gradient stride와 bucket stride 불일치 경고를 받았다. 3 rank는 학습과 체크포인트 저장을 완료했고, 동기화 검사도 통과했다. 실제 소요 시간은 해당 경고를 포함한다.
- 서버 Slurm accounting이 비활성화되어 자원 통계는 rank별 프로세스 계측과 GPU 표본에서 수집했다. 별도 사용자 작업은 종료하거나 조작하지 않았다.

| 종료 기준 | 결과 |
|---|---|
| 서버 접속·고정 환경·BF16·CUDA·py123d | PASS |
| 지정 원본 경로·공식 직접 다운로드·manifest·로그 분리 | PASS |
| 공식 Feature/Label 및 소규모 Cache·짝 view 검증 | PASS |
| Strict load·단일 배치·실제 optimizer update·Tiny 및 Small 학습 | PASS |
| 3-GPU DDP·gradient 동기화·rank별 자원 계측 | PASS |
| 새 checkpoint·strict reload·SHA-256 전송·동일 관측 비교 | PASS |
| 공식 Town04와 Town07 완료 및 이전 점수 재현 | PASS |
| 독립적인 일반화 성능 검증 | NOT TESTED |

## 재현

```bash
bash TFv6/tools/submit_phase4.sh train 1 smoke \
  --manifest TFv6/phase4-local/single-download.json --steps 1
bash TFv6/tools/submit_phase4.sh train 1 tiny \
  --manifest TFv6/phase4-local/single-download.json --steps 64 --samples 32 --epochs 2 --workers 1
bash TFv6/tools/submit_phase4.sh train 1 small \
  --manifest TFv6/phase4-local/small-download.json --steps 64 --workers 1
bash TFv6/tools/submit_phase4.sh eval 1 validation \
  --manifest TFv6/phase4-local/small-download.json --checkpoint TFv6/phase4-local/small/model_0000.pth
bash TFv6/tools/submit_phase4.sh train 3 ddp \
  --manifest TFv6/phase4-local/small-download.json --steps 36 --batch 3 --workers 1
```

각 단계의 출력을 확인한 뒤 의존 작업을 제출한다. PC에서 공식 주행은 다음 명령을 사용한다.

```bash
NUMBA_NUM_THREADS=2 TFv6/.venv/bin/python -Bu CARLA/tools/run_carla_baseline.py \
  --route 27529 --checkpoint-dir TFv6/phase4-local/checkpoint --runs-dir CARLA/runs/phase4
NUMBA_NUM_THREADS=2 TFv6/.venv/bin/python -Bu CARLA/tools/run_carla_baseline.py \
  --route 25975 --checkpoint-dir TFv6/phase4-local/checkpoint --runs-dir CARLA/runs/phase4
```
