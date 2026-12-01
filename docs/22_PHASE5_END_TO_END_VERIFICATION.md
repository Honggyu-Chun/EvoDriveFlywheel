# Phase 5 통합 검증

공식 LEAD Expert의 CARLA 수집부터 원본 해시 검증, 네 가지 품질 검사, 행동 분류, 대시보드 검수, Manifest 발행, Slurm TFv6 학습과 CARLA 폐루프까지 연결했다. 학습과 브라우저 검수에 별도 검증용 버전을 사용했다. 연구용 Dataset은 실제 연구자 검수를 기다리고 있다. [단계별 요구사항 추적표](PHASE5_REQUIREMENTS.md)

## Expert와 시나리오

| 공식 데이터 경로 | 제어 조건 | 관측 및 판정 |
|---|---|---|
| Town01 `short_route`, Route 0 | Seed 0, normal | 100% 완주. 공식 저속 경고로 REVIEW |
| Town01 `short_route`, Route 0 | Seed 1, normal + perturbated | 100% 완주, Perfect. PASS |
| Town10HD `ConstructionObstacle/route_002014` | Seed 0, 2 | 둘 다 100% 완주. 실제 장애물, 경로 변경과 복귀 확인. 저속 경고로 REVIEW |
| Town04 `NonSignalizedJunctionLeftTurn/route_000931` | Seed 0 | 실제 교차로 진입·좌회전·진출을 확인하고 100% 완주. REVIEW |
| Town02 `SignalizedJunctionRightTurn/route_002652` | Seed 0, normal + perturbated | 적색신호 정차가 이어져 관리자가 시도를 종료했다. 3.44% 완주, FAIL |
| Town12 `PedestrianCrossing/3251_0` | Seed 0 | 실제 보행자와 Ego 이동선 교차, 같은 Actor에 대한 Expert 감속과 이후 진행 확인. 100% 완주, REVIEW |
| Town13 `HardBreakRoute/1645_0` | Seed 0 | 100% 완주 및 Trigger 확인. 영향받은 동일 차로 선행 차량의 실제 감속 증거 미확보 |
| Town12 `HardBreakRoute/1902_0` | Seed 1 | 같은 차로의 선행차가 약 8.02 m/s에서 정지했고 Ego 감속 및 두 차량의 재출발을 확인했다. 100% 완주, 저속 경고로 REVIEW |

서버에 9개 Collection, 1.60 GB를 검증 등록했다. 8개 공식 경로가 100% 완주했다. 카메라 Anchor 1,285개에서 1,951개 View를 기록했고, 공식 학습 샘플 검사에서 1,863개 View가 통과했다. 88개는 미래 2초 부족으로 제외했다. Episode 판정은 PASS 1개, REVIEW 6개, FAIL 1개, NOT TESTED 1개다. 공식 평가기에서 집계한 시뮬레이션 시간은 320.75초, 벽시계 시간은 1,072.59초였다.

수집 시도 중 최초 계측 구성 재실행들은 별도 PC 디렉터리에 보존한다. 정상 종료하고 원본 검증을 통과한 Collection만 서버에서 관리한다. Episode 상태의 FAIL을 포함한 View 유효성 수는 연구 승인 수와 분리해 해석한다. [실측 JSON](phase5/results.json)

## 데이터, 품질, 분류와 브라우저

실제 Normal 및 Perturbated View로 공식 학습 입력·정답을 만들었다. 검사 결과에는 실제 시간·Actor ID·경로·센서 프레임을 연결했다. 명시된 질적 조건과 관측을 대조하며, 센서 저장 종료부의 2초 미래 요건 부족은 구조적 제외로 집계했다.

Playwright와 설치된 Chrome으로 SSH 터널을 거쳐 서버 화면을 열었다. 실제 6대 RGB, 같은 Anchor의 Object GT와 TFv6 입력·정답을 확인했다. 격리된 verification 화면에서 REVIEW 근거가 비어 있는 요청을 차단하고, 근거 입력·View 제외·태그 수정·새로고침 후 지속·미리보기·11개 View의 검증 버전 발행을 확인했다. [Overview 화면](phase5/dashboard-overview.png) · [Scene Explorer 화면](phase5/dashboard-scene.png)

