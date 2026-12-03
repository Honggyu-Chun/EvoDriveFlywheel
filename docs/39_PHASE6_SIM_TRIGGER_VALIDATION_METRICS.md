# Phase 6 공식 실패 탐지와 증거 보존 검증

EDFW-P6-W4-SIM-TRIGGER-VALIDATION-METRICS · P6-SIM-004/005/006/008. 기준은 [native 진단](38_PHASE6_SIM_DIAGNOSTIC_NATIVE_INPUT.md) 커밋 `36c34fba714736f75a6828c60b243fb9ac51268c`다. 공식 원본과 계측을 여는 데 [원본 봉인 검증](32_PHASE6_SIM_LIVE_EXPORT.md)을 사용한다.

## 배치와 분모

공급한 Attempt들을 동일 Batch ID와 Run plan SHA-256로 확인한다. 같은 물리 Attempt의 동일 Seal 재입력은 중복 등록으로 세고 한 번 평가한다. ID가 같은 다른 Seal, 타 Batch·타 출처와 잘못된 계측 시계는 등록 단계에서 거부한다. 공식 실행 오류는 `EXECUTION_ERROR`로 기록하고, 미제출 Route 목록과 구분한다. 같은 Route를 실제로 재실행한 여러 물리 Attempt는 각각 명시한다.

| 측정 | 분자와 분모 |
| --- | --- |
| 공식 Attempt 완료율 | 공식 완료 물리 Attempt / 공식 완료 또는 주행 실패 판정이 있는 물리 Attempt |
| 공식 Dev10 성공률 | 동결된 10개 Route의 첫 실제 평가에서 Bench2Drive 성공 판정을 만족한 Route / 10. [정식 평가 승인 및 최초 Attempt 검증](40_PHASE6_SIM_OFFICIAL_DEV10_SUCCESS.md) |
| Official Hard Failure Recall | 공식 checkpoint에서 현재 Level A 정책에 매핑되는 건 중 같은 네이티브 Event ID·원본 Source Event·Actor·최초 관측에 연결된 Level A 검출 / 해당 공식 checkpoint 사건 |
| 공식 Hard Failure Evidence Coverage | 매핑된 공식 사건 중 하나 이상의 검증된 보존 프레임이 연결된 건 / 해당 공식 checkpoint 사건 |
| 증거 종류별 Coverage | 한 장 이상 보존 또는 producer가 complete로 기록한 검출 / 해당 증거를 요청한 검출. 원본 JPEG, 인코딩 영상, 6카메라 상세 pack을 각각 계산한다. |
| 일반 경고 Precision / Recall | 독립 검수가 완료되고 매칭이 해소된 범위의 TP / (TP+FP), TP / (TP+FN). 원본 Level A 발생이나 후보만 남은 Episode는 일반 경고 검출 건수에서 제외한다. |

공식 Hard Failure의 범주는 고정 exporter와 Level A의 공통 이벤트를 따른다. 현재 매핑 밖의 공식 항목은 별도 목록을 유지한다. 공식 checkpoint의 종류·메시지 SHA-256·건수를 네이티브 원문과 대조하고, 메시지가 같으면 원본 순번을 추측하지 않는다. Actor·Source Event 충돌이나 초과·모호한 원문은 `UNRESOLVED`로 남긴다. 고유 Event의 revision은 보존하되 추가 검출로 세지 않는다. 봉인 검증은 같은 ID의 직렬화된 중복 검출을 거부한다. 종료된 트리거·공식 관측 범위에서 Event 원문이 없으면 `MISSING_NATIVE_EVENT`, 원문은 있으나 Level A 신호가 없으면 `MISSING_DETECTION`이다. 경량 모드, 저널 누락·미종료는 `UNINSPECTED`로 둔다. 모수 미확인·미검사·미해결과 0분모에는 수치와 별도로 이유를 기록한다.

## 시각, 증거와 검수 부담

공식 발생→검출, 공식 최초 관측→검출, Level B 후보 시작→검출은 독립 시계 구간이다. World Frame, 시뮬레이션·경로 µs를 원본 그대로 유지한다. 원래 발생 시계를 확보하지 못한 건의 지연은 계산하지 않는다. 클립의 요청 구간, 실제 pre/검출 시각/post 표본, 부분 사유와 원본 파일·해시를 보존한다. 정확한 검출 프레임과 공식 발생 프레임의 보존 여부는 전체 시계 키로 대조한다. 코덱 `pts`와 `pts_time_base`는 실제 소스 Frame 옆에 별도 필드로 기록한다. 이벤트 창에 기대한 정확한 World Frame 목록이 없으면 요청 프레임 대비 보존율은 미계산이다. 인코딩 보존율은 동일한 검증된 JPEG 프레임 집합을 분모로 삼는다.

후보만 남은 경우, 발생한 Level B 경고, 회복·지속조건 미충족, 종료 뒤에도 미해결인 Episode를 구분한다. 검수 부담에는 경고·후보·미해결 Episode와 보존 미디어 항목 수를 기록한다. 실제 사람 검수 시간은 독립 검수 자료가 제공한 `review_duration_us`가 모두 확인된 경우에 집계한다.

