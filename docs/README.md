# TFv6 · 모델과 CARLA 기술 문서

Phase 2의 기준은 LEAD `main` v1.5.1, Vision-only ResNet34 seed 0이다. 독자는 앞에서부터 모델의 목적과 구조를 익히고, 공식 CARLA 로그의 실제 한 관측을 따라 입력에서 계획 결과와 지도 학습 정답까지 확인할 수 있다.

| 순서 | 문서 | 확인할 내용 |
|---:|---|---|
| 1 | [TFv6 개요](01_TFV6_OVERVIEW.md) | LEAD와 TFv6의 관계, 체크포인트 출처 |
| 2 | [모델 아키텍처](02_MODEL_ARCHITECTURE.md) | ResNet34, latent BEV, attention, 계획·인지 head |
| 3 | [입력·출력 계약](03_MODEL_INPUT_OUTPUT.md) | 카메라 보정, 좌표계, Navigation, Route·Waypoint·Speed |
| 4 | [데이터 흐름](04_DATA_FLOW.md) | 추론·학습 실행 경로, shape와 device, GT 분리 |
| 5 | [학습 데이터와 정답](05_TRAINING_DATA_AND_LABELS.md) | Arrow 스키마, 속도·궤적·인지 정답, 수집 요구사항 |
| 6 | [학습과 Loss](06_TRAINING_AND_LOSS.md) | 사전·후속 학습, loss 수식과 ablation 한계 |
| 7 | [독립 추론 검증](07_INFERENCE_VERIFICATION.md) | 엄격 로딩, 공개 데이터, 재현 명령, 시각화 |
| 8 | [RTX 4080 SUPER 벤치마크](08_INFERENCE_BENCHMARK.md) | 정밀도, 지연·VRAM, 수치 차이와 100 ms 예산 |
| 9 | [MORAI 연동 요구사항](09_MORAI_INTEGRATION_REQUIREMENTS.md) | 향후 MORAI 배포에서 사용하는 Expert·MPC·DAgger 설계 참고 |
| 10 | [공식 관측 Walkthrough](10_END_TO_END_WALKTHROUGH.md) | 실제 RGB, 입력 Tensor, 계획, 정답과 loss를 한 번에 추적 |

처음 읽을 때는 **개요 → 아키텍처 → 입출력 → Walkthrough** 순서가 좋다. 수집·학습 설계에는 04–06과 09, 실행 재현에는 07–08을 참고한다.

| 문서에서 사용하는 근거 | 의미 |
|---|---|
| Source Verified | 고정 LEAD 또는 py123d 소스에서 동작 확인 |
| Config Verified | 공개된 seed 0 YAML과 해석된 설정에서 확인 |
| Runtime Verified | 시뮬레이션 PC에서 실제 실행 결과 확인 |
| Official Report | 공개 논문·릴리스·모델/데이터 카드에 보고 |
| Interpretation | 코드나 실측값을 해설한 내용 |
| Proposal | 향후 MORAI에서 시험할 요구사항·가설 |
| Unverified | 이 단계에서 실측하지 못한 항목 |

공식 가중치 771개 key의 strict load와 연속 세 프레임의 독립 추론을 통과했다. RTX 4080 SUPER의 공식 BF16 설정에서 모델 단독 p99 14.36 ms, 20개 관측 offline p99 23.31 ms를 기록했다. 벤치마크와 시각화의 범위는 한 개의 공식 normal-view CARLA 로그다. Phase 3 CARLA 폐루프 결과는 아래에 있다. MORAI 센서 경로·10 Hz 폐루프 및 A5000 학습은 별도 검증이 필요하다. 실행 환경은 [Phase 1 기록](../TFv6/README.md)에서 확인할 수 있다.

| 완료 기준 | 판정 |
|---|---|
| 공식 모델 리비전·해시, 구조·입출력·파라미터, 공개 샘플 strict load와 forward | PASS |
| 공식 Arrow 및 GT label, loss와 학습 코드 분석, Expert/DAgger 계약 대조 | PASS |
| RTX 4080 SUPER의 FP32·FP16·BF16·공식 설정, 수치 비교 및 100 ms 예산 | PASS |
| 11개 기술 문서와 다이어그램, 실제 관측 수치·그림, 두 README 및 재현 도구 | PASS |
| `torch.compile` 선택 검사, Bench2Drive 재실행, A5000 학습 및 MORAI 폐루프 | NOT TESTED |

## Phase 3 · CARLA 폐루프

