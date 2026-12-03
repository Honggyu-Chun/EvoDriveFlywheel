# EvoDriveFlywheel Phase 1~6 리뷰 요약 (GPT 협업용)

- 작성: 2026-12-02 KST, 독립 리뷰어 Claude Code
- 리뷰 방식: 정적 코드·설정·문서 리뷰. 테스트, CARLA, 학습은 실행하지 않았다.
- 상세 근거 원문: [`PHASE1_6_INDEPENDENT_REVIEW.md`](PHASE1_6_INDEPENDENT_REVIEW.md). 파일:행 근거, 수식, 표가 모두 그 문서에 있다.
- 기준 Commit
  - `main` = `976e4dea753a204961b6a0d87fb6733c7ca5883e` (Phase 1~5.1)
  - `phase5-2-training-infrastructure` = `c2b98d1e778ed887804c55c34ebc8917ddec5c76`
  - `phase6-pre-review` = `10c2bbdd36473bcd958192c56b5074d64e7bb403`
- 제외 범위: `DAgger/`, `Expert/`, `Scenario_randomizer/`

## 이 문서를 읽는 AI에게

이 문서는 다른 AI 리뷰어(GPT 등)가 이 저장소를 처음 보더라도 리뷰 결론과 근거 위치를 바로 이해하고, 반박하거나 보완할 수 있도록 정리한 것이다.

- 근거 수준 표기
  - `[CODE]`: 코드에서 확인
  - `[CONFIG]`: 설정에서 확인
  - `[DOC-RUN]`: 저장소의 실행 보고서·결과 JSON에 적힌 결과. 서버 원본은 보지 않았다
  - `[INFER]`: 확인된 사실에서 끌어낸 해석
  - `[UNVERIFIED]`: 확인하지 못함
- 심각도: P0(결과 신뢰성 훼손·누출), P1(Phase 7 전 해결), P2(효율·검수 부담), P3(정리)
- 이 리뷰가 **보지 못한 것**: 서버 원본 데이터, 영상, 실행 로그, LEAD 공식 소스(`TFv6/lead/`는 Git 제외). SIM 코드는 Linux 전용이라 테스트를 돌리지 못했다.
- 아래 "검토 요청" 절에 GPT에게 특히 확인받고 싶은 질문을 적었다.

## 1. 프로젝트 한 줄 설명

CARLA 0.9.16에서 고정된 camera-only E2E 모델(LEAD TFv6 Vision-only ResNet34, Seed 0)을 돌린다. 실패 장면을 탐지·분석한 뒤, 실패와 관련된 Expert(PDM-Lite) 데이터를 모아 Fine-tuning으로 모델을 개선하는 Data Flywheel 연구다.

- Phase 1: 환경 고정 (LEAD `3764f796` = v1.5.1, py123d `4d20a6cf`, Torch 2.8.0+cu128, Lightning 2.6.1)
- Phase 2: 공식 체크포인트 추론 재현
- Phase 3: 공식 평가기로 폐루프 주행
- Phase 4: 공식 데이터로 Fine-tuning 경로 확인
- Phase 5: Expert 데이터 수집, 품질 판정, Taxonomy, Dashboard 검수, 발행. 5.2는 8-GPU Slurm 학습
- Phase 6: Bench2Drive Dev10 평가에서 실패 탐지(Level A/B/C), 증거 클립, 자동 진단
- Phase 7(예정): 실패 기반 데이터로 실제 개선 실험

## 2. 총평

**연구용 인프라는 잘 만들었다. 그러나 "데이터를 넣으면 모델이 좋아진다"를 증명할 실험 기반은 아직 없다.** P0로 확정할 버그는 없다.

잘된 점
- 공식 LEAD, 공식 평가기, 공식 Controller, 공식 Arrow 로더를 그대로 사용한다. 임의 변경으로 결과가 달라졌다는 의심을 받을 여지가 적다. `[CODE]`
- 체크포인트 SHA, Runner 봉인, 정책 해시 기반 재검증, 발행 Version과 Manifest SHA로 재현성을 관리한다. `[CODE]`
- DDP 1·2·4·8 GPU와 Resume이 동작한다(Resume 오차 약 1.8e-6). `[DOC-RUN]`

## 3. 핵심 문제 (P1, Phase 7 전 해결 권장)

