# Phase 6 Dashboard 계획·궤적 원본 연결

EDFW-P6-W4-SIM-PLANNING-TRACE · P6-SIM-002/008 · P6-DATA-002 연계. 기준 커밋은 `794db306de906758b5cd5584f0c3e298f0f23366`이다. [관측과 적용 제어 계약](30_PHASE6_SIM_WAVE2.md), [원본 봉인 계약](32_PHASE6_SIM_LIVE_EXPORT.md), [모델 입출력 좌표](03_MODEL_INPUT_OUTPUT.md)를 재사용한다.

Manager가 채팅으로 제공한 §63·§126 발췌문을 이 계약에 반영했다. 고정 Producer 원본과 봉인 파일을 재사용한다.

## DATA 소비 계약

`phase6-planning-trace/v2`는 DATA의 Dashboard에서 원본까지 추적할 읽기 전용 파생 JSON이다. v2는 `frame-replay`에 Controller Reference를 추가한다. `--schema-version 1`로 기존 v1 JSON을 같은 바이트로 재현할 수 있다. 동일 Batch·Evaluation Run·Attempt·Route와 공급된 `input_manifest_sha256`을 검증한다. `anchor`의 World Frame, Observation ID, 시뮬레이션·경로 µs, monotonic ns는 각 스트림의 원본 값을 유지한다. 레이어 원본은 봉인 상대 파일명·SHA-256과 해당 샘플의 ID·시각을 포함한다. 파생 결과는 `evaluation_only`이며 최종 통계와 Expert 학습 데이터에 포함되지 않는다.

| View | 포함하는 범위 |
| --- | --- |
| `observation` | 선택 프레임까지의 Ego 월드 경로 포인트, 해당 프레임의 기록된 Ego pose·차로·센서 상태·주변 WorldContext 및 고정 지도 문맥. 동일 tick 이후의 계획과 제어는 이 파일에서 제외한다. |
| `frame-replay` | Observation View에 별도 `frame_replay`를 더한다. 실제 적용 Control·Controller Reference, 이 Control이 사용한 Prediction, 같은 Observation에서 새로 생성된 Prediction을 제공한다. 이 구역은 `after_observation`이다. |
| `retrospective-ego` | 선택 프레임 이후에 실제로 관측된 Ego 위치만 별도 파일로 제공한다. `retrospective_only`로 표시한다. |

`frame_replay.applied_plan`은 유일한 실제 적용 Control ID와 참조 Prediction·원래 입력 Observation을 연결한다. 한 프레임에서 적용 후보가 여럿이면 결측이다. `prediction_existed_at_observation`은 이전 Prediction의 생성 시각이 현재 관측보다 앞선 경우를 표시한다. 해당 제어가 실제 적용됐다는 정보는 적용 시점 이후에만 확인된다. `controller_use_by_output`은 실제 Controller 참조의 modality에 근거해 Spatial Route/Temporal Waypoint가 사용됐는지 표시한다. 실제 적용 Prediction과 같은 관측에서 새로 생성된 계획은 별도 레이어로 유지한다.

`frame_replay.controller_reference`의 `source`는 해당 프레임의 실제 적용 Control을 가리킨다. `value`에는 Control ID, 실제 사용 Prediction ID와 그 Prediction의 원래 입력 Observation, `channels.steer/throttle/brake`가 있다. 각 채널은 확인된 modality와 출처를 제공한다. `route`와 `waypoint`의 `geometry_pointer`는 같은 JSON 안의 적용 Prediction 원본 레이어를 참조하는 JSON Pointer다. `target_speed`는 적용 Control에 봉인된 후처리 목표 속도(m/s)다. 적용 actuator 명령 값은 `applied_plan.value.applied_command`에서 읽는다. 보고 시점은 `after_control_application`이다. 정확한 내부 PID 목표점과 같이 원본에 없는 값은 `UNAVAILABLE`과 이유를 갖는다.

## §63 레이어 매핑