| 순서 | 문서 | 확인할 내용 |
|---:|---|---|
| 11 | [CARLA 환경 구축](11_CARLA_ENVIRONMENT_SETUP.md) | 설치, 추가 지도, 환경변수와 서버 연결 |
| 12 | [CARLA 폐루프 구조](12_CARLA_CLOSED_LOOP_PIPELINE.md) | 센서부터 TFv6, 공식 Controller와 평가기까지 |
| 13 | [공식 베이스라인 실측](13_CARLA_BASELINE_VERIFICATION.md) | 공식 단일 경로, 결과, 자원 사용량과 재현 절차 |

연구 환경과 실험을 이해하려면 **11 환경 → 12 폐루프 → 13 실측**을 읽고, 학습 단계에서는 04–06과 10을 참조한다. 09는 Phase 2 당시 MORAI 연동 설계이며 새 로드맵의 Phase 10에서 참고한다.

**Phase 3 검증 PASS.** CARLA 0.9.16·추가 지도·카메라를 확인했고, 공식 seed 0으로 Town04와 Town07의 공식 단일 경로를 완주했다. Town07 실측은 6.42 fresh plans/s, GPU forward p99 21.03 ms, RTF 0.319×였다. [결과와 공식 영상](13_CARLA_BASELINE_VERIFICATION.md)

## Phase 4 · 공식 데이터와 fine-tuning

| 순서 | 문서 | 확인할 내용 |
|---:|---|---|
| 14 | [학습 서버 환경과 공식 LEAD 데이터](14_TRAINING_ENVIRONMENT_AND_DATASET.md) | 서버 환경, 원본 경로와 고정 리비전, split, Label, Cache |
| 15 | [TFv6 실제 학습 파이프라인](15_TFV6_TRAINING_PIPELINE.md) | 초기 가중치, SceneLoader, AdamW, BF16, DDP, 체크포인트 저장 |
| 16 | [Fine-tuning과 CARLA 회귀 실측](16_FINE_TUNING_BASELINE_VERIFICATION.md) | Single·DDP, 파라미터 변화, validation, 전송 해시, 폐루프 |

**Phase 4 파이프라인 검증 PASS.** 공개 로그에서 공식 정답을 생성하고 실제 학습과 strict reload를 검증했다. 새 체크포인트는 Phase 3과 같은 두 CARLA 경로에서 100점을 기록했다. [데이터 manifest](phase4/dataset_manifest.json) · [실측 요약](phase4/results.json)

## Phase 5 · 품질 관리 기반 Expert 데이터

| 순서 | 문서 | 확인할 내용 |
|---:|---|---|
| 17 | [공식 LEAD Expert 데이터 취득](17_LEAD_EXPERT_AND_DATA_ACQUISITION.md) | 센서·GT·공식 Arrow와 CARLA 이벤트 |
| 18 | [자동 품질 검수](18_DATA_QUALITY_VALIDATION.md) | Scenario·Expert·Integrity·TFv6 Sample 규칙 |
| 19 | [주행 데이터 분류](19_DRIVING_DATA_TAXONOMY.md) | 실제 Ego 행동, 환경, 상호작용, 물리량 |
| 20 | [데이터셋 관리와 대시보드](20_DATASET_MANAGEMENT_AND_DASHBOARD.md) | 사람의 검수, 제외, 감사 기록 및 불변 Manifest |
| 21 | [Manifest-aware TFv6 학습](21_MANIFEST_AWARE_TRAINING.md) | 정확한 Scene·View 게이트, Slurm 및 Seed 0 |
| 22 | [전체 검증과 실측](22_PHASE5_END_TO_END_VERIFICATION.md) | CARLA 수집·브라우저 검수·실제 학습·회귀 결과 |

[요구사항 추적표](PHASE5_REQUIREMENTS.md) · [서버 운영 방법](../Data/README.md)

## Phase 5.2 · 다중 서버와 본 학습

| 순서 | 문서 | 확인할 내용 |
|---:|---|---|
| 24 | [다중 서버 연구 운영](24_MULTI_SERVER_ARCHITECTURE.md) | 장비별 운영 권한, 데이터와 체크포인트 흐름 |
| 25 | [8-GPU 환경](25_8GPU_TRAINING_ENVIRONMENT.md) | 고정 환경, Slurm, GPU·CPU·메모리 격리 |
| 26 | [승인 데이터셋 배포](26_DATASET_DEPLOYMENT.md) | 발행 증거, Export·Import, 최신 승인 |
| 27 | [본 학습과 확장 검증](27_MAIN_TRAINING_AND_SCALING.md) | 프로필, DDP, Validation, Resume, 측정 |
| 28 | [Phase 5.2 검증 기록](28_PHASE5_2_VERIFICATION.md) | Job, 체크포인트, 감사 결과, 통합 검증 제한 |