| ID | 문제 | 근거 위치 | 왜 중요한가 | 최소 조치 |
|---|---|---|---|---|
| I-05 | **Fine-tuning이 성능을 떨어뜨린다.** Phase 4 Validation loss 0.0933에서 0.1116으로 상승. Phase 5.1 학습본의 27529 완주율 100%에서 28.67%로 하락 `[DOC-RUN]` | `docs/16`, `docs/23`, `TFv6/tools/train_phase4.py` | 데이터 효과와 "학습 자체로 인한 저하"를 구분할 수 없다 | 공식 데이터만으로 같은 레시피 Fine-tune(C0) 후 원본과 동등한지 확인. global batch 1~3(공식 64), BN train 모드 여부 확인 `[UNVERIFIED]` |
| I-06 | **평가 표본이 너무 작다.** Dev10 유효 9 Route, 실패 2건. 같은 Route를 반복해도 교통 흐름이 달라진다 `[DOC-RUN]` | `docs/PHASE6_CLOSEOUT.md`, Phase 3 문서 | Route 1~2개 변화가 모델 효과인지 잡음인지 알 수 없다 | 원본 모델로 Dev10 Route마다 3~5회 반복하여 분산 측정 |
| I-04 | **평가 경로와 학습 데이터의 도로 구간 중복을 검사하지 않는다.** split 그룹이 Route 기하 해시뿐이다 `[CODE]` | `Data/quality.py:73-84` | Phase 7에서 Dev10 근처 데이터를 학습하면 일반화가 아니라 암기다. **이 경우 P0로 격상** | Dev10의 (town, road_id, lane_id) 금지 목록과 독립 Holdout Route 지정 |
| I-03 | **긴급차 양보 위반이 FAIL이 아니라 REVIEW다.** `yield_emergency_vehicle_infractions`가 HARD 집합에 없다 `[CODE]` | `Data/expert.py:6-17, 244-278`, `Data/store.py:168-173` | Phase 6에서 실패로 센 행동(25378)이 Expert 정답으로 승인될 수 있다 | HARD에 추가하고 9 Episode 재검사 |
| I-01 | **Level B(TTC 위험 탐지)가 설계상 거의 아무것도 보지 못한다.** 7,522 Actor-tick 중 적용 가능 0건. 활성 Scenario Actor, 차량, 비교차로, 같은 lane section, 접근 중인 경우만 본다 `[CODE]` | `CARLA/tools/probe/phase6_hooks.py:416`, `phase6_live.py:608-742` | 실제 실패 두 건(후방 긴급차, 차량 충돌)은 정의상 탐지 불가. "무경보 = 안전"으로 오해할 수 있다 | 범위 확장 또는 이름을 "활성 Scenario 동일 차로 전방 TTC"로 축소 명시 |
| I-02 | `TTC=None`의 서로 다른 사유(접근 안 함, 겹침, 결측)가 하나로 합쳐진다 `[CODE]` | `phase6_evidence.py:436` | 회복(hysteresis leave) 경로가 쓰이지 않고 근거 결측률이 과대 집계된다 | 사유별 분리, NOT_CLOSING은 recovery 처리 |

## 4. REVIEW 과다의 원인 (P2)

Phase 5.1 재검사 결과는 1,951 View 중 PASS 1,232, REVIEW 631, 제외 88이다. REVIEW가 많은 이유는 안전 기준이 엄격해서가 아니라 판정 단위와 의미가 섞여서다. `[CODE][DOC-RUN]`

- I-08: 공식 `min_speed_infractions`가 하나라도 있으면 Episode 전체가 REVIEW가 된다(`Data/expert.py:251-266`). 정상 주행에서도 흔히 발생한다.
- I-07: 12초 이상 정차를 적색신호·선행차 대기와 구분하지 않는다(`Data/expert.py:172-185`). `light_hazard`를 기록하지만 판정에는 쓰지 않는다.
- I-09: 같은 정차 사건이 View(Normal/Perturbated)마다 복제된다(`Data/quality.py:317-334`).
- I-10: FAIL Episode의 View REVIEW도 통계에 들어간다(`Data/quality.py:398`). 631개 중 600개가 이 경우다.

권장: 기준을 완화하지 말고 REVIEW 사유를 "정상 행동 / 진짜 위반 / 센서·데이터 문제 / 근거 부족"으로 나눈다. 실제 감소량은 9 Episode 재검사로 측정해야 한다.

## 5. 기타 P2 항목

