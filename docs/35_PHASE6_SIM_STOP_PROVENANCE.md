# Phase 6 같은 프레임의 정차 검토 근거

EDFW-P6-W3-SIM-STOP-PROVENANCE / P6-SIM-002·004·005·007. 기준은 §40 CPU 72개를 통과한 `008c5e093a5302644d0469c451560d3ac9ece59c`다. 정차 검토는 [§40 오프라인 판정](34_PHASE6_SIM_TRIGGER_COVERAGE.md)을 따른다.

## 확보한 근거와 결측

| 검토 항목 | 출처와 적용 조건 |
| --- | --- |
| Ego 운동 | Phase 6 관측을 선택한 실행의 기존 `WorldSnapshot`에서 `find(ego_actor_id).get_velocity()`를 읽는다. `ego_pose.snapshot_velocity`에 Ego Actor ID, World Frame, simulation/route time, CARLA world 축의 XYZ 속도(m/s)를 기록한다. 스냅샷 값 누락이나 비유한 성분은 null과 이유를 남긴다. 오프라인 조회는 벡터 크기만 추가로 계산한다. 지속 정차는 별도 규칙과 연속 관측 자료가 필요한 UNKNOWN 상태다. |
| 차로·적용 제어 | 정확한 `Map.get_waypoint(project_to_road=False)`의 Driving 차로에서 road/section/lane ID를 유지한다. 같은 Attempt의 같은 프레임에 적용이 확인된 Control ID, Prediction ID·age·Controller reference를 연결한다. 재사용된 Prediction은 원래 참조와 age를 유지한다. 현재 기록의 브레이크·목표 속도·Scenario 활성만으로는 해당 프레임의 진행 요구를 확정할 근거가 부족하다. `progress_expected`는 UNKNOWN이다. |
| 지배 신호 | CARLA 0.9.16에는 `Vehicle.get_traffic_light()`, `TrafficLight.get_stop_waypoints()`, `get_affected_lane_waypoints()`가 있다. `ActorSnapshot`에는 신호 상태 접근자가 없다. 같은 틱의 Ego 진행 경로·방향, 정지선 및 지배 신호 Actor와 실제 현시의 연결 자료가 현재 Export에 없어 `governing_signal`은 UNKNOWN이다. |
| 보행자 양보 | 상세 클립의 같은 스냅샷과 관측 ID에서 Actor ID, 모션, 좌표 및 최대 40m/24개 관측 범위를 재사용한다. `Map.get_crosswalks()`는 지도 지오메트리의 후보 원천이다. 실제 횡단 경로와 점유, 우선순위·상충이 확인되지 않아 `crossing_yield`는 UNKNOWN이다. |
| 통과 경로 | 상세 클립의 Actor 스캔·선택 한계와 잘림 상태를 남긴다. 현재 진행 경로의 유효 폭, 사각·가림, 동적 상충을 확인할 범위가 없으면 Actor가 0개여도 `path_clear`는 UNKNOWN이다. |

고정 LEAD `3764f79698922896638638df8062f2e064034610`의 Bench2Drive `RunningRedLightTest.update()`는 적색 현시에 대해 tail waypoint의 road/lane, Ego·차로 진행 방향, 정지선 교차를 모두 검사한다. LEAD Expert의 `PrivilegedRoutePlanner.compute_distances_to_traffic_lights()`는 실제 route waypoint에서 다음 신호를 찾고, `ego_agent_affected_by_red_light()`는 그 Actor ID와 현시를 사용한다. 이 Expert 경로 계획기는 TFv6 Learner 관측의 출처가 아니다. 공식 `ActorBlockedTest`의 0.1 m/s · 60초와 BlackBoard 활성 조건은 정체 위반에 대한 Criterion이다. 실제 진행 의무와 양보·통과 허용을 그 이벤트에서 추정하지 않는다. Bench2Drive의 `SpeedometerReader`는 차량 forward 축 투영값을 반환한다. 기존 저용량 로그는 이 센서의 사용 프레임과 시간 상태를 기록하므로 관측에 재사용된 샘플의 속도를 현재 ActorSnapshot 속도와 혼용할 수 없다.

