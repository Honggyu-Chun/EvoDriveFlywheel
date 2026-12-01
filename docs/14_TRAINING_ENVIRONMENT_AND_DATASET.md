# 14 · 학습 서버 환경과 공식 LEAD 데이터

E2E PC는 작업 관리, CARLA 0.9.16 시뮬레이션, 추론과 회귀 평가를 담당한다. E2E 서버는 공식 원본 데이터를 직접 받고 Arrow 로딩, 정답 생성, Cache와 GPU 학습을 처리한다. 이 프로젝트의 서버 작업 루트는 `~/chun_hg_ws/EvoDriveFlyWheel`이며 원본은 그 아래 `Lead_Data/`에 있다.

## 서버 실측과 재현 기준

| 항목 | 확인값 |
|---|---|
| OS, kernel | Ubuntu 20.04.6 LTS, 5.15.0-139-generic |
| CPU, RAM | Threadripper PRO 3955WX 16코어·32스레드, RAM 251 GiB |
| 저장 공간 | 시작 시 작업 파일시스템 가용 449 GiB |
| GPU, Driver | RTX A5000 24,564 MiB 3장, 535.230.02 |
| GPU 토폴로지 | 세 GPU 쌍 모두 `SYS`. 공식 Slurm 예제와 같은 `NCCL_P2P_DISABLE=1` 사용 |
| Slurm | 19.05.5, `gpu` 파티션, `gpu:a5000:N` 요청 |
| Python, PyTorch | Python 3.10.22, PyTorch 2.8.0+cu128 |
| 데이터와 훈련 런타임 | py123d 0.7.0, PyArrow 25.0.1, Lightning 2.6.1, NCCL 2.27.3 |
| 장비 검증 | Slurm 내 A5000 BF16 행렬 연산 성공. 3 rank NCCL과 DDP 학습으로 모든 GPU 검증 |

