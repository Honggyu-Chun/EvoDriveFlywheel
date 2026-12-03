# 25 · RTX A5000 8장 학습 환경

## 서버와 Slurm 실측

2026-12-01, 한국 시간 기준 조사다.

| 항목 | 확인값 |
|---|---|
| 운영체제 | Ubuntu 20.04.6 LTS, Linux 5.15.0-139-generic |
| CPU·메모리 | AMD EPYC 9354 2개, 64코어·128스레드, RAM 377 GiB, swap 2 GiB |
| NUMA | 0번 CPU 0–31·64–95, 1번 CPU 32–63·96–127 |
| GPU | RTX A5000 8장, 드라이버 535.261.03, `nvidia-smi` CUDA 표시 12.2 |
| ECC | 물리 GPU 2 활성, 23,028 MiB. 나머지 24,564 MiB |
| GPU 연결 | 동일 NUMA GPU 0–3와 4–7 각각 `NODE`, 그룹 간 `SYS`. NVLink 표시 없음. P2P 읽기·쓰기 전 조합 `OK` |
| Slurm | 25.05.9, `occ`, `gpu:rtx_a5000:8`, `select/cons_tres`, `CR_CPU_MEMORY` |
| cgroup | v1·v2 마운트, Slurm은 v1을 사용. CPU·RAM·swap·device 제한 활성 |
| 시작 시 가용 공간 | 프로젝트 파일시스템 154 GiB, 데이터 볼륨 108 GiB, 사용률 99%. 프로젝트 마운트에 quota 옵션 없음. 사용자 quota 수치 미확인 |

조회 당시 Job 3541이 GPU 8장, CPU 116개, RAM 344 GiB를 할당받았고 Job 3542가 의존성을 기다렸다. Slurm 회계 설정에 GPU TRES가 포함되지 않았다. GPU 할당은 Job 3541의 `JOB_GRES`, `GRES IDX:0-7` 및 노드 `GresUsed`로 확인했다.

CPU 전용 Job 3543·3544에서 CUDA 노출이 비어 있었고 8개 숫자형 NVIDIA 장치 모두 접근이 거절됐다. 요청한 512 MiB 제한은 step 및 job cgroup에서 확인했다. GPU 1장 Job 3546에서 `SLURM_STEP_GPUS=4`, `CUDA_VISIBLE_DEVICES=0`, 접근 가능한 장치 `/dev/nvidia6`를 확인했다. 해당 노드에서 Slurm GRES ID, CUDA 가시 순번 및 Linux 장치 minor가 서로 다르므로 GPU UUID와 장치 접근 결과를 함께 기록한다. `devices.list` 출력은 `a *:* rwm`이어서 접근 검사를 추가로 수행했다.

## 프로젝트 내부 설치

[기존 고정 설치 절차](../TFv6/README.md)를 적용한다. LEAD v1.5.1은 `3764f79698922896638638df8062f2e064034610`, py123d 0.7.0은 `4d20a6cfd50f7966647448084f6482c0b65effff`를 사용한다. Python 3.10.22, uv 0.13.10, PyTorch 2.8.0+cu128, TorchVision 0.23.0+cu128, Lightning 2.6.1, PyArrow 25.0.1, CARLA Python API 0.9.16을 확인했다. 설치 후 호환성 검사에서 284개 패키지가 통과했다.

[기존 TurboJPEG 설치 절차](07_INFERENCE_VERIFICATION.md#재현-명령)의 3.2.1 배포 파일을 SHA-256 검증 후 프로젝트에 풀었다. `TFv6/phase4-local/libturbojpeg.so.0`을 압축을 푼 라이브러리로 연결하면 기존 `phase4_env.sh`가 해당 런타임을 선택한다. 패키지 캐시와 가상환경, 공식 모델과 데이터, 검증 체크포인트를 위해 초기 작업 예산을 30 GiB로 잡았다. 큰 데이터셋과 별도 Cache는 다음 가용 공간 조사 이후 결정한다.

```bash
source TFv6/tools/phase4_env.sh
TFv6/.venv/bin/uv pip check --python TFv6/.venv/bin/python
TFv6/.venv/bin/python -Bu TFv6/tools/fetch_training_data.py paired \
  --manifest TFv6/phase4-local/dataset_manifest.json
TFv6/.venv/bin/python -Bu TFv6/tools/train_phase4.py dataset \
  --manifest docs/phase4/dataset_manifest.json --output TFv6/phase4-local/phase52-cpu
```

공식 Seed 0 체크포인트 SHA-256은 `807839b53d82347da7911a94a44b7d9dd23afbbb0080ca6c04360d91713c71d3`이고, 함께 받은 모델 Config SHA-256은 `2c01fa4193125200424c276a2c300b0fd9b3ee18cc09e439442ae99bd78ab1dd`다. 공식 데이터는 고정 리비전에서 받은 10개 로그, 291개 파일, 559,552,414 bytes다. 일반 View는 학습 473 Scene과 검증 369 Scene을 포함한다.

GPU 작업은 Slurm 할당 내에서 `TFv6/tools/submit_training.sh`로 실행한다. `main-8gpu`는 Slurm bin·sbin 경로를 추가하며, 요청 GPU 수와 실제 rank·CUDA 가시성·장치 접근 권한을 확인한다. [실행 옵션과 실측](27_MAIN_TRAINING_AND_SCALING.md)

14:47 KST에 마지막 검증 Job을 마친 뒤 Slurm GPU 할당은 0장이었고 가용 공간은 프로젝트 파일시스템 83 GiB, 데이터 볼륨 101 GiB였다. 작업 로그와 검증 체크포인트는 Git 제외 경로인 `TFv6/phase4-local/`에 남아 있다.
