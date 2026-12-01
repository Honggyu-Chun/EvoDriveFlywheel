# Phase 6 공식 Dev10 실행 준비

EDFW-P6-W4-SIM-DEV10-READY · P6-SIM-004/007/009/010.

## 고정 실행 사양

Bench2Drive 0.0.4의 순서로 3514 → 3255 → 26405 → 25381 → 25378 → 25424 → 2091 → 27494 → 17569 → 28198을 단일 CARLA에서 순차 처리한다. [동결 카탈로그](../CARLA/phase6_routes.json)에 원본 XML, 경로별 XML, 모델·Config SHA-256과 CARLA·LEAD·py123d 버전이 있다.

모든 Route에 `--evidence-mode full --route-video --six-camera-evidence --level-c-observer`를 적용한다. CARLA 0.9.16, Epic, TFv6 Vision-only ResNet34 BF16, 모델·Traffic Manager seed 0, NUMBA 2스레드, 공식 Controller와 평가기를 사용한다. 4 Hz 전체 주행 Mosaic과 PTS, 기존 Trigger의 10초 전·5초 후 창과 6카메라 상세 자료를 수집한다. 전체 시각의 단일 카메라 Full Reference는 이 프로필의 수집 범위 밖이다.

같은 인자로 Runner의 `plan`을 호출하면 실평가 없이 순서, 프로필, Tier와 Observer 소스 해시를 출력한다. 실행 당시 Runner는 새 배치 ID와 `started_at`을 생성한다. 아래 옵션은 승인과 별개인 수집 설정이다. 실제 첫 실행 등록은 승인 결정·시각을 생성된 `run.json` 원본 SHA와 연결하며, [공식 성공률 계약](40_PHASE6_SIM_OFFICIAL_DEV10_SUCCESS.md)을 따른다.

## Level C 및 반입

3255와 26405는 기존 [경로별 Level C 해석](43_PHASE6_SIM_LEVEL_C_OBSERVER.md)을 사용한다. 나머지 8개는 XML 이름·고정 native class·Route 변수·Ego ID가 일치하는 Instance를 관측한다. 같은 WorldSnapshot에서 확인한 위치·속도·차로, native `other_actors`에 등록된 Actor, 활성 플래그, Behavior Tree root와 직계 child의 이름·클래스·상태를 기록한다. 등록되지 않은 동적 Actor, 이미 종료된 전이, 개별 시나리오의 종료 분기 의미나 실제 갈등 구역 통과는 확인 가능 범위 밖이다. 원본 Actor와 Ego가 같은 발생 Frame에 단일 Instance에서 확인된 공식 이벤트만 연결한다. 근거를 확인하지 못한 노출·분기·성패는 null과 사유를 남긴다.

`dev10_first_capture` 프로필의 `level-c-observations/<route>/<attempt>/`는 `phase6-level-c-observation/candidate-v1`의 선택적 연구 보조 자료다. 공식 Attempt 봉인과 별도로 `status.json`, `capture-timing.json`, `level-c-observations.jsonl`의 바이트와 SHA-256을 대조한다. Run/Attempt/Route/World Frame, 두 시계와 공식 이벤트의 Event ID·revision·원문 정규화 해시로 결합한다. `technical_validation_only`의 기존 light 봉인과 Wave 3의 기존 해시 조합은 계속 검증된다.

sidecar 상한은 32 MiB·8,192행이다. 각 Instance에서 Actor 최대 8개와 root의 직접 child 최대 8개를 조회하며, 초과 시 부분 기록과 사유를 남긴다. 원본 접두부의 해시, 수집 행 수, 드롭과 cap 사유를 최종 상태에 보존한다. Native 발생 시각이 없을 때 최초 관측 시각으로 대체하지 않는다. Actor 좌표는 해당 프레임의 Behavior Tree 갱신 이전 물리 스냅샷이다.

## 예산과 실행 증거

파일 본문 상한 합계는 Attempt당 영상·Trigger 512 MiB, v0.1 64 MiB, Level C 32 MiB로 608 MiB다. 10회는 약 5.94 GiB이며 로그·메타데이터·캐시와 봉인 사본은 별도다. 기존 Pilot exporter는 저장소별 2 GiB 누적 상한을 유지한다. 첫 10개 경로의 실제 봉인 합계가 이 상한을 넘으면 원본을 보존하고 반입 예산을 조율한다. Mosaic은 1,024프레임·JPEG 48 MiB·영상 48 MiB 상한이다. 두 영상 버퍼가 공존할 때 설정된 payload RAM 상한의 합은 104 MiB이며 전체 프로세스 RAM 사용량과 별개다.

CPU 시험은 10개 경로의 순차 호출과 sidecar 선택 유무의 공식 결과 객체, baseline과 전체 수집에서의 Launcher 인자·적용 제어·예측·공식 Event, Trigger와 실제 인코딩 영상·6카메라 창, 공통 Actor·시계·결측·cap을 검증한다. 실환경에서는 공식 최초 10회의 저장량·오버헤드와 기록 완전성을 새로 측정한다.