봉인과 지표는 같은 Level B Event ID에서 Actor와 후보 시작 시각이 일치하는지, 후보·검출·회복·종결이 원본 기록 순서를 따르는지 함께 검증한다. World Frame, Simulation Time, Route Time은 모두 증가해야 한다. Actor 상태 한도에 따른 즉시 종결과 마지막 관측의 정리 종결은 세 값이 모두 같을 수 있다. 종결이 누락된 부분 기록은 관측된 순서가 유효하면 미해결로 보존한다. 순서나 시계가 모순되는 입력은 검출 집계에 사용하기 전에 거절한다.

## 독립 검수 입력

`--matching-policy FILE SHA256`와 `--human-reference FILE SHA256`를 함께 제공한 경우만 일반 경고를 평가한다. 현재 실제 Pilot의 승인 정책과 Human Reference는 확보 대기다.

- 정책의 스키마는 `phase6-trigger-matching-policy/v1`이다. Batch ID, `data_role=evaluation_only`, 실제의 `source_kind=preregistered_matching_policy`, `policy_id`, UTC 오프셋이 있는 `registered_at`, `warning_kind=longitudinal_ttc`, `time_clock=route_time_us`, `matching=same_actor_unique_reference_then_first_detection`, 명시적인 `before_us`와 `after_us`를 요구한다. 등록 시각은 평가에 포함된 실제 완료·주행 실패 Attempt 각각의 시작보다 앞서야 한다. 시간 허용창에 기본값이 없다.
- 확인적 점수 산출에 쓰는 Reference 스키마는 `phase6-trigger-human-reference/v2`다. Batch ID, `data_role=evaluation_only`, 실제의 `source_kind=independent_human_review`, 정확한 `policy_sha256`, `independent_annotation=true`, `review_revision`, `reviewed_at`, `attempts[]`를 요구한다. 각 레코드에 `evaluation_run_id`, `attempt_id`, `route_id`, `input_manifest_sha256`, 선택적 검수시간을 둔다. Reference가 지정한 모든 Attempt에서 `registered_at < started_at < recorded_at < reviewed_at`이어야 한다. 시작과 기록 시각은 해당 봉인의 `attempt.json`과 `outcome.json`에서 해시와 길이가 일치하는 바이트를 읽어 확인한다. 시각 누락, 잘못된 형식, 동일 시각 또는 역순은 입력을 거절한다.
- `review_windows`의 상태는 `COMPLETE`, `UNINSPECTED`, `UNRESOLVED`다. `positive_events`의 각 행에는 독립 사건 ID·Actor ID·`event_type`·관측 구간을 둔다. 구간은 경로 µs의 `start_us`와 `end_us_exclusive`로 지정한다. 모든 양성의 `event_type`이 등록한 `warning_kind`와 정확히 같아야 한다. 유형이 없거나 다른 유형이 섞인 입력 전체를 거절하며, 충돌 등 다른 사건의 행을 TP나 FN에 넣지 않는다. CPU 두 입력의 출처는 모두 `cpu_contract_fixture`이며 v2 합성 사례도 명시적 유형과 봉인 안의 두 시각을 요구한다. 기존 v1 Reference는 확인적 점수에 자동 반입되지 않는다.
- 같은 유형과 Actor의 검출을 독립 양성 구간과 등록된 앞뒤 허용창에 대조한다. 허용창 전체가 하나의 완료 검수 구간에 있어야 해당 양성을 평가한다. 하나의 검수 사건에 여러 경고가 매칭되면 첫 검출을 TP로 하고 나머지를 중복 FP로 표시한다. 여러 검수 사건과 적합한 경고는 모호로 남기며 TP·FP·FN 분모에서 해당 미해결 항목을 제외한다. 누락된 검수 범위나 불완전한 탐지 저널도 수치에서 제외한다.

## 실행과 Pilot 검증

```bash
"$project/TFv6/.venv/bin/python" -B CARLA/tools/phase6_trigger_metrics.py \
  --project "$project" \
  --attempt "$first_sealed_attempt" "$first_seal" \
  --attempt "$second_sealed_attempt" "$second_seal" \
  --output-dir "$project/CARLA/runs/$analysis_run/trigger-metrics"
```

새 결과는 `phase6-trigger-validation/v2`의 평가 전용 JSON이며 경로·SHA-256·크기를 출력한다. CPU 검증은 `--allow-fixture`를 사용한다. 원본 봉인과 학습 자료 밖에 저장한다. 기존 v1의 `official_success`는 물리 Attempt 완료율을 기록한 과거 키다.

Pilot과 Dev10에서는 실제 완료 Attempt의 공식 checkpoint 사건 전체와 Source Event·Actor·시계를 대조한다. 실제 증거 캡처 손실과 PTS 동기, 검수자 독립성과 시간, 사전 정책에 맞춘 경고 TP/FP/FN, 정상 양보 구간 및 부분·미해결에 대한 연구자 판정을 검증한다.
