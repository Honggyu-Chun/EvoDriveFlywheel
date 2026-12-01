# Phase 6 Dev10 원본 영상 복구와 17569 봉인

공식 첫 배치 `1a4acb88a2b04754a824676e87f5f20f`는 Producer `4cbad1ec2723145c399985dbac211352fe5ee736`에서 기록됐다. 이 문서의 영상과 오프라인 검증은 종료 후 작업이다. 프로필, 공식 결과, 원래 관측·영상·봉인의 파일은 보존한다.

## 17569 종결 MinSpeedTest

공식 checkpoint는 Completed, 완주율 100%, Driving Score 60.0, 차량 충돌 1건이다. 충돌 Actor `28681`은 World Frame 16164에 발생했고 16165에 처음 관측됐다.

마지막 Agent 관측 Frame 16380 뒤 Frame 16381의 종결 `MinSpeedTest` 이벤트에서 원래 exporter가 거절했다. 두 프레임의 Simulation 시각 차이는 50 ms이고 Route 시각은 17.750초로 같다. 기존 검사에 있는 종결 MinSpeed 규칙은 그대로 적용한다. `telemetry_status`가 partial일 때 공식 checkpoint의 MinSpeed 메시지 목록을 넘겨주지 않는 경계에 한해, 고정 배치·Attempt·Ego·정확한 이벤트·공식 문서와 7개 입력 해시를 모두 대조한 뒤 목록을 전달한다. Frame 16381의 관측과 센서 자료는 결측이며 telemetry 및 영상 tier는 partial로 남는다.

[오프라인 검증기 패치](../CARLA/tools/offline/dev10-first-export.patch)는 **별도 사본**의 `phase6_export.py`에 적용한다. 원본 실행 버전에 쓰지 않는다. 사본에 필요한 공식 Runner·검증 모듈은 Producer 작업 트리를 `PYTHONPATH`에 넣어 참조한다. 원본 exporter로 검증하면 `unrecorded world frame: 16381`에서 거절한다. 오프라인 검증기에서 실제 입력을 통과시켰고 다른 ID, 파일 해시, 주체와 시각·내용을 넣은 복제 입력 19건을 거절했다.

## 두 영상 tier의 최종화 문제

[TierRecorder.finish](../CARLA/tools/probe/phase6_tiers.py)에서 상세 clip flush가 Mosaic mux 및 최종 상태 기록보다 먼저 실행된다. 상세 clip을 기록할 때 예외가 발생하면 이미 써 둔 pack과 Mosaic JPEG는 남고 후속 단계가 실행되지 않을 수 있다. 25378에는 그 예외의 구체 값이 남아 있지 않다. 17569는 `video_tiers:progress:ValueError` 116건을 남겼다. 상세 clip의 JSON 인코딩에 비유한 값이 들어간 CPU 시험에서 pack 보존, index 및 mux 결측, `incomplete` 상태를 재현했다. 실제 오류의 입력값은 확인되지 않았다.

| Route | 실제 근거 | 시간 범위 (Route 시계) | 재생 자료 |
| --- | --- | --- | --- |
| 25378 | 긴급차량 양보 위반 Frame 11037, 12.450초 | 전방 및 상세 표본 2.550–12.550초. 경로 종료로 요청 사후 구간 일부 결측 | Mosaic 51장, 원본 pack 41개에서 카메라별 41장 |
| 17569 | 차량 충돌 Frame 16164, 6.950초 | 전방 및 상세 표본 0.050–11.800초. 요청한 사전 창의 시작이 경로 시작 전 | Mosaic 71장, 원본 pack 48개에서 카메라별 48장 |

[재생 도구](../CARLA/tools/phase6_replay_preserved_tiers.py)는 봉인으로 검증한 Mosaic JPEG·World Frame 시계와 기존 전방 클립의 PTS를 참조한다. 각 카메라 pack은 이벤트 ID에서 나온 파일명과 같은 World Frame의 봉인된 Mosaic 센서 시계를 대조한다. 원본 pack에는 상세 per-frame index가 없으므로 관련 문맥은 미확인으로 둔다. 출력 H.264 MP4를 다시 디코딩해 모든 PTS와 실제 시뮬레이션 시계의 차이를 대조한다. 원본 JPEG·pack 해시, 변환 후 PTS, World Frame 및 시계는 출력 `replay.json`에 기록된다. 합성·반복 프레임은 0장이다.

`python -B -m phase6_replay_preserved_tiers --project PROJECT --attempt ORIGINAL_ATTEMPT --bundle SEALED_ATTEMPT --seal-sha256 SHA --output REVIEW_DIRECTORY`로 별도 프로젝트 내부 디렉터리에 기록한다. 17569는 패치를 적용한 사본 디렉터리를 `PYTHONPATH`의 가장 앞에 둔다. 전방 클립과 파생 H.264, 공식 원본과 평가 결과는 각 역할에 따라 인계한다.