## 연결과 재현

`phase6_stop_provenance.py`는 검증된 `phase6/v0.1` 봉인을 원본 SHA-256으로 확인한 후 지정한 World Frame의 `phase6-stop-provenance/v1` JSON을 표준출력으로 출력한다. identity는 평가 배치·Route 실행·물리 Attempt·Route ID와 원본 Manifest SHA-256이다. Ego·차로·상세 Actor는 Simulation / Route 두 시계와 관측 ID를 대조한다. 상세 클립이 겹칠 때 같은 원본 컨텍스트를 한 번 표시하고 충돌하면 UNKNOWN으로 남긴다. 레코드 전체가 없는 프레임의 시각과 관측 ID는 null이다.

기존 다섯 JSONL, Manifest·파일 역할 및 저장 상한을 유지한다. 속도 필드는 `ego_pose` 내 선택형 연구 근거이며, 과거 봉인의 속도 필드 부재도 유효하다. 0775 및 a669 캡처 버전은 각각 고정된 producer 해시 조합으로 식별한다. 조회 결과는 `research_only`이며 봉인 내부나 DATA 반입 파일 목록에 넣지 않는다. CPU fixture를 읽으려면 `--allow-fixture`가 필요하며 출력에도 `cpu_contract_fixture`가 유지된다. Base 평가, 정책, 공식 스코어·통계 적격 및 라이브 트리거는 기존 설정으로 동작한다.

```bash
project="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
cd "$project/CARLA/runs/phase6-w1/worktree"
proof="$PWD/CARLA/runs/phase6-stop-provenance-proof"
test "$(realpath -m "$proof/tmp")" = "$proof/tmp"
test "$(realpath -m "$proof/cache")" = "$proof/cache"
install -d -m 700 "$proof/tmp" "$proof/cache"
export TMPDIR="$proof/tmp" XDG_CACHE_HOME="$proof/cache" CUDA_VISIBLE_DEVICES="" PYTHONDONTWRITEBYTECODE=1
"$project/TFv6/.venv/bin/python" -B -m unittest discover -s CARLA/tests -p test_phase6_stop_provenance.py -v
"$project/TFv6/.venv/bin/python" -B -m unittest discover -s CARLA/tests -v
"$project/TFv6/.venv/bin/python" -B CARLA/tools/phase6_stop_provenance.py \
  --project "$project" --bundle "$sealed_bundle" --manifest-sha256 "$seal" --world-frame "$frame"
```

## 실제 Pilot에서 확인할 항목

- 실제 정차·정상 대기·재출발 구간에서 같은 프레임의 native 속도와 관측 누락을 대조한다. 적용 Control의 원래 Prediction과 age, 정확한 Driving waypoint 및 route 진행 조건의 시각을 함께 검증한다.
- 해당 경로·진행 방향에 대한 지배 신호 Actor ID, 영향 차로와 정지선, 같은 World Frame의 현시를 확인한다. 연결되지 않는 신호, 측면 신호, 현시 변경과 tick 경계에서 UNKNOWN을 확인한다.
- 지도 횡단 구역과 Ego 통과 예정 영역을 맞춘 후 보행자의 실제 점유·진출입, 우선순위, 정지선과 통과 경로의 상충 및 공간·시간 여유를 대조한다. 가림, Actor 스캔 잘림과 공백이 있는 구간은 연구자가 판단 근거를 검토한다.
- 정상 신호 대기·보행자 양보와 각각의 장시간 이상 정차를 대조한다. 공식 Blocked의 Actor·criterion 활성·발생/최초 관측 시각, 후보 타임라인, pre/post 보존 범위와 실제 기록 비용을 확인한다.
