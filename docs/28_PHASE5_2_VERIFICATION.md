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

## 실질 검토와 회귀

1. **기능 감사**에서 고정 패키지·공식 데이터·프로필을 기존 실행과 대조했다. 기술 검증 발행에는 비어 있는 Validation 또는 Excluded 목록이 허용된다. 첫 테스트에서 원본 inventory의 빈 파일 금지 규칙이 발행 목록에 적용되는 문제를 고쳤다.
2. **데이터 및 DDP 감사**에서 실제 배치와 발행 계약을 대조했다. 상이한 Rank·중복 GPU·배치 부족·미승인 장면·제외 View·손상 Bundle·목록/Manifest 변조·같은 Collection ID의 다른 내용·오래된 승인·목적 혼동을 거부하는 테스트를 실행했다. 고정 Effective Batch의 2장 첫 시도 Job 3575에서 PyTorch 2.8의 DDP static graph와 gradient accumulation 조합이 첫 backward에서 오류를 냈다. Accumulation을 사용하는 경우 static graph를 해제한 뒤 Job 3576과 3577이 통과했다.
3. **수정 및 회귀 감사**에서 Phase 4 공식 CPU Label 생성과 기존 Phase 5 검증 테스트를 재실행했다. 기준 서버 원본이 필요한 기존 테스트는 접근 가능한 실제 원본을 지정한 뒤 재실행해야 한다. 3-GPU 운영 서버의 실측과 E2E CARLA 회귀는 보류 상태를 유지한다.

[추가 실측과 실행 옵션](27_MAIN_TRAINING_AND_SCALING.md)

## Production Validation과 Resume

Job 3579는 2-GPU Production에서 4 optimizer step을 진행했다. Job 3580은 3번째 step의 전체 Lightning checkpoint에서 재개했고, 양쪽 rank에서 연속 실행의 네 번째 Batch와 같은 Scene/View로 1 step을 진행했다. 두 실행 모두 공식 Validation 369 Scene을 평가했으며 `last.ckpt`와 최저 검증 손실 체크포인트를 저장했다.

| 실행 | 최종 weighted Validation | 평가용 모델 SHA-256 |
|---|---:|---|
| 연속 3579 | 0.10491634 | `774eee7d7b4043c639f82ba5688285b850af767e859edf1a8b5cb0e0c7f05ecf` |
| 재개 3580 | 0.10493401 | `fa983e00cc7ae954029de01541c87d1bdadb13dc21d4a25c6332a2805e11814d` |

Resume 입력 SHA-256은 `b84c5423af685212514eb4bc18e8b53897578ec1aa3e802338c30b552780d70a`다. CPU Job 3584의 비교에서 Tensor 771개 중 403개가 완전히 일치했고 나머지의 최대 절대 차이는 약 `1.83e-6`였다. 재개는 같은 배치 위치와 실행 상태를 복원하며 이 시험에서는 비트 단위 재현까지 달성하지 못했다. 새 출력 경로의 Best·Last 관리 이력은 해당 재개 실행에 새로 저장된다.

첫 재개 시도 Job 3555에서 Lightning이 epoch 시작 훅을 생략하면서 손실 가중치가 비어 실패했다. 이 부분을 고친 Job 3557에서는 옵티마이저 구성이 DataLoader를 너무 먼저 초기화해 첫 배치가 반복됐다. 최종 구성은 배치 예산으로 Scheduler를 구성하여 Loader 체크포인트 복원을 먼저 적용한다.

NCCL `SYS`를 적용한 실제 8-GPU Job 3581은 3 optimizer step과 strict reload를 완료했고, 전체 학습 파라미터의 SHA-256이 8개 rank 모두 같았다. 개별 모델 해시, rank별 배치 확인 및 성능의 요약은 [실측 JSON](phase52/results.json)에 있다.

## 최종 자원 및 테스트 확인

동시에 제출한 초기 4+4 시험에서 두 번째 Job 3583과 3586은 CUDA 가시성 환경변수가 채워지지 않아 시작 단계에서 차단됐다. 적용한 설정은 Slurm step의 typed GRES를 명시해 할당을 받는다. Launcher는 실제 Job cgroup과 접근 가능한 GPU 장치를 검사하고 각 CUDA UUID를 cgroup의 장치 UUID와 대조한다. 재시도한 3587과 3588은 각각 다른 GPU 4장을 받아 동시에 6 optimizer step씩 완료했다.

회귀 결과는 단위 테스트 17개 통과 및 실제 기준 원본을 요구하는 기존 테스트 8개 건너뜀이다. 새 테스트는 격리된 임시 저장소의 배포 계약을 검증하며 실제 승인된 Arrow 원본의 장비 간 왕복을 대체하지 않는다. 통합 검증을 재개하려면 3-GPU 기준 서버에서 기존에 발행한 기술 검증 Version과 Bundle을 인증된 경로로 보내고, 학습 서버에서 Import와 SHA-256 대조를 수행한다. 이후 체크포인트와 설정을 승인된 E2E PC 경로로 보내 동일 Route를 평가하고 Windows에서 결과를 확인한다. [발행본 전송](26_DATASET_DEPLOYMENT.md) · [체크포인트와 평가](27_MAIN_TRAINING_AND_SCALING.md)

최종 typed GRES 및 cgroup 변경 뒤 Job 3589에서 8개 rank의 NCCL AllReduce를 다시 확인했다. 모든 rank가 검증된 GPU UUID로 올바른 합계 36을 계산했다.