| 레이어 | JSON 위치와 표시 기준 |
| --- | --- |
| 공식 글로벌 또는 Navigation Route | `at_observation.official_navigation_route`는 조밀한 실행 중 Route 원본이 확보될 때까지 결측이다. `official_route_keypoints`는 `--route-xml`로 Run에 고정한 단일 Route XML을 공급할 때 활성화한다. 시점은 `static_pre_run`이며 범례에 정적 keypoints임을 밝힌다. 권장 표시는 회색 점선이다. |
| Learner Spatial Route Prediction | `frame_replay.applied_plan.value.prediction.route_xy_m`과 `frame_replay.newly_generated_predictions.value[].route_xy_m`. 권장 표시는 주황색 실선이다. 적용/신규 생성 상태와 Prediction ID를 범례에 표시한다. |
| Learner Temporal Waypoint Prediction | 같은 두 Prediction의 `waypoints_xy_m`. 권장 표시는 보라색 점선과 Marker다. 8개가 모두 있으면 오프셋 0.25초~2초를 해당 Prediction의 입력 Observation에 붙인다. |
| Controller Reference | `frame_replay.controller_reference`. 실제 사용 조향·가속·제동 채널의 입력 modality와 출처를 표시한다. 같은 geometry를 가리키는 경우에도 Controller Reference의 범례와 On/Off 상태는 독립적으로 관리한다. |
| 실제 Ego Trajectory | `at_observation.ego_observed_track`. 선택 시점까지의 World pose 표본을 파란색 실선으로 표시한다. |
| 실제 미래 Ego Trajectory | `retrospective-ego`의 `retrospective_ego_track`. 화면에서 후향 비교 레이어로 명시적으로 선택한다. |
| Expert Reference | `at_observation.expert_reference`. 동일 관측에 결합된 독립 원본이 있을 때 활성화한다. 권장 표시는 초록색 실선이며 화면에서 Expert 역할을 명시한다. |
| GT Actor | `at_observation.nearby_world_actors`. 동일 Observation·World Frame·두 시계와 네이티브 WorldSnapshot 출처가 확인될 때 제공한다. 모델의 Actor 입력은 `at_observation.actor_model_input`으로 독립 표시한다. |
| Predicted Actor | `frame_replay.predicted_actor`. 관측 기준 시점을 입증할 Actor 예측 원본이 없으면 결측이다. |
| Road 및 Lane Boundary | `at_observation.map_lane_geometry`. 검증된 경계 원본이 있을 때 활성화한다. `map_context`와 `lane_at_observation`은 지도명·waypoint의 OpenDRIVE Road/Section/Lane 식별 정보다. |

`frame_replay.model_navigation_targets`는 같은 Observation·World Frame·생성 Prediction ID로 연결된 실제 Forward의 Previous/Current/Next f32 목표점을 제공한다. Dashboard는 위험 또는 충돌 영역의 원본 좌표와 프레임이 확인될 때 빨간색으로 강조하고, 레이어마다 색과 선 모양, 범례, On/Off를 제공한다.

소비자는 레이어와 채널 각각의 `state == "AVAILABLE"`을 확인한다. Learner 계획은 `tfv6_plan_ego`의 +X 전방, +Y 우측, 단위 m이다. 실제 Ego와 GT Actor는 `carla_world`의 map X/Y/up, 단위 m이다. 입증된 월드 변환이 없어 각 좌표계를 유지한다. 실제 World 경로는 유효 pose와 연속 World Frame 사이에서만 선을 연결한다. 현재 관측용 화면은 `observation` View를 사용한다.

## §126 DATA 연결

