# Phase 6 Stage 3 정차 및 트리거 CPU 검증

EDFW-P6-W3-SIM-TRIGGER-SYNTH-COVERAGE / P6-SIM-004·005·006. 기준 커밋은 멀티카메라 'a669be49d53a535913431020c62f9d2d333f403b'다. CPU 회귀 53개의 Export 기준 '0775cfc3edc5b6aa75593599bd1e5e73f17abd7e'와 영상 계층 기준의 62개 검증을 유지한다.

## 오프라인 판정 범위

'phase6_stop_review.py'는 Stage 3 오프라인 시험에서 같은 시각의 Ego 이동 상태, 경로 진행이 필요한지, 적용되는 신호·보행자 규칙, 통과 경로의 여유와 각 근거를 받아 검토한다. 진행이 필요한 동안 신호가 대기를 요구하거나 보행자 충돌 가능성 때문에 양보해야 하거나 경로가 막혔다는 근거가 있으면 정상 대기로 기록한다. 진행 허용과 통로가 모두 확인된 정차가 설정된 시험 시간 동안 연속 유지되면 후보를 만든다. 근거 없음, 진행 비대상, 정상 대기는 각각 'unknown', 'not_applicable', 'justified_wait'로 유지한다.

'hold'와 'pass'는 해당 Ego 예정 경로를 지배하는 규칙에 대한 관측이다. 신호등의 raw 색 또는 보행자 검출 유무만으로 만들 수 없다. 관측이 끊기거나 통과 근거가 사라지면 연속 구간을 닫고, 다음 검증된 구간부터 새 후보를 만든다. 후보 시작, 검출, 마지막으로 조건을 확인한 시각, 종료를 따로 저장한다. 종료 전에 네이티브 'VEHICLE_BLOCKED'가 생성됐다면 'criterion_subject_id'와 그 사건의 실제 발생·최초 관측 시각을 대조해 후보와 연결한다. 관측된 후보 검출 이후의 지원 구간에 발생 시각이 들어와야 연결된다. 기존 공식 이벤트의 행이나 시각은 그대로 보존한다. 경로 종료에서 별도 공식 사건이 없으면 후보와 증거만 남는다.

CPU fixture가 넘기는 지속 조건은 2초이며 관측 간격은 250 ms다. 이 값은 Stage 3 실험 입력이다. 라이브 TTC 진입·해제·지속·복구와 공식 'AgentBlockedTest' 설정을 변경하지 않았다. 고정 LEAD 원본은 'ActorBlockedTest'의 'min_speed=0.1 m/s', 'max_time=60.0 s'를 사용하고, BlackBoard의 활성 상태를 적용한다. 공식 행에 기록된 발생과 처음 관측한 시각을 재사용한다. 오프라인 후보를 공식 실패와 동일시하거나, 현재 영상·관측 Export에 없는 신호 및 양보 근거를 추정해 채울 수 없다.

## §40 항목과 assert

