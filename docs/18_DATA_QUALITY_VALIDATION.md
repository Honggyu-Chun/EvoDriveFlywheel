# 자동 데이터 품질 검수

`Data/quality.py`는 서버 원본의 SHA-256을 대조한 후 각 검사 규칙과 근거를 JSON으로 저장한다. Episode의 주행 상태는 개별 View에서 TFv6 샘플을 만들 수 있는지와 별도로 판정한다.

| 검사 | 근거 | 승인에 미치는 영향 |
|---|---|---|
| Scenario | XML, 월드 지도·날씨·프레임, Actor snapshot, ScenarioRunner blackboard, Expert Driving Meta | 주요 상황의 발생·해결을 확인할 수 없으면 승인을 차단 |
| Expert | 공식 route 결과, 안전 위반, 실제 주행 속도·가속도 | 충돌, 적색신호·정지 위반, 주행 이탈·타임아웃과 완주 실패는 FAIL. 저속 경고만 남으면 REVIEW |
| Integrity | IPC 읽기, 필수 스트림, sync 참조, 20Hz 시간 연속성, 카메라 6대의 원본 4Hz Anchor와 센서 Frame, 자세·이미지 검사 | GT 계약 실패는 Episode 차단. View의 개별 영상 결함은 해당 Anchor·View 차단 |
| Training sample | 공식 SceneLoader와 TransfuserDataset, 공식 two-hot 속도 변환 | TFv6 텐서 계약이나 필수 정답 문제가 있으면 Scene/View 차단 |

카메라의 비저장 tick은 공식 `sync.arrow`에 null로 남는다. RGB·Depth·Semantic·Instance는 실제 모든 저장 프레임을 디코딩한다. 카메라 Anchor와 CARLA 원본 센서 Frame을 대조한다. RGB 입력은 3×384×2304, 공간 경로는 10×2, Temporal Waypoint는 8×2, BEV target은 320×384다. 마지막 2초의 저장 Anchor 중 미래 tick 40개가 없는 항목은 구조적 제외로 집계한다.

보행자는 지상 Actor 궤적, Ego 경로와의 교차, 실제 Expert 반응을 함께 확인한다. 선행 차량 감속은 ScenarioRunner가 정지시킨 차량과 Ego가 같은 차로를 주행하는지 확인하고 같은 Actor의 속도 변화를 추적한다. 객체 3D GT의 ID·자세·치수·LiDAR 가시성 값과 신호 GT의 지도 Lane ID를 대조했다. 같은 높이의 근거리 객체와 공식 Ego 차체 footprint 사이의 2D 최소 간격을 계산한다. Instance ID와 Actor Metadata 전수 대조는 요구사항 추적표에 남겼다. [정책 및 추적표](PHASE5_REQUIREMENTS.md)

## Phase 5.1 강화 검사

공식 위반 판정과 0.5초 창의 연구자 검토용 물리량 판정을 유지한다. 주행 품질에서 경고의 시각과 객체에 연결된 영상을 연다. 카메라 캘리브레이션, 추적 객체의 기본 화면 픽셀 수, CenterNet 유효 셀과 CARLA 원본에서 독립 재구성한 미래 위치를 추가로 대조한다. [9건 재검수와 급감속 분석](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)
