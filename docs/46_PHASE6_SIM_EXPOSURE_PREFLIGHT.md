# Phase 6 실제 Exposure 계측 사전검증

EDFW-P6-W6-SIM-EXPOSURE-OBSERVABILITY-PREFLIGHT. 기준 SIM `5c72468408489fc0cb88def90509091a1db195b8`, 고정 LEAD `3764f79698922896638638df8062f2e064034610`. §35의 유효 Encounter 정의와 평가 가능한 분모는 연구자 검토 사항이다.

## 읽는 원본

| Route | 현장에서 추가로 기록하는 값 | 결측과 해석 범위 |
| --- | --- | --- |
| 25378 | 같은 시나리오의 `YieldToEmergencyVehicleTest.actor`와 `_ev`, native `update`·`terminate` 및 행동 트리 `ActorDestroy.update`의 진입 순서, 진입 직전 같은 Snapshot의 두 Actor pose·차로, 반환·종료·새 native event | 정리 이후에는 이전 native ID와 raw `test_status`만 남을 수 있다. 이전 유효 상태의 시점을 종료 Frame에서 추정하지 않는다. DataProvider가 Criterion에 넘긴 값의 내부 캐시 갱신 여부와 실제 갈등 증거는 미확인이다. 공식 이벤트의 상대 `actor_id=null`을 유지한다. |
| 17569 | v0.1 공식 `CollisionTest`의 발생 시계 3종·원본 행 SHA와 정확히 일치하는 보존 Snapshot에서 Ego와 공식 상대 Actor의 pose·차로. 별도 연속 관측에서 Ego의 road/section/lane ID 변경 앞뒤 Frame과 위치, native 거리·타임아웃 상태 | native 시나리오에 목표 차선 순서와 상대 Actor roster가 없다. 공식 이벤트의 source occurrence Frame을 사용하며 센서 callback 자체의 Frame은 미확인이다. ActorSnapshot의 pose·차로에서 차체 겹침, 변경 완료 또는 시나리오 충돌을 판정하지 않는다. |
| 2091 | Scenario가 구성한 `ActorFlow`의 source/sink·실제 방향·native junction ID, 각 `update`·`terminate`의 pre/post roster, pre Snapshot에서 확인된 Actor pose 및 연속 Frame의 junction 지도 경계. Ego 경계와 `WaitEndIntersection`·`DriveDistance`·`ScenarioTimeout` 원본 상태 | 신규 Actor는 해당 호출 후 roster에만 나타날 수 있다. 같은 핸들과 연속 Frame의 정확한 waypoint일 때만 경계를 기록한다. 차체 외곽의 갈등구역 점유, 정차 원인과 안전 통과 가능성은 미확인이다. Route `TickRuntime`의 기존 원본 판정을 사용한다. |

고정 소스에서 Manager는 물리 Tick과 GameTime·DataProvider 갱신 후 행동 트리를 진행한다. Snapshot의 물리 시계와 native 호출의 진입·반환 순서를 각각 기록한다. 시계 불일치, Actor 교체, occurrence 보존 범위 밖, 정리 이후 및 미포착 위치는 null 또는 사유로 남긴다. 관측 hook은 원래 메서드를 한 번 호출하고 반환·예외를 그대로 전달한다. 기존 공식 이벤트 기록은 보조 출력에 앞서 실행된다.

## 실행 선택과 파일

`--exposure-preflight`는 동결 Dev10 Route 25378·2091·17569의 기술용 light 계획에서만 켜진다. 기존 Level C·영상 선택과 함께 쓰지 않는다. Run 계획에 스키마, 용도, LEAD 리비전 및 코드 SHA를 고정한다. 관측기는 새 `<Run>/exposure-observations/<Route>/<Attempt>/`의 `level-c-observations.jsonl`과 `status.json`에 기록한다. 스키마는 `phase6-level-c-exposure/candidate-v1`이다. v0.1 Producer, 기존 Level C 형식 및 기존 봉인의 분석 입력은 각각 원래 경로를 사용한다.

상한은 Attempt당 32 MiB·8,192행, 발생 Frame 보존 16개, 대기 이벤트 64건, native flow Actor 8대다. 상한 또는 관측 오류는 `partial`과 사유를 남긴다. 두 출력 모두 평가 전용이고 통계 적격은 false다. CPU 산출물은 `cpu_contract_fixture` 출처를 사용한다.

## CPU 재현

```bash
set -euo pipefail
root="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
work="$root/CARLA/runs/phase6-w1/worktree"
out="$work/CARLA/runs/phase6-w6-exposure-preflight"
test "$(realpath -m "$out")" = "$out"
install -d -m 700 "$out/tmp" "$out/cache"
export TMPDIR="$out/tmp" XDG_CACHE_HOME="$out/cache"
cd "$work"
py="$root/TFv6/.venv/bin/python"
"$py" -B -m unittest discover -s CARLA/tests -v
"$py" -B CARLA/tools/phase6_eval.py --runtime-root "$root" \
  --official-xml "$root/CARLA/runs/phase6-w1/source/dev10-0.0.4.xml" \
  plan --set dev10 --route 25378 --route 2091 --route 17569 \
  --evidence-mode light --exposure-preflight
```

CPU는 고정 LEAD 본문에서 읽은 Criterion `update`·`terminate`, `ActorDestroy.update`, `ActorFlow.update`를 가짜 Actor·Clock·World에 연결한다. 기존 공식 최초와 기술 봉인에서 읽은 두 Route 네 사건은 원래 Actor·시계·행 해시를 유지하고 누락된 native 증거를 채우지 않는지 확인한다. 기본·계측 모드 비교는 CPU에서 실제 적용 명령과 v0.1 다섯 스트림의 값으로 검증한다.

## 실제 재검증 게이트

별도 실행 승인 이후 단일 기존 CARLA 슬롯과 협업 잠금, pinned 입력, 여유 CPU/RAM/VRAM/디스크를 확인한다. 기술용 새 Run/Attempt를 쓰고 기존 Batch와 분리한다. 처음 확보한 25378의 Criterion 대상과 정리 순서, 17569의 같은 Snapshot 상대 위치와 lane 전후 시계, 2091의 native flow·Ego 지도 경계를 원래 공식 출력과 대조한다. 실제 입력에서 native 관측 가용성, World Frame 누락, sidecar 바이트·SHA, Tick 비용과 상한을 확인한다. 공식 결과, 적용 Control 및 Producer 양식의 회귀를 기록한다. 실제 양성이 발생하지 않으면 해당 증거 상태를 미확인으로 남긴다.
