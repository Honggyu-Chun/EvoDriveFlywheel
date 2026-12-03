# EvoDriveFlywheel

**A Failure-driven Data Flywheel for Continuous Improvement of End-to-End Autonomous Driving**

## 프로젝트 목적
Camera-only E2E 주행 모델을 CARLA에서 실행하고, 주행 실패를 분석하여 관련 데이터를 검색·선별·추가 취득하고 재학습하는 순환형 연구 플랫폼을 구축한다. 반복 실험에서 확인되는 기술적 한계와 비효율을 연구 문제로 정의하고 개선 방법론을 검증한다. 장기 목표는 실시간 경량 VLA 및 자율주행 경진대회 참가, 학술 논문화이다. 구체적인 방법론과 novelty는 아직 확정하지 않았다.

## 확정된 기술 요구사항

| 항목 | 결정 |
|---|---|
| 초기 모델 | TransFuser v6, Vision-only ResNet34 |
| LEAD 기준 소스 | `main` 계열, v1.5.1 릴리스 |
| 데이터 프레임워크 | py123d / Apache Arrow |
| 인지 입력 | Camera-only (LiDAR/Radar 미사용); Ego state 및 navigation 활용 |
| 연구 시뮬레이터 | **CARLA 0.9.16**, 공식 LEAD 평가 파이프라인 |
| 향후 배포·경진대회 | MORAI 학교 전용 버전 |
| 초기 전문가·제어기 | 공식 LEAD Expert와 Controller |
| E2E PC | CARLA 시뮬레이션, 데이터 취득·추론·평가. i7-13700, RAM 약 32GB, RTX 4080 SUPER 16GB |
| E2E 서버 | 공식 원본 관리, 전처리, Cache와 모델 학습. RTX A5000 24GB × 3, Slurm |
| 공식 데이터 저장 위치 | E2E 서버 프로젝트의 `Lead_Data/` |
| 실행 성능 목표 | CARLA 연구에서는 wall-clock 처리율과 real-time factor를 보고한다. 향후 MORAI 배포에서는 fresh planning 10 Hz 이상과 end-to-end 100 ms 이내를 검증한다. |
| 검증 | mean/p95/p99 latency, deadline miss rate, VRAM, 재학습 가능 여부 |
| 장기 모델 | Camera-only lightweight VLA; 초기 TFv6 자체는 VLA가 아님 |

CARLA에서는 모델 입력, 교사 수집, py123d 데이터 저장, 모델 학습과 평가에 공식 LEAD 파이프라인을 우선 사용한다. 개발의 초점은 주행 실패 분석과 모델·데이터 개선에 둔다. MORAI 연동은 시뮬레이터 간 일반화와 학술·경진대회 검증 단계에 배치한다. [CARLA 폴더 구조](CARLA/README.md) · [TFv6 입력·출력 계약](docs/03_MODEL_INPUT_OUTPUT.md)

## Data Flywheel

```mermaid
flowchart TD
    A[TFv6 Driving Model] --> B[CARLA Closed-loop Driving]
    B --> C[Evaluation and Logging]
    C --> D[Failure Analysis]
    D --> E[Targeted Data Retrieval and Acquisition]
    E --> F[Dataset Construction]
    F --> G[GPU Server Fine-tuning]
    G --> H[Validation and Regression Testing]
    H --> A
```

E2E PC에서 데이터 취득, CARLA 추론과 주행 평가를 진행한다. E2E 서버는 공식 데이터를 `Lead_Data/`에 보관하고 전처리, Cache, Slurm 학습을 담당한다. 학습된 체크포인트와 재현 파일을 PC로 옮길 때 가중치 SHA-256을 대조한다. 모델/데이터/평가 이력과 실험 조건을 추적한다. 학습 풀, 개선 피드백 세트, 검증 세트 및 최종 테스트 세트를 분리한다. 모델 실패 궤적을 분석하고 정답은 별도의 유효한 supervision에서 확보한다.

## 기존 `molit_e2e` 구현 참고

MORAI를 다시 연결할 때 사용할 구현 기록이다. 좌표·센서·제어 연결은 [MORAI 연동 요구사항](docs/09_MORAI_INTEGRATION_REQUIREMENTS.md)에 보존한다.

- [Expert Recovery](Expert/README.md) — GT 기반 교사 주행, MPC 복구, 단독 데이터 수집 검증
- [DAgger](DAgger/README.md) — 모델과 교사 사이의 제어권 전환, 복구 라벨, 재학습 연결
- [Scenario Randomizer](Scenario_randomizer/README.md) — `OriginalVariantFixture`와 `v0.5.0`의 배치 방식 및 실제 MORAI 수집 결과

## Baseline resources

