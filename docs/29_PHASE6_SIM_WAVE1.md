# Phase 6 Wave 1 시뮬레이션 평가 준비

Wave 2의 시각·좌표·제어·이벤트 기록과 교환 fixture는 [Phase 6 Wave 2](30_PHASE6_SIM_WAVE2.md)에 있다.

Task EDFW-P6-W1-SIM. P6-SIM-001은 공식 경로와 모델 입력을 고정하고 평가 실행 기록을 검증하는 범위다. P6-SIM-002와 P6-SIM-004는 기존 계측과 공식 이벤트 소스의 코드 조사 범위다. Wave 1 파일 형식의 이름은 `phase6-sim-wave1/1`이다. 공통 교환 형식 `phase6/v0.1`은 Manager와 DATA·TRAIN Worker의 검토를 거쳐 확정한다.

## 공식 입력과 경로

- 공개 Bench2Drive `0.0.4`의 Dev10 파일은 커밋 `55831bf43c8097404157753afb21990a192c7a6d`, 34,173바이트, SHA-256 `6dc398c3835578f026d6268c9a8db4bcabf2113a2f9a141611b66fe48bc68327`이다. 고정 LEAD가 포함한 합본의 SHA-256은 `b6338407cabbe438f6671fb4473b4fed6ea9b1d3f3beddcabfccaebe6f0aa127`이다. XML 트리의 속성, 노드 순서와 텍스트를 비교해 공개 합본·LEAD 합본·LEAD 개별 경로의 10개 정의가 일치함을 확인했다. [Bench2Drive 원본](https://github.com/Thinklab-SJTU/Bench2Drive/blob/55831bf43c8097404157753afb21990a192c7a6d/leaderboard/data/drivetransformer_bench2drive_dev10.xml)
- 공식 TFv6 Vision-only ResNet34 seed 0의 모델 리비전과 두 파일의 SHA-256, CARLA 0.9.16, LEAD 및 py123d 리비전은 [Manifest](../CARLA/phase6_routes.json)에 있다. 실제 체크포인트 256,565,012바이트와 Config 28,483바이트를 대조했다. Traffic Manager seed 0은 기존 래퍼가 고정하며, 공식 Config의 BF16과 Controller를 사용한다. 개발용 평가 경로와 산출물의 역할은 `evaluation_only`로 기록한다.

| 순서 | Dev10 ID | 지도 | 공식 시나리오 |
| ---: | ---: | --- | --- |
| 1 | 3514 | Town13 | ParkingExit |
| 2 | 3255 | Town13 | ParkingCrossingPedestrian |
| 3 | 26405 | Town15 | StaticCutIn |
| 4 | 25381 | Town05 | HazardAtSideLane |
| 5 | 25378 | Town03 | YieldToEmergencyVehicle |
| 6 | 25424 | Town11 | ConstructionObstacleTwoWays |
| 7 | 2091 | Town12 | NonSignalizedJunctionLeftTurn |
| 8 | 27494 | Town04 | BlockedIntersection |
| 9 | 17569 | Town12 | SequentialLaneChange |
| 10 | 28198 | Town15 | SignalizedJunctionLeftTurnEnterFlow |

Set A는 Town04 27529 및 Town07 25975다. Dev10 목록과 분리한다. Job 3591은 Phase 5.2 기술 검증 체크포인트의 별도 기록이다.

## 실행 파일과 검증 범위

[Wave 1 Runner](../CARLA/tools/phase6_eval.py)는 `validate`에서 실제 모델·Config·XML의 해시와 설치 리비전을 확인한다. `plan`은 선택한 세트의 순서로 전부 또는 명시한 ID만 반환한다. 파일 변조, 잘못된 XML ID, 중복 및 세트 밖 경로는 거절한다.

승인 후 `run`은 지정된 Epic CARLA 프로세스 PID·월드 포트와 별도 Traffic Manager 포트를 사용해 순차 평가한다. 기준 래퍼에 고정 LEAD 경로를 연결하며 `--fast-learner`, LiDAR 생략 및 실험용 Overlay를 사용하지 않는다. 실행 전에 포트 잠금과 기존 평가기 프로세스를 확인한다. 공식 평가기·Controller와 기반 probe 코드는 그대로 호출한다. CARLA 프로세스 시작과 종료는 운영자가 맡는다.

Run UUID 아래 `run.json`에 세트, 선택 순서, 모델·Config, 프로토콜, 관리 Manifest·래퍼·probe 해시를 고정한다. 각 Attempt는 전용 디렉터리를 쓰고 완료 시 `outcome.json`에 상태, 런처 종료 코드와 공식 체크포인트의 바이트 수·해시·경로를 기록한다. `--resume RUN_ID`는 종료 점수가 확정된 경로를 건너뛰고, 중단되거나 인프라 오류가 난 경로를 새 Attempt로 재시도한다. 중단 직전에 완성된 공식 결과가 있으면 원본을 읽어 복구한다. 원본 공식 파일의 변경은 재개를 차단한다. 확정된 경로를 다시 평가할 때는 `--resume RUN_ID --reevaluate ROUTE_ID`를 명시한다.

신규 Run의 `phase6_runner`는 `schema`, `commit`, `sources` 세 필드로 구성된다. 스키마는 `phase6-evaluation-runner/v1`이다. `commit`은 실행 소스 체크아웃의 40자리 소문자 Git HEAD이고, `sources`에는 `CARLA/tools/phase6_eval.py`와 `CARLA/tools/phase6_frozen_inputs.py`의 64자리 소문자 SHA-256을 둔다. 실행 파일과 Git blob이 일치해야 기록하며, 각 자식 실행 직전에 다시 대조한다. 이 실행기의 Resume과 명시 재평가는 `run.json`의 `phase6_runner`, 내부 `.phase6-runner.json`, 현재 검증한 HEAD와 파일 해시가 모두 일치할 때 허용한다. 어느 기록이든 없으면 Attempt 생성이나 중단 복구 전에 거절한다. 이 필드 없이 생성된 기존 Run은 당시 Run 계획과 독립 실행 기록으로 특정한 정확한 보관 Runner 리비전·런타임에서 재개한다. 기존 Run의 직접 export·verify는 계속 지원하며, 해당 Run 기록에 새 필드를 소급 추가하지 않는다.

첫 평가 전에 Run 내부 `.frozen-inputs`에 가중치, Config, 선택한 XML을 한 번 복사한다. 포트 잠금과 Run 잠금 안에서 복사본을 SHA-256으로 검증하고 같은 파일시스템에서 게시한다. 디렉터리는 작업 소유자 전용 `0500`, 파일은 `0400`이다. 심볼릭 링크, 하드 링크, 추가 파일과 예상 밖 권한은 거절한다. Phase 6는 기존 래퍼·LEAD 작업 디렉터리를 유지하면서 검증 사본을 평가기와 probe에 전달한다. 고정 LEAD가 `+`를 체크포인트 경로의 구분자로 쓰므로 Run 경로에는 `+`를 쓸 수 없다.

Resume은 기존 사본을 다시 해시해 재사용한다. 출처 검증을 통과한 Run에 사본이 아직 없고 실행할 경로가 있으면 Manifest와 일치하는 원본에서 준비한다. LEAD 리비전과 tracked 상태, py123d, CARLA 버전 및 두 공식 Dev10 합본 사전검증은 Resume에서도 적용한다. 승인을 거친 공식 원본 준비나 사본 검증이 실패하면 새 Attempt를 시작할 수 없다. 자식 실행 전후의 파일·디렉터리 식별자 및 변경 시각이 다르면 공식 파일의 해시와 원문을 보존하고 인프라 오류로 분류해 후속 경로를 중단한다. 새 Attempt의 `input_snapshot`은 중단 복구 때도 사본 연속성을 대조한다. 해당 필드가 없는 이전 Attempt는 기존 복구 규칙을 따른다.

배치당 추가 저장량은 가중치 256,565,012바이트, Config 28,483바이트와 선택 XML 합계다. 신규 배치는 최초 원본 검증에 더해 복사하며 해시 한 번, 게시 사본 해시 한 번을 수행한다. Resume은 사본을 한 번 해시하며, 경로마다 추가로 하는 검사는 파일·디렉터리 메타데이터 대조다. 손상 사본이 남아 있다면 자동 교체 없이 중단한다. 이 경계는 일반 파일 교체와 변경을 다루며, 같은 UID나 관리자 권한으로 런타임·증거 전반을 조작하는 경우의 보호는 별도다.

확정 판정은 공식 체크포인트의 최종 진행 상태, eligibility, Route ID, 유효 점수와 공식 상태를 근거로 한다. 정상적인 평가에서 공식 진행 불가나 이탈을 기록하면 주행 실패로 남긴다. 시뮬레이터·Agent·센서 오류 또는 불완전한 기록은 인프라 오류나 중단으로 분류하고 원본을 별도로 보존한다. 래퍼의 종료 코드는 공식 판정과 함께 기록한다.

다음 명령은 Wave 1의 오프라인 확인을 재현한다. 먼저 `runtime`에 실제 프로젝트 루트를 정하고, `official_xml`에 SHA-256을 확인한 공식 Dev10 파일 경로를 지정한다. 별도 Phase 6 워크트리에서 실행한다.

```bash
export CUDA_VISIBLE_DEVICES=""
py="$runtime/TFv6/.venv/bin/python"
"$py" -B CARLA/tools/phase6_eval.py --runtime-root "$runtime" --official-xml "$official_xml" validate
"$py" -B CARLA/tools/phase6_eval.py --runtime-root "$runtime" --official-xml "$official_xml" plan --set dev10
"$py" -B CARLA/tools/phase6_eval.py --runtime-root "$runtime" --official-xml "$official_xml" plan --set set_a
"$py" -B -m unittest discover -s CARLA/tests -v
```

검증은 Dev10 10개와 Set A 2개, 3514 단일 선택, Dev10에 27529를 넣는 거절 및 CPU 테스트 11개를 포함한다. Fixture는 완료·주행 실패·인프라 오류, 중단 전후 복구, 재개 범위와 중복 방지, 별도 Attempt, 원본 해시 검사와 포트 잠금을 다룬다. 기준 래퍼의 도움말을 실제 프로젝트 Python으로 열어 호출 경로를 확인했다. 기존 Phase 5.2 Route 27529·25975 공식 파일의 사본도 읽어 주행 실패와 완료를 분류했다. 이 사본 대조는 오프라인 파서 검증이다. 새 Runner의 폐루프 실행은 Pilot 검증 범위다.

## 기존 계측과 공식 이벤트 소스

| 기존 코드 | 재사용 범위 | Pilot에서 필요한 증거 |
| --- | --- | --- |
| [CARLA 기준 래퍼](../CARLA/tools/run_carla_baseline.py) | 공식 LEAD subprocess, 경로별 평가 폴더, 하드웨어 샘플과 공식 점수 요약 | 중단·센서 오류에서도 최종 점수와 partial artifact 구분 |
| [Learner probe](../CARLA/tools/probe/sitecustomize.py) | GameTime, 현재 프레임·카메라 프레임 범위, 반환 Control, 특징·추론 시간과 표본 계획 출력 | 센서별 실제 Frame/Time, 매 Tick의 Observation/Prediction 식별과 Fresh/Age, 적용된 Controller 참조·Control 및 시간. 현재 종료 시 덤프와 표본 기록으로는 이 계약을 확인할 수 없다. |
| [Expert 관측 Hook](../Data/probe/expert_events.py) | 새 CARLA world snapshot 구분, Ego/Actor 존재, 실제 sensor frame, ScenarioRunner blackboard와 해당 시점의 Actor ID | Benchmark의 ScenarioManager에서 같은 정보를 따로 대조한다. 현재 Hook은 Expert의 `scenario_manager_local`에 연결되어 있다. |
| 고정 Benchmark ScenarioManager와 StatisticsManager | `world.tick` → `GameTime` → Agent 호출 → 실제 `apply_control` → 시나리오 트리. 통계는 각 criterion의 `events`를 읽고 `TrafficEvent.get_frame()`으로 프레임을 구한다. | 공식 평가의 이벤트 객체가 추가되는 시점과 최초 관측 시점을 구분해 보존하고, 종료 시 한 번 더 대조한다. 최종 통계 파일과 보존 이벤트의 타입·프레임·카운트를 검증한다. |

공유 main에는 센서·world tick 세부 타이밍, 실험용 Learner Overlay, metrics journal과 Phase 4 프로파일 수정이 있다. 이 파일은 읽기 전용으로 조사했다. metrics journal은 행을 append하고 종료 시 기존 JSON을 내보내는 경로를 보여 준다. 메모리에는 계속 전체 레코드를 유지하므로 저장 상한과 충돌 시 복구는 별도 검증이 필요하다. 이 Wave에서 P6-SIM-002/004의 새 Hook과 탐지기를 구현하지 않았다.

## 자원과 Pilot 확인 항목

2026년 12월 1일 KST E2E에서 RTX 4080 SUPER 16,376 MiB 중 4,314 MiB가 사용 중이었고, 프로젝트 파일시스템의 가용 공간은 약 383 GiB였다. 기존 CARLA 서버는 2000/2001에서 실행 중이었다. 읽기 전용 RPC로 0.9.16과 Town03/04/05/07/11/12/13/15의 광고 목록을 확인했다. 지도 실제 로드는 Pilot의 확인 범위다.

Phase 5.2의 기존 비교 기록에서 두 평가의 GPU 사용량은 최대 12,410 MiB였다. 기존 서버를 함께 구동한 시점의 시스템 전체 측정값이다. 영상 제외 계측 파일 5개의 합은 두 경로에서 각각 약 2.18 MiB와 1.74 MiB였다. 이 값은 해당 두 실행의 기준이며 Dev10의 자원 상한으로 사용할 수 없다.

10초 pre와 5초 post, 4 Hz는 최대 60개 시점에 해당한다. 기존 6대 카메라의 원본 형상 384×384×4를 그대로 저장한다면 이벤트 1건당 약 202.5 MiB가 필요하다. 해상도·인코딩·샘플 수에 따른 실제 영상 크기, 메모리 피크, 처리 지연과 동시 이벤트를 Pilot에서 측정해 상한을 정한다.

1. Manager가 고정 Manifest/Seed, 금지 경로와 Pilot 2~3개, 평가 전용 출력 경로, 워커별 파일 범위와 교환 fixture를 확인한다.
2. 전용 CARLA에서 지도 로드와 센서 계약을 Smoke Test한다. 디스크 쓰기 실패·센서 누락·프로세스 중단이 점수와 부분 증거에 올바르게 나타나는지 확인한다.
3. 같은 경로에서 기존 계측과 계측 추가 시의 프레임 처리 시간, GPU·디스크 사용량 및 공식 판정 차이를 비교한다. 제한된 전체 참조 기록과 영상의 PTS·world frame·simulation time 연결을 실제 파일로 검증한다.
4. 성공·정상 양보·신호·정체 및 실패 구간에서 노출, 공식 Event, 위험 Candidate를 구분한다. 연속 조건, 중복·겹침, 즉시 트리거, post/flush와 누락 증거를 시험한다.
5. DATA와 검수한 Pilot Bundle의 SHA·크기·Run/Attempt·시간·프레임 참조와 evaluation-only 역할을 대조한다. Dev10 전체 실행과 학습 관련 결정은 그 다음 Gate에서 처리한다.
