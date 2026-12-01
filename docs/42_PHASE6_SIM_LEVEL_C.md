# Phase 6 Level C 노출 근거

EDFW-P6-W3-SIM-LEVEL-C-EXPOSURE · P6-SIM-004/007. 고정 LEAD `3764f79698922896638638df8062f2e064034610`의 Bench2Drive Leaderboard와 ScenarioRunner를 대조했다. 검토 도구는 승인 봉인과 Run에 고정된 Route XML을 읽고 평가 전용 파생 JSON을 출력한다.

## 고정 시나리오와 관측 지점

아래 행은 LEAD의 `3rd_party/leaderboard/bench2drive/` 기준이다. 공식 런처는 `--bench2drive`로 이 경로를 사용한다.

| 단계 | 3255 · Town13 · ParkingCrossingPedestrian_1 | 26405 · Town15 · StaticCutIn_1 |
| --- | --- | --- |
| XML 계획 | `3255.xml:67–71`의 distance 41 m, right, angle 0°. Runtime 충돌 waypoint는 XML trigger point에서 별도로 구성된다. | `26405.xml:75–78`의 distance 45 m, right. Runtime 충돌 waypoint와 진입 Actor는 도로 waypoint로 구성된다. |
| Spawn과 Actor 역할 | `object_crash_vehicle.py:487–527,595–621`. 주차 blocker는 `other_actors[0]`, 교체된 walker는 `other_actors[1]`이다. 이전 walker는 파기된다. 대기 중 `MovePedestrianWithEgo`의 지하 재배치를 구별한다. | `cut_in_with_static_vehicle.py:89–208`. 차량 5대가 주변 주차 Actor이며 `_adversary_actor`가 진입 차량이다. 초기 차량은 지하에 놓이고 physics가 꺼진다. |
| 실제 행동 시작 | `object_crash_vehicle.py:536–569`. walker를 복원하고 Ego에 대한 `TriggerAdversaryStart`의 도달 시간 < 2.15 s 또는 거리 < 6 m가 성공하면 `KeepVelocity:AdversaryCrossing`이 실행된다. | `cut_in_with_static_vehicle.py:218–265`. `BatchActorTransformSetter` 뒤 Ego 도달 시간 < 2.7 s 또는 거리 < 15 m가 성립한다. Route 환경 조정 후 `CutIn`이 지정 Actor와 Ego를 사용한다. |
| 실제 움직임과 Ego 관련성 | `atomic_behaviors.py:1455–1505`의 `KeepVelocity`는 walker 속도 명령을 적용한다. 실제 이동은 같은 Actor의 복원 이후 WorldSnapshot에서 확인해야 한다. Ego 기준 inner trigger는 행동 시작의 맥락을 제공한다. | `atomic_behaviors.py:1848–1871`의 `CutIn`은 Ego 속도로 계획 초기값을 잡고 Actor를 제어한다. 계획 생성, 실제 차로 진입, Ego의 동시간대 관련 경로는 각각 실제 증거가 필요하다. |
| 종료 | `object_crash_vehicle.py:560–585`. walker 제어는 거리 > 8 m 또는 GameTime > 4 s에서 끝날 수 있다. Actor들을 제거하고 Ego `DriveDistance:EndCondition` 40 m를 검사한다. 시간 종료나 Actor 제거만으로 충돌 지점 통과를 확인할 수 없다. | `cut_in_with_static_vehicle.py:250–288`. `CutIn → BasicAgentBehavior` 경로와 병렬 `Idle(30)`이 분기한다. 30초 fallback도 정리 동작을 진행시킬 수 있다. 완료 분기와 Ego의 실제 conflict 통과를 각각 확인한다. |
| 공식 실패 | 두 시나리오 모두 Route 모드에서 자체 criterion 목록이 비어 있다. Route의 Ego `CollisionTest`와 공식 checkpoint를 대조하며 walker ID는 `COLLISION_PEDESTRIAN`에 연결한다. | 동일 Route criterion에서 지정 진입 Actor ID와 `COLLISION_VEHICLE`을 대조한다. 다른 주차·배경 Actor의 충돌과 통과 전 Route 실패의 원본은 Route 범위에서 보존한다. |

