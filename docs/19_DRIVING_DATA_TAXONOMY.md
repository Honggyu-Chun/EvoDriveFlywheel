# 주행 데이터 분류

`Data/taxonomy.py`는 Scenario, lateral/longitudinal motion, 환경, 상호작용을 같은 Anchor 시각에 연결한다. `Data/policy.json`에 분류 버전과 시간 창, 정지 속도, 회전 변화량을 저장한다.

- Scenario는 XML 선언과 관측한 이벤트를 저장한다. Static Obstacle Interaction은 Expert의 경로 변경과 기록된 장애물 ID를 근거로 남긴다.
- Lateral maneuver는 Ego XY, 주행 방향, 차선·도로·교차로 정보로 구한다. 일정 주행 거리와 교차로 내 유의한 방향 변화가 회전의 근거다. 차선 변경에는 같은 도로의 인접 차로, 차로 폭에 비례하는 횡이동, 일정 지속시간을 요구한다. 판단이 애매한 Anchor에는 `Unknown / Ambiguous`를 사용한다.
- Longitudinal maneuver는 실제 속도 변화와 정지 상태를 쓴다. 제동과 스로틀 명령은 별도 필드로 제공한다. 중심 차분을 사용하는 가속도와 Jerk, 횡가속도는 샘플 주기 50ms를 기준으로 계산한다.
- 현재 Anchor 주변 행동, 미래 2초 실제 궤적, Expert가 선택한 정답 경로를 구분해 보여준다. 궤적은 Ego 기준 전방·우측 좌표와 미터 단위를 사용한다. 미래 데이터는 검수와 오프라인 분류에 사용한다.
- Headway와 TTC는 같은 차로의 관련 선행 차량에서 측정 가능한 경우에 한해 계산한다. TTC는 양의 접근 속도가 필요한 상수 속도 근사다. 측정할 수 없는 값은 결측으로 집계한다.

실제 수집에서 확인한 행동과 아직 표본이 부족한 행동은 [실측 요약](22_PHASE5_END_TO_END_VERIFICATION.md)에 기록했다. 대표 분류를 Scene Explorer의 실제 영상과 대조할 수 있다.

## Phase 5.1 재분류

차선 변경은 Arrow 지도에 같은 방향 인접 차선이 있고 도착 차선이 유지됐을 때 부여한다. 실제 상호작용과 해결이 모두 관측되면 장애물 회피, 보행자 양보, 선행차 급감속 대응 및 교차로 회전 구간을 부여한다. 측정 근거와 화면 집계 단위는 [Phase 5.1 가이드](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)에 있다.