## Manifest와 Slurm 학습

| 작업 | 고정 검증본 | 설정 | 결과 |
|---|---|---|---|
| 3383 | `v0001` | 1 A5000, 배치 2, 2 step | 실제 배치 4개 일치, gradient norm 6.748, 가중치 갱신 및 strict reload |
| 3385 | `v0001` | 2 A5000, GPU당 배치 2, 2 step | 두 rank의 8개 View 일치, gradient norm 6.535, rank 간 가중치 일치 |
| 3386 | `v0002` | 2 A5000, GPU당 배치 2, 3 step | 실제 배치 normal 6개·perturbated 6개 일치, gradient norm 7.287, strict reload |

`v0002`에서 normal 형제를 유지하며 perturbated View 하나를 제외했다. Train 17개와 validation 63개를 별개 Collection으로 발행했다. 두 rank의 실제 배치에서 제외한 View와 validation ID가 사용되지 않았다. Validation 63개 전부에서 공식 정답 생성 preflight를 통과했다. Native GT 검사 정책 갱신 후 동일 Scene 선택을 `v0004`로 다시 발행했다. 미리보기의 승인 기록과 별개로 검증용 발행을 수행했다. 기본 본 학습 프로파일은 A5000 3장, GPU당 배치 8, rank당 worker 2다.

## 학습 전후 공식 CARLA 평가

단일 GPU 학습에서 생성한 checkpoint의 SHA-256을 양쪽 장비에서 대조하고 Phase 3–4의 공식 경로에 적용했다. 학습 전 수치는 Phase 4 당시 공식 Seed 0 실측이다. Phase 5 주행에서는 Vision-only 평가에서 LiDAR를 생략하고 틱 기록을 남겼다. [학습 전 기록](16_FINE_TUNING_BASELINE_VERIFICATION.md)

| Route | 학습 전 완주율 / Driving Score | Phase 5 완주율 / Driving Score | Phase 5 소프트 / 안전 위반 | Phase 5 fresh plan wall Hz |
|---|---:|---:|---:|---:|
| Town04 `27529` | 100% / 100 | 100% / 100 | 19 / 0 | 6.79 |
| Town07 `25975` | 100% / 100 | 100% / 100 | 19 / 0 | 7.40 |

두 경로는 폐루프 회귀 점검이다. 작은 데이터로 수행한 짧은 기술 검증 이후에도 동일 완주율을 확인했다.

## 리뷰와 남은 일

1. **요구사항 감사**에서 공식 리비전, 센서·GT, 승인 정책, 실행 증거를 추적했다. 연구용 승인, 전체 분류 실측과 추가 대시보드 기능은 별도 상태로 기록한다.
2. **통합 감사**에서 실제 Arrow, 공식 normal·perturbated Sample, 브라우저 조작, 두 rank의 실제 배치 및 체크포인트를 대조했다. 소스 검토에서 동일 경로 Split 누출, Manifest와 품질 보고서 만료, 현재 버전 동시 갱신 문제를 확인하고 수정했다.
3. **회귀 검증**에서 정상 원본, 정상·보정 View 쌍, 통제된 IPC 변경, 상위 제외, 누락 미래, Manifest 해시, UI 승인과 폐루프를 점검했다. 실제 보행자 판정은 높은 지도에서 절대 고도 대신 같은 시각의 Ego 대비 고도를 쓰고 두 실제 궤적의 교차를 검사하도록 보완했다.

연구용 버전 발행에는 연구자의 경고·장면 검수가 필요하다. Phase 6에서는 확정 데이터 버전 및 평가 기준을 연결할 수 있다. [요구사항 추적표](PHASE5_REQUIREMENTS.md)

## Phase 5.1 후속 확인

기존 실측을 보존하고 기존 9개 주행을 새 정책으로 재검사했다. 한국어 브라우저, 재생 및 검수 대상 일치, 보정 화면 제외와 3 GPU 분산 학습을 확인했다. [전후 판정, 최신 화면과 연구자 사용법](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)
