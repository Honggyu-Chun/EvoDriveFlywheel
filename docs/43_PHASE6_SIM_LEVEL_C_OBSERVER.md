# Phase 6 Level C Pilot 관측 후보

EDFW-P6-W3-SIM-LEVEL-C-PILOT-OBSERVABILITY · P6-SIM-004/007. [Level C 원본 대조와 집계 계약](42_PHASE6_SIM_LEVEL_C.md)의 파생 검토 `74891ebc151c7963d28f08dee82e636aa408e4ea`를 기준으로 했다. §35·79·80·127 발췌의 SHA-256은 `4c1c065f3eea7ee1f1a9ed6a6ff9ac139b1ce3c14478c62579bce016e648b872`다. 후보는 평가 전용이며 Encounter 성패나 통계 적격을 판정하지 않는다.

## 관측 지점

고정 LEAD는 `3764f79698922896638638df8062f2e064034610`, 로컬 py-trees는 0.8.3이다. Bench2Drive `scenario_manager.py:163–203`에서 World tick과 GameTime 갱신 후 Ego 명령을 적용하고 기존 Behavior Tree를 실행한다. [후보 모듈](../CARLA/tools/probe/phase6_level_c_observer.py)은 기존 `Observers.after_tick`이 이미 읽은 `WorldSnapshot`과 `Clock`, 같은 `GameTime.get_frame()`, blackboard와 native manager를 인자로 받는다. 적용 지점은 기존 `sample_events`·`sample_exposure` 이후다. 마지막 공식 이벤트를 받은 뒤 `finish`로 남은 이벤트를 기록한다.

`--evidence-mode light --level-c-observer`를 명시한 3255·26405 기술 Run에서만 후보를 연결한다. 기존 공식 Event emitter가 v0.1 row를 기록한 뒤 같은 원문을 후보에 전달한다. 기존 WorldSnapshot을 재사용하며 read-only map 조회를 한다. Behavior Tree나 Actor의 `tick`, `initialise`, `update`, 생성·제어·삭제 함수를 호출하지 않는다. 후보 오류는 후보 journal에 기록하며 기존 Event와 주행 상태 처리를 계속한다.

| 원본 | 후보 기록 |
| --- | --- |
| Route 계획과 실제 Instance | `evaluation_batch_id`·`evaluation_run_id`·`attempt_id`·`route_id`를 모든 row에 유지한다. XML의 시나리오 이름·순번, 고정 class, 실제 `ScenarioRouteNumberN`, manager Ego ID, 해당 Instance의 Ego ID와 원본 Actor 역할을 확인한다. 실제 Python instance 또는 primary Actor가 바뀌면 다른 `instance_id`를 발급한다. |
| 외부 활성과 내부 Trigger | 실제 blackboard 값과 첫 True 표본을 저장한다. 별도로 `TriggerAdversaryStart`와 두 Ego trigger child의 원본 클래스·이름·상태 및 최초 RUNNING/SUCCESS/FAILURE 관측 시각을 저장한다. |
| 3255 ParkingCrossingPedestrian | `other_actors[1]`의 교체된 walker를 primary로 확인한다. `MovePedestrianWithEgo`, `ActorTransformSetter`, `KeepVelocity:AdversaryCrossing`, 기존 cleanup, Ego `DriveDistance:EndCondition`과 route reset을 구분한다. 지하 이동과 복원은 원본 World 좌표에 남고, 앞선 틱의 내부 Trigger 성공과 행동 RUNNING이 확인된 연속 스냅샷은 다른 관측 구간으로 표시한다. |
| 26405 StaticCutIn | `_adversary_actor`와 동일 Actor의 `CutIn`·`BasicAgentBehavior`, `Idle(30)`, 상위 Parallel 상태를 구분한다. 한 분기에서만 성공 상태가 보이면 해당 분기를 표시한다. 두 분기가 성공했거나 상태가 소실됐으면 어느 분기가 종료를 결정했는지 미확인으로 남긴다. |
| WorldSnapshot | World Frame·simulation µs·GameTime µs·monotonic ns를 보존한다. snapshot frame·elapsed와 `GameTime.get_frame()`이 모두 맞을 때 같은 WorldSnapshot의 Ego/primary Actor World XYZ m, 속도 m/s, 상대 XYZ와 정확한 위치 기반 Road/Section/Lane을 남긴다. 연속 Frame에서 같은 Instance·Actor 좌표의 차이를 기록한다. 실제 동작의 원인이나 갈등 구역 통과는 이 기록만으로 확정하지 않는다. |
| 이벤트 | 원본 `phase6/official_events.jsonl`의 Event ID, original key, revision, type, criterion, Actor와 criterion subject를 보존한다. 발생·최초 관측·emit Frame/시계를 분리한다. 정확한 발생 시계와 같은 Ego/primary Actor 조합이 단일 Instance로 확인될 때 해당 Incident의 Instance를 연결한다. 배경 Actor, 시간 결측, 모호한 중복과 늦게 온 Event는 Route 범위에 보존한다. |

