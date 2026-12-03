# Phase 6 §55 사후 진단 규칙 계약

EDFW-P6-W4-SIM-DIAGNOSTIC-RULE-CONTRACT · P6-SIM-008. 기준 커밋은 `b8a818c644f7bcab8f40c03f0b22df136d02a939`다. 인계된 [§47–58 원문](../../diagnostic-requirements/PHASE6_REQUIREMENTS_47-58.md)은 8,947 B이고 SHA-256은 `fbf16d19bf068c8a92f8c062240e6d9bfb9c3960a7dbf74422180d61638d736a`다. 기존 [근거 추출](36_PHASE6_SIM_DIAGNOSTIC_FOUNDATION.md)을 사용한다.

## 출력 계약

`phase6-diagnostic-rules/cpu-v1`은 평가 전용 CPU 검증 산출물이다. Run·Attempt·Route·Event ID와 입력 봉인 SHA-256, Context, Observed Failure, Diagnostic Evidence, Root Cause Candidate를 분리한다. 공식 평가 원문에 대조된 사건만 실패 분류와 규칙 판정의 근거가 된다. 임의로 확정한 통계 적격은 없다.

인계 요약은 13개로 기재했으며 검증된 §55 원문은 14개를 열거한다. 각 규칙은 `confidence_or_evidence_level`을 포함해 원문에 열거된 14개 필드 전체를 반환한다. `SUPPORTED`, `NOT_SUPPORTED`, `INSUFFICIENT_EVIDENCE`, `NOT_APPLICABLE`를 사용한다. 적용 여부 자체가 미확인이면 `applicable=null`이다. 근거가 빈 경우 `UNKNOWN`, 같은 프레임의 지지와 반대가 함께 있으면 `AMBIGUOUS`로 기록한다. 일치 확인은 `DIRECT_OBSERVATION`, 규칙에 따라 지지되는 후보는 `RULE_SUPPORTED`다. `HUMAN_CONFIRMED`는 연구자 검토에 해당하는 수준이다. CPU 엔진에서 자동 발행하지 않는다. `NOT_SUPPORTED`는 개별 규칙의 판정이며 다른 설명 후보는 그대로 검토할 수 있다.

측정·지지·반대는 원본 파일명·SHA-256, World Frame과 두 시계, Actor와 해당 Observation·Prediction·Control, 양·단위·좌표계를 보존한다. 합성 보조 근거는 승인 프로젝트 상대경로와 파일 내부 JSON Pointer를 사용한다. 잘못된 Actor·시각·좌표나 확인되지 않은 적용 참조는 후보 입력에서 제외한다. 동일 Attempt에서 여러 지지 후보가 동시에 나올 수 있다.

## 규칙이 계산하는 범위

| 근거 범주 | 이 구현에서 대조하는 것 | Pilot에 필요한 근거 |
| --- | --- | --- |
| 인지 | 실제 사용 Observation의 카메라 프레임·센서 시각에 묶인 Actor 가시성과 Closed-loop 보조 분류 비교. 미가시성은 해당 분류 규칙의 적용 범위 밖이다. Offline 복원값은 Closed-loop 판정에 사용하지 않는다. | 실제 관측 가능성·가림, 대응 GT와 카메라 Calibration, 실제 반환된 보조 Head와 클래스·박스·깊이·BEV의 정합 |
| 공간 계획 | 적용된 spatial route의 model-ego→CARLA World 변환 후 Ego 크기·bbox offset·Heading을 사용해 표본별 정적 장애물과 Footprint 교차 계산 | 실 모델 좌표 변환, 차선·도로 경계, 정적 지오메트리, 표본 사이의 연속 영역과 회피 허용 조건 |
| 시간 계획 | 8개 Waypoint, 0.25초 간격을 사용한 이동량과 구간평균 속도. 실제로 쓰인 Waypoint와 사전 동적 Actor 예측을 적용 이후부터 공식 발생까지의 공통 시각에서 대조한다. | 실제 Waypoint 참조와 동역학, 동적 Actor의 같은 시각 Forecast, 경로 일관성과 실제 사건 시간 대조 |
| 속도 | 실제 Ego 속도, 사용된 raw·후처리 목표 속도, 적용 brake. 독립 자료로 현재 정지 의무와 해당 경로 상충이 확인된 프레임에서 목표 속도를 비교한다. | 실제 권한·정지선·횡단 조건, logits·distribution, Actor 속도·Headway·TTC, 연속 차량 응답 |
| 제어 | 실제 Control 및 참조, forward 속도 추종 오차, 유효 변환과 경로가 있는 경우 횡·Heading 오차, 조향 포화 여부. 고정 LEAD의 양의 brake에서 throttle을 0으로 하는 동작과 생성·적용 명령의 일치를 대조한다. | 실 추종 참조의 변환, 공식 차량 응답과 제동 지연을 연결하는 연속 프레임 |
| Navigation | 시각이 일치하는 Previous/Current/Next 목표와 글로벌 경로 구간, 실제 적용 경로의 유일한 분기 구역을 비교한다. 확인된 양보·회피는 분기 검사에서 제외한다. | 실제 Route 진행·지도 교차로 분기·활성 maneuver 및 상황별 우회 의도 |
| 관측·시스템 | 실제 적용된 Prediction의 입력 카메라 frame/timestamp 불일치 확인 | 센서 누락·지연과 시스템 상태, 재사용 샘플의 실제 원천 |

