# 24 · 다중 서버 연구 운영

| 장비 | 담당 작업 |
|---|---|
| Windows 연구실 PC | Codex 원격 제어, 대시보드 검수, Dataset Version 승인, 실험 결과 확인 |
| E2E PC | Ubuntu 20.04.6, RTX 4080 SUPER 16 GB, CARLA 0.9.16. 공식 Expert로 Arrow와 시나리오 이벤트 수집, 체크포인트 추론과 폐루프 평가 |
| 3-GPU 검증 서버 | Ubuntu 20.04.6, Threadripper PRO 3955WX, RAM 251 GiB, RTX A5000 3장, Slurm 19.05.5. 원본 및 연구 승인 기준, 품질·분류, 대시보드, 불변 발행 및 소규모 학습 |
| 8-GPU 학습 서버 | Ubuntu 20.04.6, EPYC 9354 2개, RAM 377 GiB, RTX A5000 8장, Slurm 25.05.9. 확정 발행본 복제, 공식 데이터와 대규모 단일 노드 학습 |

E2E PC에서 수집한 원본은 기준 서버의 기존 intake 경로를 통과한다. 기준 서버에서 품질 보고서, 분류, 연구자 승인·제외, 발행본을 관리한다. 학습 서버로 발행본과 필요한 원본을 보내고 양쪽 SHA-256을 대조한다. 학습 체크포인트와 평가 설정은 E2E PC로 보내며, CARLA 회귀 결과를 Windows에서 확인한다.

배포는 데이터 Version, Manifest SHA-256, Bundle SHA-256 및 발행 목적을 함께 요구한다. 연구용 신규 학습은 기준 서버의 최신 승인을 확인한다. 실행 중인 Job은 선택한 Scene/View 목록에 고정된다. 기술 검증 발행본은 별도 경로에 등록한다. [배포 절차](26_DATASET_DEPLOYMENT.md)

두 학습 서버는 같은 Git 코드 및 고정 LEAD·py123d 계약을 사용한다. Phase 5.2 변경을 별도 브랜치에서 검증한 후 장비별 작업 트리 상태와 기존 변경을 확인하고 같은 Git 커밋을 적용한다. 실험은 `validation-3gpu` 또는 `main-8gpu` 프로필을 명시한다. 접속 정보는 각 장비의 기존 개인 설정에서 관리한다.

- [수집 및 등록](17_LEAD_EXPERT_AND_DATA_ACQUISITION.md)
- [8-GPU 환경](25_8GPU_TRAINING_ENVIRONMENT.md)
- [학습, 체크포인트 및 CARLA 회귀](27_MAIN_TRAINING_AND_SCALING.md)