WorldSnapshot은 현재 Behavior Tree의 제어가 반영되기 전 물리 시점이고, 노드 및 alive 상태는 기존 틱이 끝난 뒤 읽는다. post-tick 상태가 같은 World Frame의 물리 변화를 일으켰다고 해석하지 않는다. `KeepVelocity`와 `Idle`에서 확인 가능한 native 시작 GameTime을 보존하되 이에 상응하는 발생 World Frame은 null이다. 후행 관측은 constructor 안에서 지나간 원래 walker ID·spawn tick·교체 호출, 틱 안에서 덮인 노드 전이, 미관측 종료 원인 또는 실제 Conflict 진입·이탈을 복원할 수 없다.

## DATA 계약 후보

Run 아래 `level-c-observations/<route>/<attempt>/`에 `level-c-observations.jsonl`, `status.json`, `capture-timing.json`을 기록한다. 스키마는 `phase6-level-c-observation/candidate-v1`이다. 현재 `phase6/v0.1` Producer의 5개 JSONL, 기존 봉인·공식 결과·반입 파일 목록과는 별도다. 대조 시 frozen `run.json`에서 `phase6_level_c_observer`와 소스 SHA-256을 확인한다. 후보의 Event hash는 정렬된 키·compact JSON·LF로 정규화한 v0.1 원본 row의 SHA-256이다. DATA는 기존 봉인으로 검증한 Event journal에서 같은 Run/Attempt, Event ID, revision의 row를 찾아 이 해시를 대조할 수 있다.

타이밍은 동일 snapshot을 재사용하는 post-tick 후보 호출의 wall time이다. 공식 Event 팬아웃과 종료 flush 시간은 이 수치에서 제외된다. 기존 봉인은 선택 모드를 요구하지 않으며, Wave 3 Pilot Producer의 기존 해시 조합으로 재검증한다.

후보는 journal의 32 MiB·8,192 row, 계획 8개·Instance당 Actor 8개, 연결용 최근 512 World Frame·대기 Event 64개의 상한을 둔다. 전체 출력의 상태와 보존 prefix SHA-256을 최종 `status.json`에 기록한다. cap, 정렬되지 않은 시계, write/flush 오류는 `partial`과 사유로 남으며 마지막 상태 파일을 쓰지 못하면 `incomplete`가 남는다. 정상 상태는 관측 과정의 완료를 가리킨다. 노드·Actor·차로 등의 개별 결측은 해당 row에 사유를 유지한다.

CPU에서 단일 시나리오 4,000틱을 기록했을 때 3255는 21,378,941 B, 26405는 22,393,186 B였고 누락은 0건이었다. 실제 Pilot에서도 최대 row 크기·저장량과 추가 지연을 기록한다.

## 실제 Pilot에서 확인할 항목

- 3255에서 native walker 교체 뒤 역할 바인딩이 맞는지, 지하 재배치·복원과 실제 횡단 사이의 좌표·속도·노드 순서를 확인한다. 26405에서는 실제 합류 Actor가 정확히 연결되고 `Idle(30)`과 정상 이동 종료가 각각 확인되는지 검사한다.
- WorldSnapshot과 GameTime이 일치하는 비율, 내·외부 Trigger/행동·정리 표본의 실제 누락, Event 발생·최초 관측·원본 해시 대조, 지도 조회와 추가 시각 및 저장량을 측정한다. CPU fixture의 처리 시간은 CARLA 오버헤드를 나타내지 않는다.
- 두 시나리오의 갈등 구역과 유효 노출·안전한 통과, timeout 분기에서 성공을 인정할 조건, 충돌 외 실패 및 미해결 분모 적격은 연구자 합의가 필요하다. 후보에는 새 거리·시간 임계값이나 성공 판정을 도입하지 않았다.