공간·시간 규칙에서 교차가 없는 것은 평가한 표본에 대한 결과다. 위험 속도와 정차 판정에는 독립적인 통행 근거가 필요하다. 시간 간격, 차량 제어 범위, 정지 목표와 고정 LEAD 제어 제약만 따르며 임의 경험 임계값과 확률을 추가하지 않았다.

## 시간과 비교

§56은 외부 상황 표본, 입력 Observation, 실제 사용 Prediction의 생성, Control 적용, 차량 응답, 위험, 공식 발생을 구분한다. 적용 전후를 monotonic 시계로 대조하며 공식 최초 관측은 별도 필드다. 접촉 이후 감속과 같은 프레임에 생성됐지만 적용되지 않은 Prediction은 원인 입력에서 제외한다. 같은 프레임에서 미사용 Prediction이 확인되면 발행 출처와 실제 적용 ID를 함께 남긴다. 명령에 연결된 차량 반응이나 실제 위험 시작 근거가 없으면 그 시계 단계는 null과 사유를 기록한다.

§57 비교에는 동일 관측 Offline Expert, 별도 Expert 주행, 동일 지도 유사 상황, Learner 미래 실제 주행 유형을 유지한다. 동일 관측은 실제 사용된 Prediction의 Observation·시각·Attempt를 확인한다. 별도 실행은 자체 식별자를 유지하며 유사 상황은 지도와 비교 사유를 확인한다. Learner 미래는 같은 봉인에서 원본 관측을 대조한다. 모든 비교는 평가 전용이며 현재 규칙의 인과 입력과 학습 데이터에서 제외한다.

## 실행 및 Proof

```bash
project="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
cd "$project/CARLA/runs/phase6-w1/worktree"
proof="$PWD/CARLA/runs/phase6-diagnostic-rule-proof"
export TMPDIR="$proof/tmp" XDG_CACHE_HOME="$proof/cache" CUDA_VISIBLE_DEVICES="" PYTHONDONTWRITEBYTECODE=1
"$project/TFv6/.venv/bin/python" -B -m unittest discover -s CARLA/tests -v
"$project/TFv6/.venv/bin/python" -B CARLA/tools/phase6_diagnose.py \
  --project "$project" --bundle "$sealed_cpu_bundle" --manifest-sha256 "$seal" \
  --event-id off:cpu-collision --world-frame 102 --allow-fixture \
  --cpu-case "$cpu_case" --cpu-case-sha256 "$cpu_case_sha" --output-dir "$proof/diagnostics"
```

`--cpu-case`와 SHA-256은 선택 항목이다. 출력은 봉인과 별도의 `diagnostics/`에서 신규 파일만 허용한다. 기존 Route 27529·25975 인프라 오류 봉인은 각각 원래 매니페스트 해시로 확인하며 진단 출력을 생성할 수 없다.
