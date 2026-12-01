# Phase 6 Wave 2 SIM 기록과 증거 검증

Task `EDFW-P6-W2-SIM`. P6-SIM-002/004는 공식 평가기의 관측 경계에 후보 sidecar를 연결한다. P6-SIM-003/005/006은 제한된 증거 저장, PTS와 트리거의 CPU 구현을 제공한다. 공통 교환 형식은 `phase6/v0.1` 후보이며 실제 CARLA의 영상과 평가 데이터는 Pilot Gate에서 확인한다. [Wave 1의 경로·제어 기준](29_PHASE6_SIM_WAVE1.md)

## 실제 입력과 제어 경계

| 관측 지점 | 기록의 출처와 해석 |
| --- | --- |
| Benchmark 센서 콜백과 Agent 입력 | 원본 CARLA 콜백의 `frame`과 `timestamp`를 센서 태그로 보관하고, Agent가 소비한 프레임과 정확하게 대조한다. Pseudo-sensor 시각에는 NULL과 이유를 쓴다. 다른 프레임, 같은 입력 재사용, 시간 불일치 및 누락 상태를 구분한다. |
| CARLA world snapshot과 ScenarioRunner GameTime | `simulation_time_us`는 월드 snapshot elapsed time이고 `route_time_us`는 GameTime이다. `monotonic_time_ns`는 처리 시각이다. 시뮬레이션 시간과 호스트 처리 시간을 분리한다. |
| PolicyRunner와 TransfuserAgent | 실제 반환한 Prediction 객체에 ID를 붙인다. `compute_control`에 실제 전달된 객체와 그 호출의 조회 가능한 모달리티, 후처리 목표 속도를 생성 명령에 연결한다. 예측 경로와 미래 위치는 TFv6 ego 기준 전방 X·우측 Y와 미터 단위다. |
| CARLA Vehicle.apply_control | 실제 적용 호출이 성공한 Ego 명령을 제어 객체의 동일성으로 연결한다. 동일 값의 별도 명령도 구분한다. 초기 제동 등 별도 반환 명령은 참조가 알려지지 않은 상태로 보존한다. 성공한 API 호출의 시각과 식별자를 쓰며 물리적 반응 시작 시각은 Pilot에서 확인한다. |
| Ego pose와 지도 | CARLA world는 map X·Y·up과 미터, Ego actor는 전방·우측·위 방향이다. actor 원점·회전과 변환한 bbox 중심을 따로 기록한다. 모델의 추정 ego 기준을 실제 world pose로 대입할 수 있는 변환은 미관측으로 명시한다. CARLA Map 조회에서 발견한 road·section·lane과 junction 여부를 남긴다. |

Sensor Age는 현재 월드 시각과 각 센서의 원본 시각 차이다. Prediction Age는 적용된 제어가 실제 참조한 예측의 생성부터 계산한다. 새 예측이 같은 프레임에 존재해도 적용 명령의 참조를 대신하지 않는다. 센서 시각이 없거나 유효한 frame/time 쌍이 아니면 Sensor Age에 NULL과 이유를 쓴다.

공식 평가기, 모델과 Controller의 판정은 그대로 사용한다. 공개 런타임 옵션 `--capture-phase6`를 주었을 때만 별도 sidecar가 생긴다. 기록 쓰기·관측 오류는 sidecar 상태를 partial로 남긴다. 상위 평가기의 반환값과 예외는 그대로 전달한다. Wave 1의 공식 점수·체크포인트 파일은 전처럼 각 Attempt에 저장한다. 이전 Wave 1 고정 계획은 기록된 래퍼·probe SHA가 맞는 Wave 1 리비전에서 재개한다.

## 교환 fixture

