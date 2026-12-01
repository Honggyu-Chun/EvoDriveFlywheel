# LEAD Expert와 CARLA 데이터 취득

Phase 5는 CARLA 0.9.16에서 고정 LEAD의 PDM-Lite Expert를 실행한다. CLI는 `python -m lead --expert`를 사용한다. Expert는 지도와 객체 상태로 원본 경로를 보정하고, 목표 속도와 조향·제동을 계산한다. 공식 기록기는 센서·GT를 py123d Arrow 파일에 저장한다. [공식 수집 인터페이스](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/docs/data_generation.md) · [공식 Expert](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/expert/expert_agent.py)

`Data/collect.py`는 공식 리비전에 들어 있는 XML과 현재 XML의 바이트를 대조한다. 실행마다 새 Collection ID와 Episode ID를 만들고, 별도 데이터 루트에서 공식 Launcher와 Evaluator를 실행한다. `Data/probe`는 실제 Expert용 `ScenarioManager`에서 CARLA tick, sensor frame ID, 관측 날씨, Ego 상태, ScenarioRunner blackboard 및 Actor 상태를 기록한다. Expert 제어와 공식 Writer는 기존 코드를 사용한다. `Data/finalize.py`는 Writer 종료와 공식 평가 결과, Arrow 지도, sync, 공식 SceneLoader의 6개 RGB 읽기를 확인한 뒤 파일 해시 목록을 만든다.

| 저장 주기 | 공식 센서·정답 |
|---|---|
| 20 Hz | Ego GT, Driving Meta, 객체·신호 GT, 병합 LiDAR, 병합 Radar |
| 4 Hz | 384×384 RGB·Depth·Semantic·Instance 6방향 |

LiDAR 2대와 Radar 4대를 유지했다. 첫 실행은 normal view와 XML 날씨로 수행했고, normal·perturbated view는 이후 공식 동일 Anchor 보정 쌍으로 수집했다. 로컬 평가기의 설정으로 Traffic Manager, 데이터 공급자, NumPy, Python, Torch에 같은 seed를 전달한다. Town12·Town13 XML의 인식되지 않는 날씨 태그도 사양에 남겼다. 해당 XML은 인식된 단일 날씨를 쓰며 실제 월드에서 적용값을 확인했다. [공식 저장 계약](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/docs/data_access.md)

실측에서 정적 장애물은 ScenarioRunner Actor ID와 Expert 회피 ID가 일치했고 실제 경로 복귀를 확인했다. Town12 보행자와 Town13 선행차 감속은 Trigger를 관측했다. 필요한 상호작용 증거의 상태는 검수 문서와 실측 표에 남겼다. [검수 기준](18_DATA_QUALITY_VALIDATION.md) · [대표 수집 실측](22_PHASE5_END_TO_END_VERIFICATION.md)

## Phase 5.1 강수 조건

공식 Town01 XML의 체크섬을 확인한 뒤 `Data/collect.py --rain 65`로 실행용 파생 XML을 만들었다. 원본 XML과 실행 XML을 별도로 봉인하고 CARLA 98틱에서 강수량 65를 확인했다. 실측과 대표 검수 시각은 [Phase 5.1 가이드](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)에 있다.