- `leaderboard/leaderboard/scenarios/route_scenario.py:126–142,306–369,389–454`에서 시나리오를 Run 경로에 필터링하고 `ScenarioRouteNumber{0-based XML index}`를 부여한다. 초기화 500 m 조건에서 객체를 생성하고 실제 registration은 `list_scenarios`와 triggerer 등록에서 확인한다. `ScenarioTriggerer`는 경로에서 Ego 위치에 가장 가까운 후보 waypoint를 선택하고 시나리오 trigger와의 거리가 고정 2 m 미만인 첫 유효 시점에 blackboard를 True로 설정한다. `atomic_behaviors.py:3964–4007`, `leaderboard/leaderboard/utils/route_parser.py:18`.
- `scenario_runner/srunner/scenarios/basic_scenario.py:78–93,182–215`에서 Route blackboard의 True를 기다리고 행동이 끝난 뒤 False로 리셋한다. Route는 subscenario의 `behavior_tree`를 붙인다. 현재 probe가 샘플하는 subscenario `scenario_tree.status`로 내부 행동 노드나 종료 분기를 입증할 수 없다.
- `leaderboard/leaderboard/scenarios/scenario_manager.py:163–203`은 World tick과 GameTime 갱신 뒤 Ego 명령을 적용하고 tree를 tick한다. [기존 SIM hook](../CARLA/tools/probe/phase6_hooks.py)은 post-tick에서 그 World Frame, simulator elapsed µs, GameTime µs와 별도 monotonic ns를 남긴다. Exposure row에는 XML 순번의 `scenario_id`, blackboard 활성, 살아 있는 Actor 목록이 있다. 상태가 달라질 때 쓰는 journal이므로 비어 있는 틱에 Actor 상태를 임의로 보간할 수 없다.
- `atomic_criteria.py:369–426`의 Ego CollisionTest는 CARLA 상대 Actor와 `GameTime.get_frame()`을 이벤트에 남긴다. 기존 hook은 해당 occurrence clock과 first-seen clock을 분리한다. `statistics_manager.py:382–426`의 `route_timeout`은 timeout node에서 직접 추가될 수 있다. 명시 Event 시각이나 Actor가 없는 공식 결과는 공식 Route 수준의 원본·집계·결측으로 유지한다. Route 완료 상태와 Scenario 노출 성패는 별도다.

## 읽기 전용 계약

| 필드 | 현재 봉인으로 확인할 수 있는 범위 |
| --- | --- |
| `planned` | 봉인된 `run.json`의 SHA와 일치하는 공식 단일 XML의 계획이다. XML index, 이름, family, trigger, 매개변수와 예상 route_var를 포함한다. |
| `spawned` | 해당 scenario row에서 한 번 이상 살아 있는 것으로 보고된 Actor와 처음 본 원본 위치다. 역할이나 실제 spawn tick은 확정하지 않는다. |
| `activated` | 정확한 source의 blackboard True를 관측한 첫 시점을 남긴다. 이후 처음 False를 관측한 시점은 별도다. 정상 종료한 Producer가 최종 미노출을 명시한 경우에만 미활성·미노출 False를 채운다. |
| `behavior_started`, `actor_moved`, `interaction_relevant` | 현재 Native provenance가 부족하므로 null이다. CPU에는 고정 inner trigger와 행동 노드, 정확한 Actor 역할, 연속 World Frame의 비텔레포트 World XY 이동을 명시한 기술 검증 입력이 있다. |
| `ego_exposed`, `valid` | 현재 Native에서 긍정 판정은 null이다. CPU는 같은 World clock·Ego/Actor의 실제 conflict를 외부 관측이 입증한다고 가정한 기술 검증 입력으로 참·무효를 시험한다. |
| `resolved`, `failed`, `outcome` | Native 성패 근거가 없으면 null과 `unconfirmed`를 남긴다. CPU 성공은 명시적 행동 완료와 Ego conflict 통과를 요구한다. CPU 실패는 유효 노출 이후 같은 Ego·Actor의 원본 CollisionTest와 공식 checkpoint가 일치할 때만 연결한다. |
| `official_route` | 공식 상태·원본 SHA, 대응 Event ID/Actor/시계, 원본과 대응하지 못한 그룹을 보존한다. 확인된 활성 또는 노출 이전에 발생한 공식 사건도 Route 범위에서 보존한다. |

Set A 27529·25975의 기존 인프라 오류는 `observation_state=not_observed`, `level_c_denominator=null`이다. Native Pilot의 분모와 성공률은 필요한 증거가 확보될 때까지 산출 보류한다. CPU 보조 사실은 `cpu_contract_fixture`의 검증된 Run·Attempt·Seal에서만 사용할 수 있다. CLI는 봉인과 XML만 읽어 현재 Native 입력으로 확인할 수 있는 범위를 출력한다.

```bash
python -B CARLA/tools/phase6_level_c.py \
  --project "$project" --bundle "$sealed_attempt" --manifest-sha256 "$seal" \
  --route-xml "$pinned_route_xml"
```

## §35·§79·§80·§127 집계 기준

Manager의 원문 발췌 3,199 B를 SHA-256 `4c1c065f3eea7ee1f1a9ed6a6ff9ac139b1ce3c14478c62579bce016e648b872`로 확인했다. Context별 실패율의 분자는 실패한 유효 Encounter 수이며 분모는 평가 가능한 전체 Encounter 수다. 분모를 확보하지 못했거나 평가 가능한 Encounter가 0개이면 실패율을 `NA`로 표시한다. Set A의 미관측 Attempt와 CPU의 합성 성공·실패는 실제 실패율 집계에 들어가지 않는다.