계획·제어 동기화와 Learner/Expert/Actual 레이어 구분은 이 JSON에 연결한다. Timeline은 원본 Simulation/Route 시계를 유지하며 목표 속도는 m/s를 함께 표시한다. 평가 결과와 Failure Queue의 원본 점수·이벤트, 실제 영상·PTS, 자동 진단은 각각 [Export 계약](32_PHASE6_SIM_LIVE_EXPORT.md), [영상 증거 계약](33_PHASE6_SIM_VIDEO_TIERS.md), [진단 계약](38_PHASE6_SIM_DIAGNOSTIC_NATIVE_INPUT.md)을 참조한다. DATA는 이 자료로 화면, 선택형 Failure Review, 기존 Expert 관리와 분리된 평가 흐름을 구성하고 실제 브라우저에서 검증한다.

## 재생과 수신 검증

```bash
python -B CARLA/tools/phase6_planning_trace.py \
  --project "$project" --bundle "$sealed_attempt" --manifest-sha256 "$seal" \
  --evaluation-run-id "$evaluation_run_id" --attempt-id "$attempt_id" \
  --world-frame "$world_frame" --observation-id "$observation_id" \
  --view frame-replay --samples 4
```

JSON은 표준출력으로 전달한다. 수신 검증은 동일 옵션에 `--verify-report "$received_json" --report-sha256 "$sha"`를 추가해 원본부터 동일한 결과를 재생하고 바이트를 비교한다. 기존 v1 수신 파일에는 `--schema-version 1`을 추가한다. CPU 자료에는 명시적인 `--allow-fixture`가 필요하다. 공식 XML 옵션을 사용한 자료는 DATA가 동일 해시의 XML을 명시해 검증한다. 잘못된 Run·Attempt·Seal·World Frame·Observation ID, 좌표 수치·축·단위·임의 월드 변환을 거부한다.

### 비대칭 CPU 대조 표본

`CARLA/tests/test_phase6_planning_trace.py`의 `asymmetric_fixture`는 기존 진단 봉인과 다른 Run·Attempt ID로 만든다. 원본은 `cpu_contract_fixture`이며 파생 자료는 평가 전용이다. Frame 102의 `ctl:4`는 Frame 101에서 생성된 `pred:3`을 50 ms 뒤에 재사용한다. Frame 102에서 새로 생성된 `pred:5`의 두 배열은 적용 계획과 값이 다르다.

| Frame 102 계획 레이어 | Spatial Route 첫 XY (m) | Temporal Waypoint 첫 XY (m) |
| --- | --- | --- |
| 적용 `pred:3` | `[1.5, -0.75]` | `[0.25, -0.125]` |
| 신규 `pred:5` | `[0.875, 1.375]` | `[0.375, 0.25]` |

테스트는 각 배열 전체를 봉인 원본과 대조한다. 좌표 순서는 +X 전방, +Y 우측이며 `world_transform`은 null이다. DATA는 이 표본의 계획을 `tfv6_plan_ego`, Ego 궤적을 `carla_world`에 각각 표시한다. 관측 시점의 궤적은 Frame 100–102, 후향 궤적은 Frame 103–105의 원본 XYZ를 담는다. Frame 102의 Ego는 `[35.75, -45.75, 3.25]` m, 첫 후향 Frame 103의 Ego는 `[36.5, -44.5, 3.25]` m다. 수신 검증은 적용 좌표에 신규 좌표를 복사한 보고서, XY 교환, 횡축 부호 반전 또는 검증되지 않은 World 변환을 거부한다.

## Pilot에서 확인할 항목

- 실제 원본 봉인의 새 Prediction 및 재사용 Prediction이 적용 명령에 정확히 연결되는지, 동일 tick의 소비 Observation과 검출 Frame이 맞는지 확인한다.
- 공식 런타임 Navigation Route, 실제 모델 기준의 World 변환, 정확한 Forward 목표점과 동일 프레임의 차로·Actor 기록 가용성을 대조한다. Expert 또는 Actor 예측 비교는 별도 원본과 정합 근거를 확인한 뒤 활성화한다.
- 실제 프레임 누락과 재사용을 표시하고, DATA에서 원본과 파생 SHA-256을 재검증한다. Set A의 기존 인프라 오류에서는 관측·적용 계획·실제 궤적이 결측이다.