두 장비는 LEAD `3764f79698922896638638df8062f2e064034610`를 사용한다. py123d는 `4d20a6cfd50f7966647448084f6482c0b65effff`에 고정했다. 서버는 공식 Git 커밋을 bundle에서 체크아웃하고 [Phase 1 설치 절차와 lock](../TFv6/README.md)을 사용해 독립 가상환경에 설치했다. Python 및 284개 설치 의존성의 호환성을 확인했다. Ubuntu의 시스템 TurboJPEG는 PyTurboJPEG 2.5.0과 호환되지 않아 Phase 2와 같은 공식 libjpeg-turbo 3.2.1 라이브러리를 프로젝트 내부 경로로 로드했다. [고정 LEAD](https://github.com/kesai-labs/lead/tree/3764f79698922896638638df8062f2e064034610) · [고정 py123d](https://github.com/kesai-labs/py123d/tree/4d20a6cfd50f7966647448084f6482c0b65effff) · [TurboJPEG 설치 기록](07_INFERENCE_VERIFICATION.md#재현-명령)

공개 Arrow 학습은 py123d로 저장된 지도를 읽는다. 시스템에 CARLA Simulator 본체 없이 서버 학습을 검증했다. CARLA Python API는 기존 고정 패키지 목록에 포함된다. [공식 데이터 접근](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/docs/data_access.md)

## 공식 원본과 split

공식 LEAD-123D 리비전 `49565fcf35fd02b03c322a5ab560631b9c706a53`의 파일 목록과 byte 크기를 Hugging Face에서 조회하고, 서버가 지정된 파일만 직접 내려받았다. 기존 파일은 manifest와 대조하고 재사용한다. Hugging Face가 LFS SHA-256을 제공하는 파일은 해시도 확인한다. [데이터 리비전](https://huggingface.co/datasets/ln2697/lead-123d/tree/49565fcf35fd02b03c322a5ab560631b9c706a53) · [다운로드 코드](../TFv6/tools/fetch_training_data.py)

| 검증 단계 | 구성 | 공식 원본 용량 |
|---|---|---:|
| Single-log | Phase 2와 같은 Town01 좌회전 로그, 유효 61 scene | 24,661,710 bytes |
| Small | normal-view Train 6로그·473 scene, Validation 3로그·369 scene | 540,396,178 bytes |
| Paired | Small 원본과 Train 좌회전 로그의 대응 perturbated view | 559,552,414 bytes |

일반 주행, 신호 교차로 회전, 정적 공사 장애물, 보행자 횡단, 급정지, 차량 진입을 포함했다. 9개 독립 로그가 이번 실행 검증에 충분해 초기 1–5 GB 예산보다 작은 약 0.56 GB에서 멈췄다. Split은 로그 이름으로 고정했고, 같이 다운로드한 normal/perturbated 쌍은 둘 다 Train에 속한다. Validation은 공개 체크포인트가 이미 접했을 수 있는 데이터에서 학습 전후를 비교하는 진단용이다. [파일 및 scene manifest](phase4/dataset_manifest.json)

```text
Lead_Data/
├── config.yaml
├── logs/
│   ├── normal_view/<Scenario>/<Log>/*.arrow
│   └── perturbated_view/<Scenario>/<Log>/*.arrow
└── maps/carla/carla_town{01,03,12}.arrow
```

Normal view에는 RGB, depth, semantic, instance 각 6개와 Ego, driving meta, box, traffic light, sync를 저장했다. Vision-only 구성의 `LTF=True`와 비활성 radar에서 공식 sample part가 LiDAR·Radar를 요청하지 않아 그 스트림을 제외했다. Perturbated view는 공식 기록이 제공하는 카메라와 pose/sync를 받고, 공식 `SceneLoader`가 normal view의 객체와 driving meta를 결합한다. 대응 61 scene을 인식했고, 변형된 RGB와 일관된 shape의 계획 label 생성을 확인했다. [공식 sample part](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/policy/transfuser/dataloader/dataset.py#L188) · [공식 view 해석](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/log_reader/scene_loader.py)

## Label 및 Cache

공식 `SceneFilter`는 미래 40틱을 확보한 anchor를 선택한다. 카메라 순서는 `PCAM_L1, PCAM_L0, PCAM_F0, PCAM_R0, PCAM_R1, PCAM_B0`다. 9개 로그의 대표 샘플에서 RGB `uint8[3,384,2304]`, Ego speed와 Navigation, `[10,2]` Expert route, `[8,2]` waypoint, 8개 속도 클래스, perspective semantic/depth, BEV semantic, CenterNet 표적을 확인했다. 수치 배열은 유한했고 two-hot 합은 1이었다. [라벨 범위와 dtype 실측](phase4/results.json) · [공식 정답 생성 해설](05_TRAINING_DATA_AND_LABELS.md)

![공개 Town01 로그의 RGB, Navigation, 경로와 인지 정답](assets/phase4-official-training-sample.jpg)

학습은 공식 Live Label Builder로 실행했다. 별도 단일 로그 Cache에는 61개 anchor의 선언된 cacheable tensor를 562,747 bytes로 저장했다. fingerprint를 함께 기록했고 60개 anchor에서 Live와 Cached 배열이 일치했다. Sample 로딩 중앙값은 Live 48.9 ms, Cached 22.1 ms였다. 같은 61개 anchor를 batch 1, worker 0으로 collate한 별도 DataLoader 측정은 Live 24.2, Cached 50.6 samples/s였다. [실측과 fingerprint](phase4/results.json)

## 재현

프로젝트 루트에서 다음을 실행한다. 첫 로그 로딩을 확인한 뒤 small과 paired로 확장한다. 공식 체크포인트와 YAML을 서버에 보낼 때는 [07번의 해시](07_INFERENCE_VERIFICATION.md#검증-대상과-출처)와 대조한다.

```bash
source TFv6/tools/phase4_env.sh
python3 -Bu TFv6/tools/fetch_training_data.py single --manifest TFv6/phase4-local/single-download.json
TFv6/.venv/bin/python -Bu TFv6/tools/train_phase4.py dataset \
  --manifest TFv6/phase4-local/single-download.json --output TFv6/phase4-local/single-data
python3 -Bu TFv6/tools/fetch_training_data.py small --manifest TFv6/phase4-local/small-download.json
TFv6/.venv/bin/python -Bu TFv6/tools/train_phase4.py dataset \
  --manifest TFv6/phase4-local/small-download.json --output TFv6/phase4-local/small-data
python3 -Bu TFv6/tools/fetch_training_data.py paired --manifest TFv6/phase4-local/paired-download.json
TFv6/.venv/bin/python -Bu TFv6/tools/train_phase4.py cache \
  --manifest TFv6/phase4-local/paired-download.json --output TFv6/phase4-local/cache-check
```