집계 단위는 동일 상황의 실제 Encounter다. 같은 Encounter의 연속 Frame, 여러 카메라와 View는 한 번으로 집계한다. Route/Episode/Run은 공식 Route 결과와 독립성 관리에 쓰며 같은 Route의 여러 Seed는 서로 다른 Route와 구분한다. 집계에는 Planned Encounter, Observed Exposure, Successful/Failed/Unresolved/Invalid Exposure, Evidence 부족, Route 실패로 미도달한 Scenario 및 제외·미확인 수를 표시한다. 미해결 사례가 평가 가능한 조건과 판단 근거는 결과를 집계하기 전에 정한다.

시나리오에 도달하기 전에 Route가 충돌로 끝난 경우 공식 Route 실패로 보존하고 해당 Scenario의 유효 Encounter 집계에서 제외한다. Route가 계속돼 이후 같은 Scenario의 실제 노출을 확인할 수 있으면 그 Encounter를 별도로 평가한다. 미도달 여부를 입증할 시계·경로 진행·종료 근거가 없으면 `unconfirmed`로 남긴다.

## 시나리오별 성공 판정의 연구자 결정

| 시나리오 | 고정 소스에서 확인되는 종료 | 연구자 확인이 필요한 판정 |
| --- | --- | --- |
| 3255 ParkingCrossingPedestrian | `KeepVelocity`는 이동 거리 > 8 m 또는 GameTime > 4 s이면 종료할 수 있다. 이후 walker와 blocker를 제거하고 Ego의 누적 이동 > 40 m를 확인한다. `DriveDistance`는 위치 간 이동량을 누적한다. `atomic_trigger_conditions.py:1164–1181`. | 같은 walker가 제거 전에 Ego 경로의 갈등 구역을 실제로 비우고 Ego가 이후 그 구역을 통과한 것을 성공 근거로 삼는 안을 검토한다. 시간 분기로 끝나도 이 증거가 충분한 경우를 성공으로 인정할지 정한다. |
| 26405 StaticCutIn | `CutIn`의 `BasicAgent.done()` 이후 `BasicAgentBehavior`가 이어진다. 이 순차 분기와 `Idle(30)` 중 먼저 끝난 분기가 정리를 시작할 수 있다. `atomic_behaviors.py:2047–2056,2242–2251`. | 지정 차량이 Ego의 실제 차로로 진입한 뒤 같은 갈등 구간에서 Ego가 합류를 안전하게 수용했다는 근거를 정한다. 실제 차로·상대 위치·통과를 기록하고, Ego가 멈췄다면 주행 재개도 확인한다. 순차 분기 완료를 필수로 할지, 30초 분기에서도 합류·안전 통과를 독립적으로 확인하면 성공으로 인정할지 정한다. |

두 시나리오에 공통으로 필요한 결정은 갈등 구역의 원본 좌표와 진입·종료 조건, 성공에 필요한 양보·통과의 증거, 공식 CollisionTest 외 Scenario 실패를 인정할 조건이다. 충돌 없음과 Route 완주만으로는 성공을 확인할 수 없다. 기존 CPU 판정은 행동 완료와 Ego 통과를 모두 입력으로 제공하는 기술 검증이며 Pilot 정책 합의와 실제 측정은 별도다.

## Pilot의 추가 증거와 확인 항목

1. 읽기 전용 계측으로 scenario class와 실제 route_var, 인스턴스 identity, 생성·교체·복원·정리, walker 또는 `_adversary_actor`의 원본 ID와 Ego ID를 연결한다. activation과 `TriggerAdversaryStart`의 성공 child/동일 tick의 native conflict waypoint, 행동 시작/종료 child 및 StaticCutIn의 30초 fallback을 분리한다.
2. 같은 WorldSnapshot의 Ego/Actor 변환·bounding box와 실제 도로/차선, 겹치는 갈등 구역 또는 진입 차로를 함께 남긴다. Walker 지하 재배치나 차량 복원 직후 좌표 점프를 물리 이동과 구별한다. Actor가 실제로 횡단하거나 진입한 위치·시간과 그때의 Ego 경로 및 통과 증거가 필요하다. 센서 가시성은 별도로 확인한다.
3. 노출 전과 유효 노출 중 공식 사건을 해당 World Frame과 원문 checkpoint에 대조한다. Route timeout이나 Actor가 없는 기록은 확인 가능한 수준까지만 연결한다. 노출 유효성, 정상 통과·양보 성공의 정의, 미해결과 결측의 분모 처리는 실측 증거와 함께 검토한다.