| §40 조건 | 추가 CPU 테스트 함수와 확인 내용 |
| --- | --- |
| 장시간 정차·지연 공식 Blocked | 'test_sustained_stop_and_delayed_blocked_keep_distinct_clocks_and_windows'. 시작 10.0초, 후보 12.0초, 공식 발생 70.25초, 최초 관측 71.0초를 구분한다. 후보의 2.0–17.0초 요청은 60프레임 완전, 공식 이벤트의 61.0–76.0초 요청은 71.5초에서 잘리고 실제 발생 프레임을 담는다. |
| 장시간 정차·공식 사건 없이 종료 | 'test_sustained_stop_at_route_end_has_partial_clip_and_no_official_failure'. 후보를 종료하고 실제 4.0–16.0초만 보존한다. 공식 행과 즉시 실패 trigger는 비어 있다. |
| 정상 신호 대기 후 통과 가능 정차 | 'test_signal_wait_does_not_start_clock_until_proceed_and_clear'. 지배 신호의 대기와 통과 허용 후에도 경로가 막힌 구간에서 후보가 없다. 진행 허용·clear가 확인된 4.0초부터 2.0초 연속된 후 후보가 나온다. |
| 정상 보행자 양보 후 통과 가능 정차 | 'test_yield_to_pedestrian_until_continuous_verified_safe_passage'. 양보 중 후보가 없다. 통과 가능 관측 중 UNKNOWN이 들어오면 지속 시간이 초기화되고 새로 검증한 프레임부터 진행한다. |
| 정적 충돌·동적 충돌과 TTC 분리 | 'test_static_and_dynamic_collision_share_authoritative_trigger_but_not_precontact_ttc'. 정적 물체에 현 종방향 차량 TTC 근거가 없다. 같은 차로의 움직이는 차량은 충돌 전 8/9초의 TTC를 계산한다. 겹친 순간의 TTC는 미확인이다. 두 공식 충돌은 동일 tick에 Level A로 한 번씩 기록한다. |
| 같은 Actor의 연속·해소·재발화 | 'test_same_actor_ttc_merges_transient_recovery_and_retriggers_after_confirmed_recovery'. 짧은 해소 관측 뒤에는 기존 ID를 유지하고 실제 복구가 확인된 뒤 새 후보 ID가 생긴다. 'test_late_official_uses_occurrence_to_link_earlier_episode_after_reflare'는 두 번째 정차 중 지연 관측된 사건을 원래 episode에 연결한다. |
| 즉시 공식 실패, finalize, 누락 프레임 | 'test_immediate_collision_finalize_keeps_available_preframes_and_reports_gap_and_post'. 즉시 공식 이벤트의 해당 프레임과 이용 가능한 pre를 보존하고, 빠진 pre 프레임과 종료로 인한 post 부족을 함께 표시한다. |
| 권한·정차·원본 시계·근거 누락 | 'test_unproven_permission_motion_and_official_occurrence_stay_unknown'과 'test_stop_review_splits_on_gap_and_cannot_link_unobserved_occurrence'. 출처 없는 허용, 알려지지 않은 움직임, 네이티브 발생 시각 또는 subject 누락에서 억지 연결이 없다. 관측 공백에서 후보가 갈라지며 후보 검출보다 이른 공식 발생은 연결되지 않는다. |

기존 'test_immediate_official_and_no_ttc_when_waiting_or_missing'은 네이티브 동일 ID의 재기록을 억제하고 같은 ID에 다른 Actor가 오면 거부한다. 'test_full_windows_and_overlapping_actors'와 'test_final_flush_retains_actor_specific_evidence_and_original_ids'는 겹치는 Actor별 클립과 flush의 식별자를 검사한다. 'test_caps_and_partial_preserve_candidates', 'test_writer_failure_and_clock_validation', 'test_sparse_actual_pts_skips_dropped_frames_and_records_missing_control', 'test_unfinished_overview_seals_verified_prefix_without_claiming_video', 'test_mux_failure_keeps_incremental_raw_and_partial_metadata'는 기존 제한, 누락, 시간 정합과 실패 후 보존에 대응한다.

## 재현과 실제 CARLA 폐루프 확인 조건

```bash
runtime="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
cd "$runtime/CARLA/runs/phase6-w1/worktree"
proof="$PWD/CARLA/runs/phase6-trigger-coverage-proof"
test "$(realpath -m "$proof/tmp")" = "$proof/tmp"
test "$(realpath -m "$proof/cache")" = "$proof/cache"
install -d -m 700 "$proof/tmp" "$proof/cache"
export TMPDIR="$proof/tmp" XDG_CACHE_HOME="$proof/cache" CUDA_VISIBLE_DEVICES="" PYTHONDONTWRITEBYTECODE=1
"$runtime/TFv6/.venv/bin/python" -B -m unittest discover -s CARLA/tests -p test_phase6_trigger_coverage.py -v
"$runtime/TFv6/.venv/bin/python" -B -m unittest discover -s CARLA/tests -v
```

CARLA Pilot에서 Ego 정차와 진행 요구의 실제 증거, 해당 신호 지배 차로·현시, 실제 횡단 구역의 점유 및 안전하게 통과할 수 있는 조건을 같은 World Frame에 확인해야 한다. 공식 criterion의 활성 BlackBoard, Ego subject, 발생과 최초 관측 시각 및 누락 클립을 대조한다. 조건별 실제 양성·거짓양성 및 원인·양보 판정은 연구자 검수가 필요하다. 이 단계에서 라이브 trigger, 캡처 스키마, 통계 적격, 평가기, 모델, Controller 및 공식 점수는 그대로다.