- [LEAD paper (CVPR 2026)](https://openaccess.thecvf.com/content/CVPR2026/html/Nguyen_LEAD_Minimizing_Learner-Expert_Asymmetry_in_End-to-End_Driving_CVPR_2026_paper.html)
- [Official upstream](https://github.com/kesai-labs/lead)
- [cvpr2026 Vision-only checkpoint](https://huggingface.co/ln2697/tfv6/tree/main/visiononly_resnet34) — reported Bench2Drive DS 91.60
- [main-compatible v1.5.1 Vision-only checkpoint](https://huggingface.co/ln2697/transfuser-carla-123d/tree/main/visiononly_resnet34_v1.5.1) — reported DS 87.6 ± 1.2
- [LEAD branch analysis](LEAD_BRANCH_COMPARISON.md)
- [TFv6 개발 환경](TFv6/README.md) — 고정 LEAD 소스, 전용 Python 환경 및 시뮬레이션 PC 검증 기록

EvoDriveFlywheel의 초기 재현 기준은 LEAD `main` v1.5.1의 Vision-only ResNet34 **seed 0**, planning 후속 학습 `model_0030.pth`다. [Phase 2 기술 문서](docs/README.md) · [공식 체크포인트와 검증 재현 명령](docs/07_INFERENCE_VERIFICATION.md)

## 단계별 개발 계획

| Phase | 개발 단계 | 상태 |
|---|---|---|
| 0 | Project Definition | 완료 |
| 1 | LEAD Environment Setup | 완료 |
| 2 | TFv6 Baseline Verification | 완료 |
| 3 | CARLA Environment & Closed-loop Baseline | 완료 |
| 4 | Official Data & Training Verification | 완료 |
| 5 | Quality-controlled Expert Data Acquisition & Dataset Management | 기술 통합 검증 완료 · 연구 검수 대기 |
| 6 | Baseline Evaluation & Failure Analysis | 예정 |
| 7 | Failure-driven Data Flywheel | 예정 |
| 8 | Model & Data Research | 예정 |
| 9 | VLA Extension | 예정 |
| 10 | MORAI Deployment | 예정 |
| 11 | Real-time & Competition Validation | 예정 |

ScaleDrive, BridgeDrive, DRIFT, SimLingo는 후속 연구 참고 후보이며 도입 확정 사항이 아니다.

## 협업 및 운영 원칙

- 연구자와 ChatGPT가 연구 방향 및 설계를 논의하고 문서화한다. Codex는 승인된 설계를 조회하여 구현 및 실험을 수행한다.
- 초기 폴더 구조를 미리 확정하지 않고 필요한 파일만 점진적으로 추가한다.
- 특정 모델·시뮬레이터 의존성을 최소화하되 과도한 사전 설계를 피한다.
- 데이터/모델/실험 설정/평가 결과를 버전 관리한다. 대용량 원본 데이터 및 체크포인트는 Git 외부 저장소에 보관한다.
- 미검증 성능, 재현성, 학술적 기여를 단정하지 않는다. 대회 규정과 라이선스는 별도 검증한다.

## Research references

- [Data-Centric Evolution in Autonomous Driving](https://arxiv.org/abs/2401.12888)
- [A Survey on End-to-End Autonomous Driving Training](https://arxiv.org/abs/2610.00926)
- [SERA](https://arxiv.org/abs/2505.22067)
- [AutoScale](https://arxiv.org/abs/2605.21372)
- [RoaD](https://arxiv.org/abs/2512.01993)
- [SimLingo](https://github.com/RenzKa/simlingo)
- [DRIFT](https://arxiv.org/abs/2611.24719)
- [BridgeDrive](https://github.com/ShuLiu-ETHZ/BridgeDrive)
- [ScaleDrive](https://arxiv.org/abs/2611.02853)

## Current status

**Phase 4 완료.** 학습 서버가 공식 LEAD-123D 일부를 직접 다운로드했고, A5000 Single GPU와 3-GPU DDP에서 BF16 fine-tuning과 가중치 업데이트를 검증했다. 새 체크포인트의 SHA-256을 대조해 E2E PC로 옮긴 뒤 CARLA Town04·Town07의 공식 경로를 모두 100점으로 완주했다. 소규모 진단 validation의 weighted loss는 0.09328에서 0.11156으로 증가했다. [학습 환경과 데이터](docs/14_TRAINING_ENVIRONMENT_AND_DATASET.md) · [TFv6 학습 구조](docs/15_TFV6_TRAINING_PIPELINE.md) · [Fine-tuning과 CARLA 실측](docs/16_FINE_TUNING_BASELINE_VERIFICATION.md)

**Phase 5 품질 관리 파이프라인을 검증했다.** 실제 Expert 원본을 서버에서 검수하고 승인된 정확한 Scene·View로 TFv6를 학습한 뒤 두 공식 CARLA 회귀 경로를 100점으로 완주했다. 연구용 Dataset은 검수 중이다. [운영 방법](Data/README.md) · [실측과 미검증 항목](docs/22_PHASE5_END_TO_END_VERIFICATION.md)

**Phase 5.2 진행 중.** 8-GPU 학습 서버에서 고정 환경과 공식 데이터 기반 1·2·4·8 GPU 학습을 검증했다. 기준 서버의 실제 발행본 전송과 새 체크포인트의 CARLA 회귀는 통합 검증 항목으로 남아 있다. [다중 서버 구성](docs/24_MULTI_SERVER_ARCHITECTURE.md) · [검증 기록](docs/28_PHASE5_2_VERIFICATION.md)
