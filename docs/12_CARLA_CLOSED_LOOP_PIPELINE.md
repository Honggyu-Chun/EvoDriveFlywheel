# 12 · CARLA와 LEAD의 폐루프 주행 구조

## 실행 경계

CARLA 서버는 Unreal Engine에서 물리·교통·센서를 실행한다. Python 평가 프로세스는 RPC로 월드를 불러오고, 고정된 지도와 경로에서 Ego와 시나리오 액터를 생성한다. LEAD 저장소 내부의 공식 `python -m lead --checkpoint <dir> --routes <xml> --bench2drive`가 `config.yaml`의 `policy.target`을 읽어 `TransfuserAgent`를 찾고, 같은 Python으로 vendored Bench2Drive evaluator와 ScenarioRunner를 실행한다. `--output-dir`을 실험마다 새로 주면 공식 launcher의 기존 결과 디렉터리 정리 동작과 충돌하지 않는다. [공식 CLI](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/__main__.py#L361-L456) · [공식 평가 문서](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/docs/eval.md)

```mermaid
flowchart LR
    R[공식 Route XML] --> E[Bench2Drive evaluator · ScenarioRunner]
    C[체크포인트 설정과 가중치] --> A[TransfuserAgent]
    E --> W[CARLA 월드와 시나리오]
    E --> A
    W -->|동기 센서| A
    A -->|VehicleControl| E
    E -->|제어 명령 반영| W
    E --> J[checkpoint_endpoint.json]
```

## Route, Ego와 센서

Route XML에는 지도 `town`, 기준 지점의 월드 XYZ, 시나리오 종류·발동 위치와 파라미터, 경로 진행에 따른 날씨가 들어 있다. ScenarioRunner의 `RouteScenario`는 기준 위치를 CARLA 도로 위 경로로 보간하고 GPS route와 world route를 만든다. evaluator가 `set_global_plan`으로 둘을 agent에 전달한 뒤 차량과 센서를 연결한다. 학습자의 navigation은 다운샘플한 GPS route를 사용한다. `BaseAgent.tick`은 GNSS·IMU 나침반·차량 속도와 이전 제어를 이용해 현재 위치를 갱신하고, `RoutePlanner.run_step`이 현재 진행에 맞춰 목표점 인덱스를 넘긴다. 현재 localize한 XY와 heading으로 이전·현재·다음 목표점을 Ego 좌표로 옮긴다. 모델은 좌회전에서 음의 Y, 우회전에서 양의 Y를 받는다. [경로 사례](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/routes/benchmark_routes/bench2drive/25975.xml) · [Ego 상태와 경로 갱신](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/common/base_agent.py#L90-L136) · [목표점 변환](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/api/abstract_driving_agent.py#L413-L486)

```mermaid
flowchart LR
    S[CARLA 카메라 프레임 · GNSS · IMU · 속도] --> T[Agent tick · 위치와 heading 갱신]
    R[GPS Route] --> N[목표점 인덱스 갱신]
    T --> N
    T --> D[SceneData]
    N --> D
    D --> F[카메라 JPEG round-trip · 스티치 · Batch]
    F --> P[PolicyRunner · CUDA BF16]
```

`AbstractDrivingAgent.sensors()`는 체크포인트가 선택한 RGB 6대와 Ego 상태용 센서를 등록한다. 영상의 기본 해상도는 카메라당 384×384다. `BaseAgent.tick`이 원시 센서를 취합하고 `AbstractDrivingAgent._cameras()`가 공식 JPEG round-trip을 적용한다. `build_scene_data`가 카메라, Ego 상태와 목표점을 묶는다. `Transfuser.build_features`와 `features_to_batch`는 Phase 2와 같은 인터페이스로 RGB `(1,3,384,2304)`, 전방 speed `(1,)`, 목표점 세 개 각각 `(1,2)`를 만든다. Offline에서는 py123d `SceneLoader`가 저장된 영상·pose·navigation을 복원했고, 폐루프에서는 바로 앞 tick의 차량 제어가 다음 관측을 바꾼다. [공식 센서와 SceneData](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/api/abstract_driving_agent.py#L255-L338) · [Phase 2 데이터 흐름](04_DATA_FLOW.md)

공식 launcher의 카메라 전용 정책과 시뮬레이터 센서 비용은 구분한다. 고정 agent는 LiDAR 2대를 생성해 sweep history를 유지하고 `build_features`가 `rasterized_lidar`를 batch에 실을 수 있다. seed 0의 `LTF=true`에서는 `TransfuserBackbone.forward`가 학습된 위치 격자 분기를 선택해 이 raster에 접근하지 않는다. Radar는 rig와 detector가 꺼져 있다. 공식 경로의 계측에는 LiDAR 센서 생성·전처리 비용이 포함된다. [센서 등록](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/api/abstract_driving_agent.py#L539-L555) · [LTF와 LiDAR 분기](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/policy/transfuser/network/transfuser_backbone.py#L215-L263)

## 모델, 제어와 tick

공식 `PolicyRunner`는 모델 디렉터리에 `model*.pth` 하나를 기대하고 `weights_only=True`, 이 릴리스의 `strict_weight_load=true`, GPU `eval()`을 사용한다. Phase 2와 같은 `torch.inference_mode()` 및 BF16 autocast에서 계획한다. 공식 seed 0의 기본 설정은 Route 추종으로 조향하고 Target Speed로 가감속한다. 속도 logits을 softmax로 바꿔 기대 속도를 쓰고 정지 bin 확률이 0.9를 넘으면 0 m/s로 설정한다. `PathSpeedTracker`는 횡 PID와 종방향 회귀 제어를 사용한다. 시간 Waypoint도 `WaypointTracker`에서 조향 및 속도 후보로 계산하며, 선택된 modality 설정이 실제 제어를 결정한다. Brake가 양수이면 throttle을 0으로 맞춘다. evaluator는 반환된 `VehicleControl`을 Ego에 적용한다. [PolicyRunner](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/evaluation/inference/policy_runner.py) · [Tracker와 제어 선택](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/evaluation/agents/transfuser/transfuser_agent.py#L49-L200)

```mermaid
flowchart TD
    P[TFv6 계획] --> R[Route 10점]
    P --> S[목표 속도 · 정지 확률]
    P --> W[시간 Waypoint 8점]
    R --> T[PathSpeedTracker]
    S --> T
    W --> Q[WaypointTracker]
    T --> C[기본 선택: Route 조향 · Target Speed 가감속]
    Q --> C
    C --> U[VehicleControl]
```

```mermaid
sequenceDiagram
    participant E as ScenarioManager
    participant C as CARLA World
    participant A as TransfuserAgent
    E->>C: world.tick() · 시뮬레이션 0.05초 진행
    C-->>E: 새 snapshot과 센서 프레임
    E->>A: 동기화된 해당 프레임과 Ego 상태
    A->>A: 전처리, GPU 추론, 제어 계산
    A-->>E: steer / throttle / brake
    E->>C: ego.apply_control()
    E->>E: 시나리오·위반·종료 조건 갱신
```

Bench2Drive의 20 Hz는 검증 타운의 **시뮬레이션 시간** 기준이다. 실제 1초에 처리한 tick과 동기된 새 6뷰에서 계산한 계획 빈도는 렌더링, 센서 전달과 제어 처리 비용 때문에 달라진다. Real-time factor는 evaluator가 기록한 `duration_game / duration_system`이다. 공식 `run_step`은 초기 센서 준비를 위해 제동을 반환하는 단계가 있고, 모든 호출이 곧 모델 계획 한 건은 아니다. GPU event의 forward 시간, CPU가 forward를 호출한 시간, agent 전체 시간, tick 사이 wall-clock 지연은 서로 다른 범위로 측정한다. [동기 설정](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/3rd_party/leaderboard/bench2drive/leaderboard/leaderboard/leaderboard_evaluator.py#L190-L225) · [월드 tick과 제어 적용](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/3rd_party/leaderboard/bench2drive/leaderboard/leaderboard/scenarios/scenario_manager.py#L163-L235)

## 평가 결과가 생성되는 위치

```mermaid
flowchart LR
    A[경로 진행과 시나리오 Criterion] --> B[충돌 · 신호 · 경로이탈 · 정지 등 이벤트]
    B --> C[공식 StatisticsManager]
    C --> D[경로 완료율 · 감점 계수 · Driving Score]
    C --> E[상태 · 위반 목록 · 시간]
    D --> F[checkpoint_endpoint.json]
    E --> F
```

`score_route`는 완료율이고 `score_penalty`는 위반에 따른 감점 계수다. `score_composed`는 둘의 곱을 0 이상으로 제한한 값이다. 공식 Bench2Drive 평가기는 충돌·신호·정지 등 이벤트 유형별 점수와 경로 차선 이탈 비율을 반영한다. `meta.duration_game`과 `meta.duration_system`의 시간은 해당 시나리오가 실행된 범위다. 공식 CLI의 프로세스 시작·지도 로딩·모델 준비·종료까지 포함한 wall-clock과 구분한다. 평가 파일의 단일 경로 `records`를 기준으로 결과를 보고한다. [공식 평가 점수 계산](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/3rd_party/leaderboard/bench2drive/leaderboard/leaderboard/utils/statistics_manager.py#L346-L431)

## 향후 데이터와 학습

공식 `--expert` 모드는 별도 CLI 경로로 privileged expert를 구동하며, 동일한 CARLA 지도 안에서 센서 보정, 동기화와 레이블을 py123d/Arrow로 기록한다. `build_cache.sh`는 정답 cache를, `pretrain.sh`와 `posttrain.sh`는 인지 및 계획 학습을 구성한다. `scripts/slurm/collect_data.py`와 `evaluate_policy.py`는 경로별 분산 실행 진입점이다. 이 파일과 명령 구성을 확인했다. Phase 4에서는 먼저 공개 공식 데이터의 작은 split, 고정 cache fingerprint, A5000의 호환 Python·CUDA·Lightning 환경을 맞추고 짧은 fine-tune과 체크포인트 재로딩을 검증한다. [공식 수집](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/docs/data_generation.md) · [공식 학습](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/docs/training.md)