[합성 bundle](../CARLA/tests/fixtures/p6-sim-v01/manifest.json)은 fake CARLA/LEAD 객체로 실제 observer 래퍼를 통과한 결과다. 파일 합계 22,637바이트이고 Manifest SHA-256은 `69d16396ed04017428e33bcc7a5d3d89822564444a97f453afbc29ca8f57f8dc`다. Manifest가 다섯 JSONL의 파일명·SHA-256·크기를 열거하고, 별도 `status.json`이 캡처 상태를 기록한다. `source_kind=synthetic_producer_fixture`, `data_role=evaluation_only`를 다섯 스트림의 상위 bundle에서 확인한다.

| 이름 | 연결 키와 필수 정보 |
| --- | --- |
| `observations.jsonl` | `evaluation_run_id + attempt_id + world_frame`. 관측이 있으면 `observation_id`, 센서 프레임·시각·Age, world/route 시각, 좌표 출처 |
| `predictions.jsonl` | `evaluation_run_id + attempt_id + prediction_id`. 원본 `observation_id`, 생성 시각과 plan 좌표계 |
| `controls.jsonl` | 같은 Attempt의 `control_id`와 `record_kind`. 생성·실제 적용 시각, 적용 값, 관측한 예측 참조와 모달리티, Fresh 및 Age |
| `exposures.jsonl` | 같은 Attempt의 `scenario_id`. 사전 정의, 관측한 활성, 노출·유효·결과 상태 및 관측 근거 |
| `official_events.jsonl` | 같은 Attempt의 `event_id + revision`. 공식 타입·criterion, 원본 객체 식별 키, 대상·criterion Actor, 실제 발생·최초 관측 프레임 및 확인된 시각 |

Wave 1의 Runner `run_id`는 그대로 평가 배치이고 `evaluation_batch_id`에 같은 값을 쓴다. `evaluation_run_id`는 배치와 Route로부터 얻는 별도 ID이며, 같은 Route의 재개·재평가에서도 일정하다. 물리 실행마다 `attempt_id`는 새 값이다. DATA의 예전 합성 필드 `run_id`는 Route 단위였음을 확인한 경우만 `evaluation_run_id` 별칭으로 읽고, `obs_id`는 `observation_id`, `sim_time_us`는 의미가 확인된 경우 `simulation_time_us`에 매핑한다. 같은 이름의 Wave 1 배치 ID와 혼합하지 않는다.

실제 교환 검토에서는 각 파일의 해시·크기, 배치/Route/Attempt/Frame 동일성, 참조 값의 존재와 시각 정합부터 검사한다. Wave 2 fixture는 기본 API 예제이며 DATA Import 실행과 DATA/TRAIN 도구 변경은 Manager 검토 경계다.

## 시나리오 활성과 공식 Event

Route XML에서 계획된 시나리오를 읽고 Benchmark의 실제 인스턴스·blackboard 활성과 actor 존재를 기록한다. 활성 정보와 행동에 노출됐는지, 관측의 유효성, 성공·실패·미해결·미노출을 서로 다른 값으로 둔다. 시나리오 의미별 노출 근거가 아직 적용되지 않은 라이브 훅은 관련 값을 NULL과 이유로 보존한다. 최종 시점까지 활성 자료가 연속적으로 확인된 경우에만 미노출을 확정한다. 합성 Producer는 정상 대기와 미노출을 실패로 분류하지 않고, 별도 Negative는 유효 노출 없는 성공·실패 라벨을 거절한다.

공식 criterion의 TrafficEvent 객체를 평가 tick 뒤와 종료 뒤에 읽는다. 네이티브 ID가 없는 경우 Attempt 내 criterion과 이벤트의 최초 관측 순서로 키를 유지한다. 동일 이벤트는 중복 기록하지 않으며, 내용이 변하면 같은 ID에 revision을 추가한다. 실제 발생 프레임과 관측 프레임이 다를 수 있으므로 별도로 유지하고, 소스 프레임에 대응하는 월드 시각을 확인할 수 없으면 NULL로 둔다.