| ID | 문제 | 위치 |
|---|---|---|
| I-11 | 같은 이름 TTC의 정의가 Phase 5(중심 거리, stopped lead만)와 Phase 6(범퍼 간격)에서 다르다 | `expert.py:138-171`, `phase6_live.py:722-735` |
| I-12 | 같은 필드에 0.1 s 원시값과 0.5 s 창 값이 섞인다 | `quality.py:344-349`, `taxonomy.py:260-276` |
| I-13 | Taxonomy 규칙이 2 s 창, `road_id` 동일 조건, 끝점 속도만 쓴다. 차선 변경·구간 전환이 Unknown으로 빠질 가능성. 사람 정답으로 정확도를 잰 기록이 없다 | `taxonomy.py:92-192` |
| I-14 | Scenario Family 라벨이 Episode의 모든 Scene에 붙는다 | `taxonomy.py:297-302` |
| I-15 | Ring·queue RAM 이중 계산으로 사전 구간 손실 | `phase6_evidence.py:80-87` |
| I-16 | 경보–판독 매칭이 정확한 `actor_id`에만 의존하고, 모호한 사건은 재현율 분모에서 빠진다 | `phase6_trigger_review.py:243-272` |
| I-17 | lane section 경계에서 같은 차로가 끊긴다 | `phase6_live.py:649-654` |
| I-18 | 검증 오버헤드가 과하다(29분 평가에 14시간 이상 추적) | 운영 |

P3: `phase6_tiers.py:657` pre-anchor 불일치, `Data/dashboard.py:524-532` media_status 경합, `phase6_evidence.py:173` 부분 클립 중복, `Data/phase6_ingest.py:21` PROJECT_ROOT 하드코딩, `Data/README.md` 브랜치 간 텍스트 충돌, `rank_fixture`가 합성 Fixture 전용(`Data/phase6_analysis.py:213-245`)이라는 사실의 문서화.

## 6. 연구 타당성 판단

| 질문 | 판단 |
|---|---|
| 지금 답할 수 있는 질문 | 고정 모델의 Dev10 실패가 어떤 공식 이벤트로 나타나고 그 직전 관측·예측·제어가 무엇이었나(사례 기술). Expert 품질 규칙이 어떤 장면을 거르나 |
| 아직 답할 수 없는 질문 | 실패 관련 데이터 추가가 Closed-loop 성능을 올리나. 어떤 데이터가 더 가치 있나. 실패 유형별 빈도 |
| Phase 6의 현재 용도 | Level A(공식 이벤트) 기반 실패 사례 수집·재생 도구로는 쓸 수 있다. 자동 위험 탐지·원인 진단은 아직 아니다. 자동 진단 2건은 연구자 판단과 불일치(오탐 1, 미탐 1) |
| Dev10 충분성 | 회귀 감시용으로는 쓸 수 있으나 효과 추정에는 불충분하다 `[INFER]` |

## 7. 권장 다음 단계

Phase 7 전에 할 일(작은 변경 위주)
1. I-04: Dev10 도로 구간 금지 목록과 독립 Holdout Route 지정
2. I-06: 원본 Seed 0으로 Dev10 3~5회 반복 평가
3. I-05: C0 대조군 Fine-tuning(공식 데이터만), BN 모드 확인, Effective Batch 16 이상
4. I-03: 긴급차 양보를 HARD로, `min_speed`는 정보성으로 분리하고 9 Episode 재검사
5. 연구자의 가설·지표·분석 방법을 1쪽으로 사전 등록

권장 첫 통제 실험(연구자 결정 필요)
- 질문: 같은 양의 무작위 데이터 대신 실패 관련 데이터를 섞으면, 기존 성능을 유지하면서 해당 유형 실패가 줄어드는가?
- C0: 공식 데이터 replay만
- C1: C0 + 무작위 Expert 데이터 N개
- C2: C0 + 실패 관련 Expert 데이터 N개(Dev10 구간 제외)
- 고정: 초기 가중치, step, LR, Effective Batch, Seed 3개
- 평가: Dev10 반복 + 독립 Holdout. Route별 성공률, DS, 실패 유형별 빈도

보류 권장: 자동 진단 규칙 고도화, `rank_fixture` 실데이터화, 영상 Tier 추가 기능, MORAI·VLA 확장.

## 8. GPT에게 검토 요청

1. **I-05 원인 가설.** LEAD v1.5.1 학습 코드에서 Fine-tuning 시 BatchNorm이 train 모드로 running stats를 갱신하는지, batch 1~3에서 성능 저하를 설명할 수 있는지 확인해 줄 수 있는가? (Claude는 LEAD 소스를 보지 못했다.)
2. **I-04 금지 목록의 단위.** (town, road_id, lane_id) 수준이 적절한가, 아니면 junction 포함 반경 기반이 나은가?
3. **I-06 반복 수.** Dev10 Route별 성공률 분산을 추정하려면 3~5회로 충분한가? 검출 가능한 최소 효과 크기 계산 방법 제안.
4. **I-01 Level B.** Phase 7 실패 정의를 Level A 공식 이벤트로 한정하자는 권고에 동의하는가?
5. **REVIEW 사유 축(4절).** 4분류가 검수 부담 감소와 안전성 유지에 충분한가?
6. 이 리뷰가 놓친 P0급 문제가 있는가? 특히 `Data/store.py:311-346`의 학습 적격 조건과 Phase 5.2 Export/Import 경계.
