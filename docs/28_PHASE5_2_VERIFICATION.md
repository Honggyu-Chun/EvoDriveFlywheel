# 28 · Phase 5.2 검증 기록

**상태는 진행 중이다.** 8-GPU 서버에서 공식 데이터 학습을 실측했다. 기준 서버 발행본의 교차 장비 배포와 후속 CARLA 회귀를 완료해야 한다.

| 단계 | 상태 | 확인 범위 |
|---|---|---|
| A · 서버 및 프로젝트 | 학습 서버 확인, 원격 상태 일부 보류 | 공식 `main`이 Phase 5.1 기준 `976e4dea753a204961b6a0d87fb6733c7ca5883e`와 일치. 별도 작업 브랜치 사용. Slurm·GPU·cgroup 실측 |
| B · 공식 환경 | 통과 | 고정 패키지 284개, LEAD/py123d 리비전 검사, Seed 0 및 Config SHA-256, 공식 소규모 데이터. Slurm 3547로 CPU strict load와 9개 로그의 대표 샘플 Feature·Label 생성 |
| C · 프로필 | 학습 서버 통과, 3-GPU 서버 실측 보류 | 신규 Slurm의 파티션·GRES와 rank별 장치 접근 확인. 기존 프로필 계약은 단위·명령 검사 |
| D · 배포 | 로컬 계약 통과, 실제 기준 서버 발행본 보류 | 임시 저장소에서 발행과 Export/Import. 사용 목적 분리, Raw 및 발행 해시, 기존 원본 재사용, 불완전·오래된 증거 차단. 대표 Arrow 기능 검증은 실제 발행본 필요 |
| E · 분산 학습 | 공식 데이터 1·2·4·8장 통과 | CUDA BF16, rank 배치, NCCL AllReduce, 실제 Gradient·Parameter Update, strict reload 및 배치 게이트 |
| F · 처리량 | 하단 실측 참조 | 동일 NUMA 4장 및 전체 8장, P2P 전송 방식, Local Batch·worker 비교. Scene/View Cache 읽기 비활성 |
| G · 본 학습 | 하단 실측 참조 | 공식 데이터 Production, Validation, 전체 Lightning Checkpoint. 승인 수집 데이터와의 실험은 기준 서버 발행본 필요 |
| H · 장비 통합 | 차단 | 기준 서버 SSH 인증 거절. E2E PC의 기존 Codex 프로젝트 경로는 확인했지만 이 서버에서 직접 접속할 주소는 확인되지 않음. Windows 결과 확인 보류 |
| I · 감사 | 로컬 감사 완료, 통합 감사 보류 | 기능·데이터 계약·회귀 검토. 실제 다중 장비 및 3-GPU 서버 회귀는 접근 복구 후 실행 |

## 공식 체크포인트와 학습

공식 Seed 0 체크포인트와 모델 Config의 검증 해시는 [환경 문서](25_8GPU_TRAINING_ENVIRONMENT.md)에 있다. 실제 학습에 사용한 공식 목록 SHA-256은 `b524f762184041d181d18c4b1fc4ae3f1725bf5c12b946534984876598398b4a`다. 공식 Expert 데이터 Config SHA-256은 `d8bc4ae9300821c6ffd3019741af587e62bc2e9c4d7e0bad4a58c6259838f224`다.

| GPU | Slurm Job | Global Batch | Optimizer Step | 최대 rank 0 VRAM | Fit samples/s | 검증 total |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 3550 | 2 | 2 | 3,300 MiB | 0.36 | 0.093816 |
| 2 | 3551 | 4 | 2 | 3,287 MiB | 0.65 | 0.094075 |
| 4 | 3552 | 8 | 2 | 3,287 MiB | 1.34 | 0.094254 |
| 8 | 3553 | 16 | 2 | 3,287 MiB | 2.64 | 0.094416 |

Fit 처리량은 초기화, 실험용 Validation 두 Batch 및 전체 상태 저장을 포함한다. 연구 성능 및 장시간 학습 처리율은 별도로 평가해야 한다. 모든 Job에서 Backbone과 Planning Decoder의 실제 갱신과 strict reload를 확인했다. DDP에서는 첫 Step의 Gradient와 업데이트된 가중치가 rank 간 일치했다. 4장 Job은 동일 NUMA의 물리 GPU 0–3, 8장 Job은 두 NUMA 그룹을 모두 사용했다. Job 3549의 첫 시도에서 이미 초기화된 Lightning strategy를 재사용할 때 accelerator 중복 오류가 발생했다. Strategy를 독립 생성한 뒤 3550부터 통과했다.

[Phase 5.1 회귀 결과](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)의 Town04 `27529`는 공식 Seed 0 완주율 100%, Phase 5.1 학습본 28.67%였다. Phase 5.2 체크포인트의 폐루프 평가는 보류 상태다. 평가 시 27529와 25975에서 Route Completion, Driving Score, 충돌·위반, Seed, 설정 및 체크포인트 SHA-256을 기록한다. [배포·평가 명령](27_MAIN_TRAINING_AND_SCALING.md)
