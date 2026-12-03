# Phase 6 공식 Dev10 성공률

EDFW-P6-W4-SIM-OFFICIAL-SUCCESS-GATE · P6-SIM-007/009 · §122. 기준은 트리거 탐지·증거 집계 커밋 `c2afea66b2fa29a59f828f9b0253fe43f367b372`다.

## 판정과 분모

Bench2Drive 0.0.4는 원본 Route 상태가 `Completed` 또는 `Perfect`이고 `min_speed_infractions`를 제외한 모든 위반 목록이 비어 있는 Route를 성공으로 센다. 원본 checkpoint의 위반 목록에서 고정 평가기가 초기화하는 항목을 모두 찾고 값이 메시지 목록인지 확인한다. 원본 `num_infractions`가 있으면 목록의 총합과 대조한다. 위반 있는 완료와 공식 주행 실패는 실패다. 원본이 없거나 위반 인벤토리가 불완전하거나 불일치하면 판정 미확인이다. [Bench2Drive 0.0.4 고정 원본 구현](https://github.com/Thinklab-SJTU/Bench2Drive/blob/55831bf43c8097404157753afb21990a192c7a6d/tools/merge_route_json.py)

정식 Dev10은 로컬 고정 카탈로그 SHA-256 `1c9e64ff33fbb76f4aa0fd958f0eee3a07ae6fa350750e20b2e40ac4dba59632`와 공식 Dev10 XML SHA-256 `6dc398c3835578f026d6268c9a8db4bcabf2113a2f9a141611b66fe48bc68327`에 연결한다. 순서는 3514, 3255, 26405, 25381, 25378, 25424, 2091, 27494, 17569, 28198이다. Run plan이 지정된 모델·Config·평가 프로토콜·XML 정의와 10개 Route 전체를 포함하는지 기존 원본 봉인 검증기와 대조한다. [고정 평가 프로토콜](29_PHASE6_SIM_WAVE1.md)

각 Route는 Runner가 기록한 첫 물리 Attempt인 `000001-…` 한 건과 정확히 연결한다. 최초 평가의 원본 공식 checkpoint가 완료·주행 실패 판정으로 검증돼야 한다. 첫 Attempt 시각은 Run 시작 이후이고 고정 순서대로 증가해야 한다. 이후 물리 Attempt는 분모에서 제외한다. 누락된 첫 Attempt, 복수의 최초 ordinal, 첫 Attempt의 인프라 오류, 시간 충돌은 별도 사유로 남긴다. 재시도 성공은 누락된 최초 평가를 대체할 수 없다.

## 목적 승인 자료

기존 Run plan의 `set`과 Route 목록은 정식 평가 승인 목적을 기록하지 않는다. Manager가 연구자 승인 원문과 대조한 등록 자료 및 별도로 확인한 SHA-256을 측정에 제공한다. 승인 시각은 실제 Run 시작 전의 결정 시각이다. Run이 생성된 뒤 승인 결정과 실제 Run plan 해시를 연결해 등록 자료를 전달할 수 있다. 평가 엔진이 승인 자체를 생성하지는 않는다.

| 등록 JSON 필드 | 값 |
| --- | --- |
| `schema` | `phase6-official-dev10-registration/v1` |
| `data_role`, `source_kind`, `evaluation_purpose` | `evaluation_only`, `approved_official_dev10_registration`, `official_dev10_initial_evaluation` |
| `decision_id`, `approved_at` | 실제 승인 결정 ID와 타임존을 포함하는 ISO 8601 사전 승인 시각 |
| `evaluation_batch_id`, `input_run_sha256` | 원본 봉인의 Batch ID와 파일 인벤토리의 `run.json` SHA-256 |
| `route_catalog_sha256`, `official_dev10_xml_sha256`, `route_ids` | 위에 고정한 두 해시와 순서 있는 10개 Route ID |

등록 파일은 승인 프로젝트 안의 원본 봉인 밖에 둔다. `--dev10-registration FILE SHA256`로 지정하며, SHA-256의 출처는 승인 인계에서 따로 확인한다. 등록이 없거나 해시·목적·Run 바인딩·승인 시점이 일치하지 않으면 정식 결과를 미산출로 남긴다.

## 보고 스키마

`phase6-trigger-validation/v2`는 과거 v1의 `summary.official_success`를 두 필드로 분리한다. 기존 v1 산출물과 원본 공식 점수는 보존한다.

- `summary.official_attempt_completion_rate`는 원본 판정 완료 수 / 완료·주행 실패로 판정된 물리 Attempt 수다. 단위는 `terminal_physical_attempts_with_official_result`다.
- `summary.official_dev10_success_rate`는 모든 Gate를 통과했을 때에만 성공 Route 수 / 10이다. 단위는 `unique_frozen_dev10_first_evaluation_routes`다. 미산출이면 `numerator`, `denominator`, `value`는 null이다.
- `official_dev10_gate`에 고정 Route·해시, 등록 판정, 각 Route 첫 Attempt의 봉인 SHA-256과 판정, 제외한 후속 Attempt, 모든 Gate 사유를 기록한다. `attempts[].bench2drive_route_success`에는 개별 원본을 판정한 결과와 차단 위반 건수를 기록한다.

CPU, Smoke, Set A, 부분 Dev10, 최초 평가가 모호한 Run은 정식 분모를 갖지 않는다. 전체 Dev10의 정상 실제 검증은 Pilot 이후 진행한다.
