# Phase 6 Pilot 원본 봉인 기반 사후 진단

EDFW-P6-W4-SIM-DIAGNOSTIC-NATIVE-INPUT · P6-SIM-008. 이 경로는 [§55 CPU 규칙 계약](37_PHASE6_SIM_DIAGNOSTIC_RULE_CONTRACT.md)과 같은 규칙·판정·근거 수준을 사용한다. 기존 CPU 봉인, 증거, 14개 규칙 필드와 CPU 출력 스키마를 유지한다.

## 진단 입력과 적용 경계

기본 실행은 `carla_evaluation`의 `phase6/v0.1` 원본 봉인과 별도로 전달된 Manifest SHA-256을 [SIM 원본 검증기](32_PHASE6_SIM_LIVE_EXPORT.md)로 검사한다. 원본 공식 checkpoint의 종료·Route·적격 상태, Run·Attempt·Route ID, 전체 파일 역할·크기·해시와 내부 참조를 대조한다. 종료된 완료·주행 실패 Attempt의 네이티브 Event ID를 지정한다. 인프라 오류·중단과 존재하지 않는 Event ID는 거부하며 진단 파일을 쓰지 않는다.

Event의 발생과 최초 관측 시각을 구분한다. 원인 입력은 실제 발생 이전 World Frame을 사용한다. 그 프레임에 적용된 Control과 원래 Prediction, Prediction이 소비한 Observation을 ID와 시계로 추적한다. 요청 프레임의 관측이 없거나 사건 이후이면 인과 입력 없이 `INSUFFICIENT_EVIDENCE`와 이유를 반환한다. 독립 공식 원문 대조가 성립하지 않은 사건의 후보도 근거 부족으로 남긴다. 봉인과 사용한 원본 파일은 결과 발행 전 SHA-256을 다시 확인한다.

같은 봉인의 상세 카메라 클립에 정확한 World Frame·시뮬레이션 및 경로 시각·Observation ID·Ego·관련 Actor가 있으면 원본 WorldSnapshot에서 거리와 속도를 기록한다. 같은 프레임의 기록이 모순되거나 표본이 보존되지 않았다면 이유와 함께 UNKNOWN이다. 이 표본으로 가시성, 우선권, 지도 경계, 안전 통과, 연속 차량 반응을 추정하지 않는다. 현재 봉인에서 입증할 수 없는 인지 GT, 모델-World 변환, 동적 Forecast와 정지·Navigation 근거는 규칙의 결측 사유로 남는다.

`--allow-fixture`는 명시적인 CPU 모드다. 이 모드에서만 기존 `--cpu-case`와 그 SHA-256을 사용할 수 있다. CPU 모드와 CARLA 모드의 source kind 및 출력 스키마를 대조한다. 현 단계에서 정상 CARLA 양성 봉인에 대한 종단 검증은 Pilot 대기다.

## DATA 인계 계약

| 항목 | 값 또는 검증 방법 |
| --- | --- |
| 파생 JSON 스키마 | `phase6-diagnostic-rules/carla-v1`, `source_kind=carla_evaluation`, `data_role=evaluation_only`; `diagnostics[]`의 §55 원문 14필드 |
| 원본 링크 | `input_manifest_sha256`, `evaluation_batch_id`, `evaluation_run_id`, `attempt_id`, `route_id`, `event_id`, `requested_world_frame`, `rule_set_version` |
| 사건 링크 | `observed_failure.native_event`의 상대 파일 경로·SHA-256·Event ID·revision, `original_event_key`, 선택적 `native_event_id`, 공식 checkpoint 참조와 별도 발생/최초 관측 시계 |
| 측정 링크 | 같은 Seal 내 파일 상대경로·SHA-256·프레임·시각·Actor와 관련 ID. 상세 클립 Actor 표본은 `clip_ids`와 Observation ID를 추가한다. |
| 통계와 Dataset | `derivation.final_statistics_eligible=false`, `derivation.expert_eligible=false`. 공식 원본 적격과 별개로 파생 결과를 검토한다. 산출물은 원본 봉인과 학습 Dataset 밖에 둔다. |
| 외부 전달 검증 | 원본 봉인 SHA-256과 파생 JSON SHA-256을 함께 전달한다. DATA에서 원본을 검증하고 동일 Event·프레임의 규칙을 재계산해 JSON 바이트와 대조한다. 검증은 파일을 쓰지 않는다. |

SIM 작성 명령은 승인 프로젝트의 `CARLA/runs` 아래 별도 `diagnostics` 디렉터리를 사용한다. DATA 검증 명령은 DATA 승인 프로젝트 내부에 수신한 원본과 파생 파일 경로를 지정한다. 두 명령에서 해당 장비에 준비된 동일 진단 리비전의 Python 실행 환경을 사용한다.

```bash
"$project/TFv6/.venv/bin/python" -B CARLA/tools/phase6_diagnose.py \
  --project "$project" --bundle "$sealed_attempt" --manifest-sha256 "$seal" \
  --event-id "$event_id" --world-frame "$pre_event_frame" \
  --output-dir "$project/CARLA/runs/$analysis_run/diagnostics"

"$project/TFv6/.venv/bin/python" -B CARLA/tools/phase6_diagnose.py \
  --project "$project" --bundle "$sealed_attempt" --manifest-sha256 "$seal" \
  --event-id "$event_id" --world-frame "$pre_event_frame" \
  --verify-report "$received_report" --report-sha256 "$report_sha"
```

Pilot에서 완료·주행 실패, 규칙 적용 가능·근거 부족을 실제 봉인으로 대조할 예정이다. 우선 검증 항목은 원본 Event·Actor, 실제 적용 Prediction·Control, 관측의 결측과 프레임, 데이터 수신 후 재계산 결과 일치 여부다.
