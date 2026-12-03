# Phase 6 사후 진단 근거 준비

EDFW-P6-W4-SIM-DIAGNOSTIC-FOUNDATION · P6-SIM-008. 기준은 STOP-PROVENANCE `92855c8a5f31e7f1e0ec3358e84430c77dddd237`이다.

## CPU 검증 범위

`phase6_diagnostic_inputs.py`는 기존 SIM Attempt 봉인의 SHA-256, Run·Attempt·Route ID, 공식 평가, 기록 간 참조를 검증한다. 네이티브 Event ID, Criterion, Ego subject와 사건 Actor를 유지하고 공식 infraction 원문의 메시지와 대조한다. 메시지나 공식 집계가 맞지 않으면 `official_corroborated=false`로 남긴다. 인프라 오류와 중단은 `evaluator_incomplete`다.

원인의 입력은 네이티브 발생 **전** World Frame과 시뮬레이션 시각으로 제한한다. 최초 관측 시각은 별도 정보다. 발생 시각 결측, 같은 프레임의 적용 명령이 여럿인 경우, Ego subject 불일치, 적용 참조 결측에는 이유를 남긴다. Prediction은 실제 적용 Control의 ID로 조회하고 모델 생성, 제어 생성, 적용 순서를 monotonic 시계로 대조한다. 합성 충돌 예제에서 충돌 프레임은 103, 최초 관측은 105다. 102에 적용한 Prediction은 101에서 생성됐으므로 102의 최신 출력을 사용하지 않는다. 103–105의 감속은 원인 입력에서 제외된다.

기록한 측정은 Ego 스냅샷 속도(m/s), 차로의 OpenDRIVE 식별자, 실제 브레이크(0–1), 적용된 Prediction age(µs), Controller가 실제 참조한 속도(m/s), 해당 Prediction의 raw 목표 속도(m/s)다. 각 항목에 원본 상대 파일명과 SHA-256, World Frame, 시뮬레이션·경로 시각, 해당 Actor·Observation·Prediction·Control ID를 보존한다. 같은 World Frame에 생성된 다른 Prediction이 있는 경우 원본 파일과 ID를 실제 적용 기록과 나란히 남겨 참조 혼동의 반증으로 쓸 수 있다.

출력 `phase6-diagnostic-input-trace/cpu-v1`은 평가 전용 CPU 기술 검증이다. 입력 봉인과 분리된 `diagnostics/`에 새 파일로 쓰며 같은 대상은 이미 있으면 거부한다. CARLA 실행 결과는 이 단계의 사건 진단 출력 대상에서 제외한다.

Set A 27529·25975의 보존 봉인은 인프라 오류로 기록됐다. 두 봉인을 원래 SHA-256으로 확인했고, 모두 `evaluator_incomplete`이며 공식 경로 결과·최종 통계·Expert 데이터 적격이 false다.

## §55 계약과 Pilot 대조

§55의 원문 필드명 13개, 판정 어휘 네 가지 및 근거 수준이 확보되면 별도 규칙 결과 레코드와 계약 시험을 추가한다. 지금 산출된 CPU 입력 trace는 해당 계약 시험의 재현 자료다. 규칙 결과에 적용할 경험적 임계값은 현재 단계에서 도입하지 않았다.

| 후보 | 이후 대조할 관측 및 반증 |
| --- | --- |
| 인지 | 사건 Actor의 접촉 전 실제 카메라 가시성, 가림, 실제 모델 입력과 sensor age. 공식 Aux 설정·반환 여부를 대조한다. 실제 반환하지 않은 출력은 결측으로 남긴다. |
| 공간·시간 | 적용된 Planning의 원본 Observation·Prediction 시각, Ego pose·축·변환, Actor 형상·시각과 경로 상충을 대조한다. 축·변환이 없으면 model-ego 평면 값을 World 좌표와 합치지 않는다. |
| 속도 | 접촉 전 속도와 적용 참조를 사건 조건의 진행 요구, 제동·통과 가능 구간과 대조한다. 접촉 후 감속은 원인 입력에서 제외한다. |
| 제어 | 같은 시각 여러 호출·누락의 여부, 실제 적용 명령과 원래 참조, 차량 반응의 시계·물리 조건을 대조한다. |
| Navigation | 당시 활성 명령·경로 구간, 요구 행동과 선택 경로를 고정 지도·경로 원문에서 대조한다. 계획 출력이나 Scenario 이름만으로 Navigation 오류를 확정할 근거는 부족하다. |

## 재현

```bash
project="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
cd "$project/CARLA/runs/phase6-w1/worktree"
proof="$PWD/CARLA/runs/phase6-diagnostic-foundation-proof"
test "$(realpath -m "$proof/tmp")" = "$proof/tmp"
test "$(realpath -m "$proof/cache")" = "$proof/cache"
install -d -m 700 "$proof/tmp" "$proof/cache"
export TMPDIR="$proof/tmp" XDG_CACHE_HOME="$proof/cache" CUDA_VISIBLE_DEVICES="" PYTHONDONTWRITEBYTECODE=1
"$project/TFv6/.venv/bin/python" -B -m unittest discover -s CARLA/tests -p test_phase6_diagnostic_inputs.py -v
"$project/TFv6/.venv/bin/python" -B CARLA/tools/phase6_diagnostic_inputs.py \
  --project "$project" --bundle "$bundle" --manifest-sha256 "$seal" \
  --allow-fixture --event-id off:cpu-collision --world-frame 102 --output-dir "$proof/diagnostics"
```