고정 Route 17569의 SequentialLaneChange는 200m 이동 또는 타임아웃 중 하나로 behavior가 종료된다. 공식 노드의 종료와 차선 변화 판단에는 서로 별도의 근거가 필요하다. 관측 row는 실제 CARLA road/section/lane을 남긴다. Pilot에서 같은 도로에 있는 인접 주행 차선과 진행 방향·지속, 도로 분기와 차선 구역의 전환을 대조한 뒤 행동 판정을 검증한다.

## 제한된 영상·증거와 위험 후보

[CPU 프로토타입](../CARLA/tools/probe/phase6_evidence.py)은 이벤트 검출 시각을 기준으로 10초 pre와 5초 post의 반열린 구간을 요청한다. 약 4 Hz는 Pilot 후보이며, 샘플 구간·실제 수신 시각·실제 파일 범위를 따로 기록한다. 기본 합성 제한은 보존 payload 24 MiB RAM, payload 기록 64 MiB 디스크, ring 41프레임, queue 64개, 동시 clip 8개, 추적 후보 1,024개다. RAM은 ring과 queue 참조를 보수적으로 별도 계산하며, 실제 프로세스 사용량과 영상·메타데이터 총량은 Pilot에서 실측해 상한을 정한다. 저장·시간·queue 상한 또는 flush가 있으면 후보 ID와 누락 사유가 partial 기록에 남는다. 겹친 요청이라도 서로 다른 actor와 event ID의 증거는 독립적으로 보존한다.

CPU FFV1 합성 영상은 네 픽셀 패턴을 인코딩·디코딩해 프레임 순서를 비교했다. ffprobe의 실제 PTS 0, 250, 500, 750과 time base 1/1000을 source world frame 200, 205, 210, 215 및 원본 시뮬레이션 시각에 연결했다. 출력 수·간격과 원본 프레임 순서를 각각 검사한다. 이 매핑을 실 CARLA 영상·센서에 연결하는 작업은 Pilot에서 검증한다.

공식 충돌·이탈·진행 불가 이벤트는 Level A의 즉시 후보이며, 공식 Event ID로 중복을 막는다. Level B는 유효한 현재 거리·접근 속도와 upstream의 상호작용 적용 조건으로 TTC를 선택한다. Actor별 지속, 진입/해소 기준, 관측 공백과 종료 flush를 유지한다. 정상 정차, 적용 조건이 False인 상황, 거리 결측에 TTC를 부여하지 않는다. PET는 동일 갈등 구역에서 양측의 실제 통과 시각이 이미 관측된 뒤 산출하며 사후 분석으로만 제공한다. Level C 노출은 별도의 관측 stream에서 해석한다. 센서 노출·차선 맥락 및 기준 수치의 실제 타당성은 Pilot Gate에서 확인한다.

## 검증과 다음 Gate

프로젝트 Python에서 `CUDA_VISIBLE_DEVICES="" python -B -m unittest discover -s CARLA/tests -v`와 Ruff를 실행했다. 관측·예측·적용 제어의 ID와 생성/적용 시각, 중복 프레임·시각 오류·누락, 잘못된 좌표·미래 예측, 공식 이벤트 중복·발생/관측 분리, 정상 대기·미노출 및 예외 전달을 시험했다. 증거 범위와 두 actor의 겹친 요청, RAM/디스크·queue 상한, writer 오류, PTS 누락, TTC의 비적용 및 사후 PET를 합성 입력으로 검증했다. 실제 설치의 CARLA Python API에서 `Vehicle.apply_control` 재바인딩이 가능함을 별도 프로세스에서 확인했다.

Pilot 전에 Manager가 교환 fixture, 시각·좌표와 평가 전용 역할, 영상 및 저장·지연 예산, 실제 TTC 적용 조건과 C 노출 판정을 검토한다. 전용 CARLA에서 공식 판정과 공식 이벤트를 전수 대조하고, 실제 적용된 제어와 센서 프레임·영상 PTS 정합, 전체 참조와 증거 clip의 누락·오버헤드를 재야 한다.
