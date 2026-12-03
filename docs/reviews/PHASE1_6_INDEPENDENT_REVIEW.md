# EvoDriveFlywheel Phase 1~6 독립 연구·코드 리뷰

- 작성: 2026-12-02 17:30 KST, 독립 리뷰어(Claude Code), 정적 리뷰
- 검토 기준 Commit (2026-12-02 17:24 KST `git fetch`로 확인)
  - `main` = `976e4dea753a204961b6a0d87fb6733c7ca5883e` (Phase 1~5.1)
  - `phase5-2-training-infrastructure` = `c2b98d1e778ed887804c55c34ebc8917ddec5c76`
  - `phase6-pre-review` = `10c2bbdd36473bcd958192c56b5074d64e7bb403` (최종 Closeout 포함)
- 범위: GitHub 저장소의 코드·설정·문서·결과 JSON. `DAgger/`, `Expert/`, `Scenario_randomizer/`는 제외.
- 실행하지 않은 것: 테스트, CARLA, 학습. 이 리뷰는 Windows에서 했고 SIM 코드는 Linux 전용(`fcntl`, `/proc`)이다. 서버 원본, 영상, Dataset, 실행 로그, LEAD 공식 소스(`TFv6/lead/`는 Git 제외)는 직접 보지 못했다.

## 근거 수준 표기

| 표기 | 의미 |
|---|---|
| **[CODE]** | 실제 코드에서 확인 |
| **[CONFIG]** | 실제 설정 파일에서 확인 |
| **[DOC-RUN]** | 저장소의 실행 보고서·결과 JSON에 기록된 실제 결과. 원본은 보지 못함 |
| **[TEST]** | 실제 테스트 근거. 이번 리뷰에서는 직접 실행한 테스트가 없음 |
| **[INFER]** | 확인된 사실에서 끌어낸 해석 |
| **[UNVERIFIED]** | 직접 확인하지 못함 |

심각도는 P0(결과 신뢰성 훼손·누출), P1(Phase 7 전 해결), P2(효율·검수 부담·유지보수), P3(후속 정리)를 따른다.

---

## A. Executive Summary

1. **인프라 완성도는 높다. 다만 "모델 개선이 가능하다"는 증거는 아직 없다.**
   - 공식 LEAD v1.5.1 환경 고정, 공식 평가기·Controller 사용, 공식 Arrow 로더 기반 학습, DDP 1·2·4·8 GPU, Resume, Dev10 Runner의 봉인·재현성 관리는 연구에 쓸 수 있는 수준이다. **[CODE][DOC-RUN]**
   - 지금까지의 Fine-tuning 결과는 모두 **성능 저하 방향**이다.
     - Phase 4: 64 step 후 Validation weighted loss가 0.0933에서 0.1116으로 올랐다.
     - Phase 5.1: 학습본의 Town04 `27529` 완주율이 100%에서 28.67%로 떨어졌다. **[DOC-RUN]**
   - 따라서 Phase 7의 첫 과제는 "데이터 선택"이 아니다. **같은 레시피로 학습해도 기존 성능이 유지되는 Fine-tuning 기준선**을 먼저 확보해야 한다.

2. **Phase 6 실패 탐지는 실제로 Level A(공식 이벤트)만 작동한다.**
   - Level B는 7,522 Actor-tick 중 적용 가능 0건이었다. 원인은 데이터 부족이 아니라 **설계상 관측 범위**다.
     - 활성 Scenario Actor만 평가한다.
     - 차량만, 비교차로만, 같은 lane section만, 접근 중인 경우만 본다.
     - 결과적으로 공식 실패 두 건(후방 긴급차 양보, 차량 충돌)은 정의상 Level B가 볼 수 없다. **[CODE]**
   - Level C의 유효 노출은 Scenario별 성공 정의가 연구자 결정으로 남아 있어 분모가 미확정이다. **[DOC-RUN]**

3. **REVIEW 과다는 안전 기준이 엄격해서 생긴 것이 아니다. 판정 단위와 의미가 섞인 문제다.**
   - 공식 `min_speed_infractions` 경고 하나가 Episode 전체를 REVIEW로 만든다.
   - 12초 이상 정차는 적색신호·선행차 대기와 구분하지 않는다.
   - 한 정차 사건이 Anchor×View(Normal/Perturbated) 수만큼 View REVIEW로 복제된다.
   - FAIL Episode의 View REVIEW도 통계에 집계된다(631개 중 600개). **[CODE][DOC-RUN]**

4. **Taxonomy는 정확도가 검증되지 않았다.** 연구 통계나 데이터 선택 기준으로 쓰기 전에 소규모 사람 정답(약 200 Anchor)이 필요하다.
   - 2초 창, `road_id` 동일 조건, 시작·끝 속도 차이만 쓰는 규칙이다.
   - 차선 변경·도로 구간 전환·중간 정지를 체계적으로 Unknown 또는 Cruising으로 보낼 가능성이 크다.
   - 사람 정답 기반 정확도 측정 기록은 없다. **[CODE][INFER]**

5. **Phase 7을 바로 시작할 수는 없다. 다만 시작 조건은 명확하고 작다.**
   - 평가·학습 데이터의 도로 구간 중복 검사
   - 반복 평가로 측정 잡음 추정
   - 성능을 유지하는 Fine-tuning 대조군
   - 연구자의 가설·지표 사전 등록

   새 대규모 시스템은 필요 없다.

---

## B. Phase별 구현 현황

| Phase | 목표 | 실제 완료 | 검증 근거 | 미검증 | 다음 Phase와의 관계 |
|---|---|---|---|---|---|
| 1 환경 | 공식 LEAD·py123d 고정, 독립 환경 | LEAD `main` `3764f796`(v1.5.1 태그와 동일), py123d `4d20a6cf`, CPython 3.10.22, Torch 2.8.0+cu128, Lightning 2.6.1, PyArrow 25.0.1, 패키지 283개 lock | `TFv6/README.md`, `TFv6/requirements.lock` **[CONFIG]**, 재설치 일치 **[DOC-RUN]** | `torch.compile`, 3-GPU 서버 환경 일치(5.2에서 "실측 보류") | 모든 Phase의 기반 |
| 2 TFv6 | 공식 Vision-only ResNet34 Seed 0 추론 재현 | strict load 771 key, 공식 로그 추론, label·loss 계산, BF16 p99 14.36 ms | `docs/07`, `08` **[DOC-RUN]** | LEAD 내부 구조 서술은 문서만 확인(소스 미확인) | Phase 3 입력 |
| 3 폐루프 | 공식 평가기로 CARLA 0.9.16 주행 | `python -m lead --bench2drive` 공식 경로. Route 조향 + Target Speed(정지 bin >0.9이면 0). Numba 2스레드로 fresh plan 1.68에서 5.85 Hz | `docs/12`, `13` **[DOC-RUN]**, `run_carla_baseline.py` **[CODE]** | 두 회귀 경로(27529, 25975) 100점은 전체 Bench2Drive 성능의 근거가 아님 | Phase 6 Runner로 확장 |
| 4 학습 | 공식 데이터로 Fine-tuning 경로 확인 | AdamW LR 1e-5, BF16, batch 1(DDP 3), 64 step, train/val log 분리 assert, 555 텐서 변경, strict reload | `docs/16`, `phase4/results.json` **[DOC-RUN]**, `train_phase4.py:639-660` **[CODE]** | 성능 개선 아님. Validation 악화 | 5.2 학습 인프라 |
| 5 Expert 데이터 | PDM-Lite 수집, 품질, Taxonomy, 승인, 발행 | 4개 Validator, View 단위 sample 검사, SQLite audit, 정책 해시 기반 재검증, 정확한 Scene/View 학습 | `Data/*.py` **[CODE]**, `docs/22`, `23` **[DOC-RUN]** | Taxonomy 정확도, 3-GPU 실제 발행본의 왕복 | Phase 7 데이터 공급원 |
| 5.1 정제 | 품질 정책 재정의 | 9 Episode, 1,951 View 재검사: PASS 1,232, REVIEW 631, 구조적 제외 88 | `docs/23` **[DOC-RUN]** | 정책 임계값의 근거(초기 휴리스틱으로 명시) | REVIEW 부담의 원인 |
| 5.1.1 Dashboard | 사건 기반 검수 | 경고를 시간 중첩 기준으로 Event로 묶음, 클립 승인·거절, 미확인 근거가 있으면 승인 차단 | `research_review.py:104-224` **[CODE]** | 수만 Scene 규모 사용성 | 데이터 승인 |
| 5.2 다중 서버 | 8-GPU Slurm 학습, Export/Import | 1·2·4·8 GPU, typed GRES와 cgroup UUID 검사, Effective Batch 16 고정 시 step 목록 일치, Resume 오차 ≈1.8e-6 | `docs/27`, `28` **[DOC-RUN]** | **실제 3-GPU 기준 서버의 발행본 왕복(H 단계 차단)**, 5.2 체크포인트 CARLA 평가 | Phase 7 학습 실행 |
| 6 실패 분석 | Dev10 실패 탐지·증거·진단 | 10 Attempt(유효 9, 성공 7, 실패 2, 평균 DS 92.22), Level A 공식 실패 2/2 연결, 영상 PTS–Frame–적용 Control 대조, 독립 판독 10건 | `docs/PHASE6_CLOSEOUT.md` **[DOC-RUN]**, `phase6_*.py` **[CODE]** | Level B 양성 0, Level C 분모 미확정, LEAD 검색은 합성 Fixture 전용 | Phase 7 실패 정의 |

**브랜치 통합** **[CODE]**
- `phase5-2`와 `phase6`는 둘 다 `main`(`976e4dea`)에서 갈라졌다.
- `git merge-tree` 결과 텍스트 충돌은 `Data/README.md` 하나다.
- `phase5-2`가 수정한 `Data/train.py`, `samples.py`, `store.py`, `TFv6/tools/train_phase4.py`는 `phase6`가 건드리지 않는다.
- Closeout에는 결합본 시험(SIM 232, DATA 199/209)이 통과로 기록되어 있다 **[DOC-RUN]**. 남은 위험은 텍스트 충돌이 아니라 Phase 5.2의 실제 3-GPU 발행 경계가 미검증이라는 점이다.

---

## C. System Architecture (코드 기준)

```mermaid
flowchart LR
  subgraph PC[E2E PC · RTX 4080S · CARLA 0.9.16]
    R[Bench2Drive Route XML] --> EV[공식 LEAD evaluator<br/>python -m lead --bench2drive]
    EV --> AG[TFv6 Agent<br/>6 cam + 공식 LiDAR 전처리]
    AG --> CT[공식 Controller<br/>Route 조향 · Target Speed]
    EV -.sitecustomize.-> P6[phase6_hooks<br/>Level A/B/C · Ring Buffer · 영상 Tier]
    PD[PDM-Lite Expert<br/>Data/collect.py + probe/expert_events.py] --> RAW[(Arrow raw + events.jsonl)]
  end
  subgraph D3[3-GPU 기준 서버]
    RAW --> Q[quality.py<br/>integrity · scenario · expert · taxonomy]
    Q --> ST[(store.py SQLite audit)]
    ST --> DB[Dashboard<br/>research_review / review_media]
    DB --> PUB[publication · Dataset Version]
    P6 --> IN[phase6_ingest · 독립 판독 원장]
  end
  subgraph D8[8-GPU 서버 · Slurm]
    PUB -- deploy.py Export/Import · 미검증 --> TR[main_training.py<br/>DDP 1·2·4·8]
    LEAD[(공식 LEAD Arrow)] --> TR
    TR --> CK[model_final.pth]
  end
  CK -- sha256 대조 후 수동 전송 --> AG
```

---

## D. Quality & Taxonomy Review

### D-1. 판정 계층과 실제 조건 **[CODE]**

| 판정 | 위치 | 조건 | 결과 |
|---|---|---|---|
| `integrity.timing` | `quality.py:96-128` | 20 Hz 연속 tick, `expert_step` 일치, Δt=0.05±1e-4 | 위반 시 Episode **FAIL** |
| `integrity.normal` | `quality.py:130-154` | Normal Arrow 계약 | 위반 시 Episode **FAIL** |
| `scenario.observed` | `scenario.py:189-292` | 지도·날씨 일치, 설정 Scenario의 트리거 | 트리거가 없으면 FAIL, 해결 근거가 없으면 NOT TESTED |
| `expert.official` | `expert.py:244-278` | HARD 10종 중 하나라도 있거나, 완주율 ≠100이거나, status ∉ {Perfect, Completed} | 해당하면 **FAIL**. **그 외 공식 항목이 0이 아니면 REVIEW** |
| `expert.motion` | `quality.py:180-200` | 임계값 초과 구간이 하나라도 있으면 | Episode **REVIEW** |
| `integrity.anchor` | `quality.py:239-248` | 6 카메라 정렬 | View FAIL |
| `training.sample` | `quality.py:249-304` | 공식 SceneLoader·TransfuserDataset sample. 미래 2초가 로그 끝을 넘으면 | 실패 시 View FAIL, 미래 부족은 NOT TESTED(구조적 제외) |
| `integrity.image` | `quality.py:305-316` | 영상·가시성 불일치 경고 | View REVIEW |
| `expert.motion_interval` | `quality.py:317-334` | Anchor가 경고 구간 ±125 ms 안에 있으면 | **각 View마다** REVIEW |
| 학습 적격 | `store.py:311-346` | Episode ∈ {PASS, REVIEW} 이고 View ∈ {PASS, REVIEW}, 미제외, 승인됨, 해시 최신 | eligible |

정책 파일에는 `"basis": "Initial research triage thresholds, not safety acceptance limits"`라고 적혀 있다(`policy.json:5`). **모든 물리 임계값은 문헌 기반이 아닌 프로젝트 초기 휴리스틱이다.** **[CONFIG]**

### D-2. 물리량의 실제 수식 **[CODE]**

| 지표 | Phase 5 품질 (`expert.py:20-241`) | Phase 5 Taxonomy (`taxonomy.py:247-292`) | Phase 6 Level B (`phase6_live.py:608-742`) |
|---|---|---|---|
| Speed | ‖v_xy‖ (CARLA world velocity) | 동일 | 전방축 투영 속도 |
| Accel | 0.5 s 중앙창 `(|v|(t+0.25)-|v|(t-0.25))/Δt`, 실제 world_seconds 사용 | 0.1 s 중앙차분 `(|v|(t+0.05)-|v|(t-0.05))/0.1`, **고정 시각** | – |
| Jerk | 0.5 s 창 accel의 다시 0.5 s 차분(유효 지지 약 1 s) | 2차 차분 `/0.0025`(평활화 없음, 잡음 매우 큼) | – |
| Lat. accel | Δv/Δt · 좌측 법선(절댓값만 사용) | 0.1 s 동일식 | – |
| Clearance | 같은 높이의 2D footprint 거리, 추적 객체 | – | – |
| TTC | **중심 간 거리** / 접근속도, 접근속도 >0.5에서만 | 동일 | **차체 외곽 gap**(bumper) / closing, closing>0 & ego>0.5 |
| Headway | 중심 거리 / ego 속도 | 동일 | – |
| 대상 Actor | `stopped_leads` = **ScenarioRunner 노드의 `evo_stopped_ids`**(사실상 HardBreakRoute 선행차) 중 같은 `(road_id, lane_id)` | 동일 | **활성 Scenario Actor** 중 차량, 비교차로, 같은 lane section, heading ≥0.9 |
| Stop | 0.25 m/s 미만 연속 >12 s | 창 내 최대 속도 ≤0.25 | – |
| Tracking err | Expert `distance_ego_to_route` >3 m | 동일 값 기록 | – |

정리하면 다음과 같다.
- 같은 이름의 TTC가 Phase 5와 Phase 6에서 정의가 다르다. Phase 5는 중심 거리라 차 길이의 절반씩(≈4~5 m)만큼 TTC를 **과대평가**한다.
- 두 Phase 모두 **배경 교통을 보지 않는다.**
- Phase 5 TTC·Headway는 일반 지표가 아니라 사실상 HardBreakRoute 전용 지표다. **[CODE]** (`Data/probe/expert_events.py:115-130`)

### D-3. REVIEW 과다의 원인 (집중 검토 질문 1~8)

| 질문 | 답 | 근거 |
|---|---|---|
| 1. REVIEW와 FAIL의 결정 조건 | D-1 표 참조. 공식 HARD 위반, 완주율 미달, 원본 계약 위반은 FAIL. 나머지 공식 비0 항목과 휴리스틱 임계값 초과는 REVIEW | **[CODE]** `expert.py:259-266` |
| 2. 공식 저속 경고 → Episode REVIEW가 타당한가 | **타당하지 않다.** `min_speed_infractions`는 HARD 집합에 없어서 0이 아니면 Episode가 REVIEW가 된다. Phase 3 문서에 따르면 이 평가기는 이 항목을 감점에 쓰지 않는다. Phase 3의 정상 100점 주행에서도 19건이 나왔다. 사실상 거의 모든 Episode가 REVIEW가 된다 | **[CODE]** `expert.py:251-266`, **[DOC-RUN]** `docs/13` |
| 3. 적색신호 대기와 비정상 정차의 구분 | **구분하지 않는다.** `stopped_seconds`는 속도만 본다. `light_hazard`는 경고 행에 맥락으로만 기록되고 판정에는 쓰이지 않는다 | **[CODE]** `expert.py:172-185` |
| 4. Expert 품질과 학습 가능성의 분리 | 부분적으로만 분리된다. View 단위 `training.sample`(학습 가능성)과 Episode 단위 `expert.*`(Expert 행동 품질)는 별도 rule이다. 하지만 최종 적격은 둘을 AND로 묶고, REVIEW 사유를 "안전 위반·정상 대기·근거 부족"으로 나누지 않는다 | **[CODE]** `store.py:319-327` |
| 5. PASS View가 상위 Episode 때문에 제외되는 규칙 | Episode FAIL → 모든 View 차단. 이것은 **타당하다**(실패 Episode는 Expert 행동 자체를 신뢰할 수 없음). 문제는 Episode REVIEW다. 저속 경고 하나 때문에 모든 View가 Episode 승인을 기다리게 된다 | **[CODE]** `store.py:328-331` |
| 6. 실제로 검수해야 할 Event 수 | 코드상 Event는 시간이 겹치는 경고의 Cluster다(`research_review.py:122-131`). 그러나 View 단위 경고는 Normal/Perturbated 별도 키로 병합된다(`key`에 `view` 포함). 같은 사건이 View별로 2개 경고가 된 뒤 Cluster에서 다시 합쳐진다. 실제 Event 수는 저장소에 숫자로 기록되지 않았다 | **[CODE]**, 수치는 **[UNVERIFIED]** |
| 7. FAIL Episode가 검수 대기·통계를 부풀리는가 | **그렇다.** `quality.py:398`의 `counts`는 Episode 상태와 무관하게 View 상태를 센다. 그래서 "REVIEW 631" 중 600개가 이미 FAIL로 차단된 Town02 Episode다. 승인 경로에서는 차단되지만(`research_review.py:211`), 통계와 Event 목록에는 남는다 | **[CODE][DOC-RUN]** |
| 8. 더 효율적인 검수 단위 | 아래 D-4 | |

### D-4. REVIEW 부담 감소안 (안전 기준을 완화하지 않는 최소 변경)

핵심은 경고를 다음 다섯 가지 **사유 축**으로 나누는 것이다. 지금은 모든 경고가 "REVIEW" 하나로 합쳐진다.

| 사유 축 | 예 | 처리 |
|---|---|---|
| `SAFETY_VIOLATION` | 공식 HARD 위반, 충돌, `yield_emergency_vehicle` | FAIL(승인 불가) |
| `EXPECTED_BEHAVIOR` | 적색신호(`light_hazard`)·정지선·선행차 정차(`vehicle_affecting_id`)가 원인인 정차, 공식 `min_speed` | **자동 PASS + 태그**. 검수 대기에 넣지 않음 |
| `SENSOR_DEFECT` | `integrity.image`, Frame 불일치 | View FAIL 또는 REVIEW. View 단위 유지 |
| `UNEXPLAINED_ANOMALY` | 원인 Actor·신호 없이 12 s 넘게 정차, 임계값 초과 동역학 | REVIEW. **Episode당 시간 Cluster 1건으로만** |
| `INSUFFICIENT_EVIDENCE` | 해결 근거 없음(NOT TESTED) | 통계에서 분리하여 표시 |

최소 코드 변경은 다음과 같다.
1. `expert.inspect`의 `warnings`에서 `min_speed_infractions`를 정보성으로 분리하고, `yield_emergency_vehicle_infractions`를 HARD로 옮긴다.
2. `stopped_seconds`의 `flag` 조건에 "`light_hazard` 또는 `vehicle_affecting_id` 또는 `speed_reduced_by_obj_id`가 있는 tick은 원인 있는 정차"를 추가한다. 별도 지표로 기록하되 REVIEW를 올리지 않는다.
3. `expert.motion_interval`을 View rule에서 Anchor rule로 한 번만 붙인다(Normal/Perturbated 공유).
4. 통계와 Event 목록에서 `episode_status == FAIL`인 보고서의 View REVIEW를 "차단됨"으로 따로 센다.

이 네 가지만으로 Town02 600개, 그리고 저속 경고로 생긴 Episode REVIEW 대부분이 검수 대기에서 빠질 것으로 **추정한다** **[INFER]**. 실제 감소량은 같은 9 Episode를 재검사하여 전후 Event 수로 확인한다.

### D-5. Taxonomy 규칙 전체 표 **[CODE]** (`taxonomy.py:92-192`, `policy.json:30-37`)

창: surrounding = Anchor ±1 s(`window_us=1,000,000`, 총 2 s), future = Anchor부터 +2 s. 평가 순서는 위에서 아래이며, 처음 맞는 조건이 채택된다.

| 순서 | Lateral 라벨 | 조건 |
|---|---|---|
| 0 | Reverse | 창 내 전방 속도 중앙값 < -0.25 |
| 1 | Stationary | 창 내 최대 속도 ≤0.25 |
| 2 | Left/Right Turn | 창 안 어느 tick이든 `is_junction` ∧ 경로길이 ≥3 m ∧ \|Δyaw\| ≥20°. yaw>0이면 Right(CARLA 좌수계에서 맞음) |
| 3 | Lane Change L/R | 비교차로 ∧ 시작·끝 `road_id` 같음 ∧ `lane_id` 다름·같은 부호 ∧ 횡이동이 차로폭의 0.65~1.6배 ∧ \|Δyaw\|<20° ∧ 끝 lane이 3 tick 이상 ∧ 지도상 인접·유지 확인. 하나라도 실패하면 Unknown |
| 4 | Curve Following | 경로길이 ≥3 m ∧ \|Δyaw\| ≥5° |
| 5 | Straight | (`road_id` 같음 ∨ 교차로) ∧ \|Δyaw\|<5° ∧ 횡이동 <0.8 m |
| 6 | Unknown / Ambiguous | 그 밖 |
| 후처리 | Lane Return | Anchor에서 `changed_route=False`, 정확히 Anchor-1 s에서 True, Lane Change로 분류된 경우 |

| Longitudinal 라벨 | 조건 |
|---|---|
| Reverse / Stopped | 위와 동일 |
| Restarting | 시작 속도 ≤0.25 ∧ (끝-시작) >0.5 |
| Accelerating / Decelerating | (끝-시작) >0.5 / < -0.5 |
| Cruising | 그 밖 |

| Scenario·Interaction | 실제 구현 |
|---|---|
| Configured | `scenario.json`의 XML 목록 |
| Spawned / Triggered | Actor `present` / blackboard `active=True` |
| Interaction Observed | Scenario별 규칙(`scenario.py:24-186`). 교차로는 **Ego가 교차로에 들어가고 나간 사실과 회전각만** 본다(상대 Actor 없음). 보행자는 경로 교차 + Expert가 같은 Actor 때문에 감속한 경우. 정적 장애물은 재경로 + 복귀. HardBreak는 선행차 정지 + 둘 다 재출발 |
| Resolved | 위 규칙의 종료 시점 |
| Observed Behavior (View) | 위 Lateral·Longitudinal + Anchor 시점 Expert 내부 플래그(`walker_affecting_id`, `vehicle_affecting_id`, `light_hazard`) |
| **Required Behavior** | **구현되지 않았다.** 어디에도 "이 장면에서 요구되는 행동" 필드가 없다 |
| Scenario Family (View 태그) | **Episode 수준 `observed` 목록을 모든 Anchor에 똑같이 붙인다**(`taxonomy.py:297-302`). Scenario 시작 전·종료 후 Anchor도 같은 Family를 받는다. 시간 범위가 있는 `behavior_events`는 따로 있지만 View 태그에 연결되지 않는다 |

**Taxonomy 문제점** (모두 **[CODE]** 근거, 영향은 **[INFER]**)

| 문제 | 영향 |
|---|---|
| 2 s 창 | 일반적인 차선 변경은 수 초가 걸리므로, 2 s 안에 시작·끝 `lane_id`가 바뀌고 횡이동이 폭의 0.65배 이상이 되는 경우가 드물다. 느린 차선 변경은 Unknown 또는 Curve로 갈 가능성이 크다. 90° 회전도 창마다 일부만 보여 회전 중간 Anchor만 Turn이 되고 진입·이탈부는 Curve·Unknown이 된다 |
| `road_id` 동일 조건 | OpenDRIVE에서 직선 도로가 여러 road/section으로 나뉘는 경계에서는 Straight가 아니라 Unknown이 된다. 차선 변경도 도로 경계를 넘으면 Unknown |
| 중심 횡이동을 차로폭과 비교 | 시작 시점의 `ego_lane_width` 하나만 쓴다. 폭이 없으면 0이 되어 차선 변경 판정이 불가능하다 |
| 종방향은 시작·끝 차이만 사용 | 창 안에서 감속 후 재가속(정지 후 출발)하면 Cruising이 된다. Target speed·Control과 실제 속도를 구분하지 않는다 |
| 물리량 필드의 정의 혼합 | `quality.py:344-349`가 Taxonomy의 0.1 s 원시 accel/jerk를 0.5 s 창 값으로 덮어쓰지만, 창이 유효하지 않은 Anchor(시작 1 s, 끝부분)는 원시값이 남는다. **같은 필드 `jerk_mps3`에 두 정의가 섞인다**. `curvature_per_m`은 항상 원시 횡가속도 기반이다 |
| Interaction이 Expert 내부 플래그 | "Vehicle Following"은 기하 관측이 아니라 PDM-Lite가 속도를 줄인 이유 필드다. Learner 데이터나 LEAD 데이터와 같은 정의로 비교할 수 없다 |

**정확도 검증 상태:** 합성·대표 사례 테스트만 있고, 사람 정답과 비교한 정확도는 측정되지 않았다(`docs/19`에 정확도 수치 없음). **[DOC-RUN][UNVERIFIED]**

**소규모 Ground Truth 계획 (권장)**
- 표본: 9 Episode 중 PASS/REVIEW Episode에서 층화 추출한 **Anchor 200개**(Normal View만). 자동 라벨별로 최소 15개, 그리고 Unknown 30개 이상을 포함한다.
- 라벨러: 연구자 1명과 보조 1명이 독립 판독한다. 영상 4 s(Anchor ±2 s)와 BEV 궤적을 함께 본다.
- 산출: 라벨별 precision/recall, 혼동행렬, Cohen's κ. Unknown 중 실제로 명확한 행동이었던 비율도 계산한다.
- 소요 추정: Anchor당 약 20초 × 200 × 2인 ≈ 2.2시간 **[INFER]**.

---

## E. Failure Analysis Review

### E-1. Level B가 0건인 이유 **[CODE]**

적용 가능한 TTC가 나오려면 아래 조건을 **모두** 통과해야 한다.

1. Actor가 **활성 Scenario Actor**여야 한다. `phase6_hooks.py:386-443`의 `sample_exposure`가 `active_actors`를 만들고(416행), `sample_risks`는 그 집합만 평가한다(445-452행). **배경 교통은 처음부터 제외된다.**
2. `vehicle.*` 타입이어야 한다(`phase6_live.py:629`). 보행자·자전거·정적 물체는 제외된다.
3. Ego와 대상이 **둘 다 교차로가 아니어야** 한다(644-645행).
4. lane key가 같아야 한다. 이 key는 `section_id`를 포함한다(649-654행). 그래서 lane section 경계를 넘으면 같은 차로여도 끊긴다.
5. heading alignment ≥0.9여야 한다(679행).
6. 대상 footprint가 Ego 전방 진행 폭과 겹쳐야 한다.
7. ego 전방 속도 >0.5이고 closing >0이어야 한다. 아니면 `applicable=False`가 된다(723행).
8. gap >0이어야 한다. 아니면 unresolved(731행).

Dev10의 두 실패를 이 조건에 대 보면 다음과 같다.
- **25378(긴급차 양보):** 긴급차가 **뒤에서** 접근한다. 조건 1·6·7(전방이 아님, closing<0)에 모두 걸린다. **[INFER]**
- **17569(차량 충돌):** 충돌 상대가 활성 Scenario Actor가 아니거나, 교차로·측방 충돌이면 조건 1·3·6에서 제외된다. **[INFER]** (충돌 기하는 영상으로 확인 필요 **[UNVERIFIED]**)

또 `phase6_evidence.py:436`은 TTC가 `None`인 경우(안전하게 멀어짐, 이미 겹침, 근거 결측)를 모두 `evidence_gap_or_inapplicable`로 종료한다. 그래서 hysteresis의 회복 경로에 도달하지 않고, "근거 결측"과 "안전"이 통계에서 구분되지 않는다.

**결론:** Level B는 "버그로 인해 0건"인 것이 아니다. **설계상 '활성 Scenario의 같은 차로 전방 차량 추돌 위험'만 보는 좁은 탐지기**다. 이를 일반 위험 Trigger로 보고하면 안 된다.

최소 수정안은 다음과 같다.
- (a) Actor 집합을 "Ego 반경 R m 안의 모든 차량"으로 넓힌다. Actor 상한은 거리순으로 자른다.
- (b) `TTC=None`의 사유를 `NOT_CLOSING / OVERLAP / NO_EVIDENCE`로 나눈다. `NOT_CLOSING`은 recovery로 처리한다.
- (c) lane key에서 `section_id`를 빼고, 연결된 successor lane이면 같은 차로로 본다.
- (d) 교차로·측방·후방 위험은 TTC가 아니라 Level A·C와 별도 지표(예: 최소 footprint 거리)로 다룬다.

### E-2. Level C가 미확정인 이유 **[DOC-RUN][CODE]**
- 7,975 World Frame 중 6,683 Frame이 "Scenario 활성"이다. 하지만 활성은 blackboard 트리거(Ego가 trigger waypoint 2 m 안에 들어옴)일 뿐, 실제 상호작용이 아니다.
- `docs/42`는 유효 노출과 성공·실패 정의를 **연구자 결정 사항**으로 남겨 두었다. 그래서 분모가 `null`이다.
- 사실 Phase 5 `scenario.py:interaction`에 Scenario별 "실제 상호작용" 규칙이 이미 있다(보행자 경로 교차, 장애물 재경로, 선행차 정지). Phase 6 Level C가 이를 재사용하지 않고 새 정의를 기다리는 구조다. **두 Phase의 Encounter 정의를 하나로 통일하는 것이 가장 작은 해결책이다.** **[INFER]**

### E-3. Evidence와 영상
- Ring Buffer는 pre 10 s / post 5 s, 4 Hz, 41 frame이고, Level B 후보에는 550 ms 사전 연장이 있다. **[CODE]**
- RAM 예산이 ring과 queue에서 같은 frame을 이중으로 센다. 그래서 trim이 사전 구간을 먼저 버린다(`phase6_evidence.py:80-87`). Closeout의 공식 클립 보존율 72.5%와 같은 유형의 손실이다. **[CODE][DOC-RUN]**
- 25378은 비유한 bounding box 값으로 영상 색인이 중단되는 문제가 재현됐고 수정됐다. 17569의 수정본 상세 색인 재생성은 실측 대기다. **[DOC-RUN]**
- 영상 PTS와 Frame의 연결: 25378은 공식 Frame 11037에서 PTS 9.750 s(Frame 11034), 17569는 16164에서 6.750 s(16161)로 대조됐다. **[DOC-RUN]**

### E-4. 자동 진단 규칙 7종 **[CODE]** (`CARLA/tools/phase6_diagnostic_rules.py`)

| 규칙 | 필요 입력 | 실제 가용성 | 판단 |
|---|---|---|---|
| Perception (273-341) | 정합된 GT box, 속도, depth/BEV 라벨, 모델 보조 Head 출력 | 규칙 자체가 `classification_only`라고 명시. 보조 Head 출력과 GT의 정합 근거는 저장되지 않음 | **실질 진단 불가**, 분류만 가능 |
| Spatial / Temporal Planning (346-450) | 모델이 실제 사용한 위치·방위, Route/Waypoint, Actor 운동 | Closeout: 모델이 실제 사용한 위치 추정·방위가 저장되지 않아 CARLA Snapshot 자세로 변환 | 근사값. **검수 보조용** |
| Speed (485-531) | Target speed, 정지 확률, 실제 속도 | 적용 Prediction·Control 연결이 확인됨 | 동작 가능 |
| Control (552-682) | 명령–응답 시계열 | "brake response delay requires a command-linked response series"가 limits에 있음 | 일부 가능 |
| Navigation (701-763) | Route 목표점 인덱스 | 기록됨 | 동작 가능 |
| Observation Integrity (773-812) | 카메라 Frame·시각 | 기록됨 | 동작 가능 |

실제 결과에서 연구자는 25378의 자동 진단을 **False Positive**로, 17569를 **중요한 미탐지 이벤트**로 판정했다 **[DOC-RUN]**. 2건 중 2건 모두 자동 진단이 연구자 판단과 맞지 않았다. 규칙 출력은 `RULE_SUPPORTED / INSUFFICIENT_EVIDENCE` 수준의 **연관 근거**이고 인과적 Root Cause가 아니다. 보고서와 Dashboard에서 "원인"이라는 표현을 "규칙 지지 가설"로 바꾸기를 권한다.

### E-5. Failure-to-Data **[CODE][DOC-RUN]**
- `Data/phase6_analysis.py:rank_fixture()`(213-245행)는 `query.scope == "synthetic_test"`와 후보 `scope == "synthetic_test"`를 `require`한다. 실제 데이터를 넣으면 **예외로 거부된다**. 모듈 docstring에도 "Fixture-only entry point"라고 적혀 있다. 그러므로 **실제 검색에는 사용할 수 없고, 합성 데이터로만 검증된 상태**다.
- `eligible_candidates`는 `evidence_scope == "official_release"`이고 `is_synthetic is False`인 경우만 통과시키는 경계 정의다. 실제 후보 공급 경로는 없다.
- LEAD에서 두 실패의 정확한 Scenario Type이 0개라는 결과는 **고정 목록의 메타데이터 범위에서만** 0개라는 뜻이다. 다른 Scenario 이름의 로그 안에도 긴급차 접근·차량 상호작용 장면이 있을 수 있다. 이 결과를 "학습 데이터 부재가 실패 원인"으로 해석하면 안 된다. **[INFER]**
- 평가 데이터 누출: 같은 `road_id` 후보 1 Log를 격리했다. 하지만 정확한 구간 중복, 공식 split, 학습 적격은 미확정이다 **[DOC-RUN]**. Phase 5의 split 그룹은 **같은 Route 기하 해시**만 묶는다(`quality.py:73-84`). 다른 Route가 같은 도로 구간을 지나는 경우는 막지 못한다. **[CODE]**

**실패 관련 데이터 분석을 위해 최소한 확보할 것**
1. Dev10 10개 Route가 지나는 (town, road_id, lane_id, s 구간) 목록
2. LEAD 학습 목록과 자체 Expert 데이터 각각에 대해 같은 구간 목록을 만들고 교집합 계산
3. 실패 직전 기준 시각(예: 공식 이벤트 −3 s)의 공통 Feature(속도, 상대 Actor 거리·방향, 교차로 여부, 신호 상태). 이것은 Phase 6 `common feature` 110행 형식으로 이미 정의되어 있다

---

## F. Critical Issues

> P0로 확정할 버그는 발견하지 못했다. 아래 P1 항목 중 **I-04(평가–학습 구간 중복)는 Phase 7에서 Dev10 근처 데이터를 학습에 넣는 순간 P0가 된다.**

### P1 — Phase 7 전 해결

**I-01 · Level B 관측 범위가 실패 유형을 구조적으로 배제** · Phase 6
- 파일: `CARLA/tools/probe/phase6_hooks.py` `sample_exposure` 386-443(416), `sample_risks` 445-452. `CARLA/tools/probe/phase6_live.py` `longitudinal_risk` 608-742
- 근거: E-1. **[CODE]** 적용 0/7,522 **[DOC-RUN]**
- 영향: 경보 정밀도·재현율을 계산할 수 없다. "Level B 무경보 = 안전"으로 오해할 수 있다
- 최소 수정: E-1 (a)~(d). 문서에서는 Level B를 "활성 Scenario 동일 차로 전방 TTC"로 이름을 바꾼다
- 검증: 기존 Dev10 기록을 재처리하여 applicable 수, 후보 수, 사유 분포를 다시 계산한다. 배경 차량 추종이 있는 Route 1개로 양성 1건을 확인한다

**I-02 · `TTC=None` 사유가 하나로 합쳐짐** · Phase 6
- 파일: `CARLA/tools/probe/phase6_evidence.py` `TriggerCandidates.sample` 423-472(436)
- 근거: `if time_us - state.last_us > max_gap_us or score is None:` → `evidence_gap_or_inapplicable` **[CODE]**
- 영향: 회복(hysteresis leave) 경로가 실제로 쓰이지 않는다. 근거 결측률이 과대 집계된다
- 수정: `score is None`을 사유별로 나누고 `NOT_CLOSING`은 recovery로 처리한다
- 검증: 합성 시계열 3종(접근 후 멀어짐, 겹침, 결측) 단위 테스트

**I-03 · 긴급차 양보 위반이 Expert 품질에서 REVIEW로만 분류** · Phase 5
- 파일: `Data/expert.py` `HARD` 6-17, `inspect` 244-278
- 근거: `yield_emergency_vehicle_infractions`가 `HARD`에 없다. 그래서 0이 아니면 `warnings`로 가고 Episode REVIEW가 된다. 사유만 적으면 승인할 수 있다(`store.py:168-173`) **[CODE]**
- 영향: Phase 6에서 **실제 실패로 센 행동**(25378)을 Expert 정답 데이터로 승인할 수 있다. Failure-driven 학습에서 정답 신호가 오염된다
- 수정: `HARD`에 추가하고, `min_speed_infractions`는 정보성으로 분리한다(D-4)
- 검증: 기존 9 Episode를 재검사하여 상태 변화 목록을 확인한다

**I-04 · 평가(Dev10)와 학습 데이터의 도로 구간 중복 미검사** · Phase 5/6/7
- 파일: `Data/quality.py` `episode_group` 73-84. Phase 6 LEAD 검색 문서(`PHASE6_DATA_ACTUAL_STATISTICS.md`)
- 근거: split 그룹이 Route 기하 해시뿐이다 **[CODE]**. 정확한 구간 중복은 미확정이다 **[DOC-RUN]**
- 영향: Dev10 Route와 같은 구간의 데이터로 Fine-tuning하면, 평가 개선이 일반화가 아니라 암기일 수 있다
- 수정: Dev10 Route의 (town, road_id, lane_id) 집합을 금지 목록으로 만든다. 발행 시 겹치는 Scene/View를 `excluded: eval_overlap`으로 표시한다. 독립 Holdout Route도 별도 지정한다
- 검증: 금지 목록과 기존 발행본·LEAD 목록의 교집합을 보고한다

**I-05 · Fine-tuning 기준선이 성능을 보존하지 못함** · Phase 4/5.1/5.2
- 근거:
  - Phase 4 validation 0.0933 → 0.1116. Phase 5.1 학습본 27529 완주율 100 → 28.67% **[DOC-RUN]**
  - Phase 4는 global batch 1(공식 학습은 64) **[CONFIG]**. ResNet34 BatchNorm이 batch 1·소량 데이터에서 train 모드로 running stats를 갱신하는지는 LEAD 소스를 보지 못해 **[UNVERIFIED]**
- 영향: Phase 7의 어떤 데이터 선택 실험도 "Fine-tuning 자체로 인한 저하"와 섞인다
- 수정(실험 설계):
  - 대조군 C0 = 공식 LEAD 데이터만으로 같은 step·LR·batch로 Fine-tune
  - BN을 eval 고정할지 확인하고, Effective Batch를 공식에 가깝게(≥16) 맞춘다
  - Replay 비율(공식 데이터 혼합)을 둔다
- 검증: C0가 Dev10에서 Seed 0 원본과 통계적으로 구분되지 않음을 먼저 확인한다

**I-06 · 평가 표본 크기와 반복성** · Phase 6/7
- 근거:
  - Dev10 유효 9, 실패 2, 2091은 tick 제한으로 제외됐다 **[DOC-RUN]**
  - Phase 3에서 같은 Route와 설정을 반복해도 교통 상호작용과 종료 tick이 달라졌다 **[DOC-RUN]**
  - LEAD 공개 결과도 Seed 간 DS가 86.2~88.6으로 차이가 난다(`LEAD_BRANCH_COMPARISON.md`)
- 영향: Route 1~2개의 성패 변화를 모델 효과로 해석할 수 없다
- 수정: Dev10 각 Route를 원본 모델로 **최소 3~5회 반복**하여 Route별 성공률 분산을 추정한다. 2091 같은 tick 제한 종료는 "실패"와 "제외" 두 방식으로 모두 보고한다
- 검증: 반복 결과로 검출 가능한 최소 효과 크기를 사전에 계산한다

### P2 — 효율·검수 부담·정확성 보조

| ID | Phase | 파일:행 | 문제 | 최소 수정 | 검증 |
|---|---|---|---|---|---|
| I-07 | 5 | `Data/expert.py:172-185` | 정차 12 s가 신호·선행차 대기와 구분되지 않음 | 원인 플래그가 있으면 REVIEW 대신 태그 | 9 Episode 재검사 전후 Event 수 |
| I-08 | 5 | `Data/expert.py:251-266` | `min_speed`로 거의 모든 Episode가 REVIEW | 정보성으로 분리 | 동일 |
| I-09 | 5 | `Data/quality.py:317-334`, `research_review.py:112` | 동일 Anchor 경고가 View별로 복제됨 | Anchor 단위 rule로 한 번 | Event·경고 수 비교 |
| I-10 | 5 | `Data/quality.py:398`, 보고서 | FAIL Episode의 View REVIEW가 통계에 포함됨 | `blocked_by_episode`를 따로 집계 | 631 → 31 확인 |
| I-11 | 5/6 | `expert.py:138-171`, `taxonomy.py:279-292`, `phase6_live.py:722-735` | 같은 이름 TTC의 정의가 다름(중심 vs 외곽, 대상 Actor 상이) | `ttc_center_scenario_lead_s` / `ttc_bumper_s`로 이름 분리 | 스키마 diff |
| I-12 | 5 | `quality.py:344-349`, `taxonomy.py:260-276` | 같은 필드에 0.1 s 원시값과 0.5 s 창 값이 섞임 | 창 값이 없으면 `None` 유지 | 필드 정의 테스트 |
| I-13 | 5 | `taxonomy.py:92-192` | 2 s 창, `road_id` 동일 조건, 끝점 속도 차 | GT 측정 후 창 4 s, successor 연결 허용, 구간 내 최소 속도 사용 | D-5 GT 계획 |
| I-14 | 5 | `taxonomy.py:297-302` | Scenario Family가 Episode 전체에 붙음 | `behavior_events` 시간 범위에 든 Anchor만 | 시나리오 전후 Anchor 비교 |
| I-15 | 6 | `phase6_evidence.py:80-87` | Ring·queue RAM 이중 계산으로 사전 구간 손실 | frame 참조 기반 계산 | 클립 보존율 재측정 |
| I-16 | 6 | `phase6_trigger_review.py:243-272` | 경보–판독 매칭이 정확한 `actor_id`에만 의존하고, 모호한 사건은 재현율 분모에서 빠짐 | 시간창 + Actor 후보 집합 매칭, 모호 건은 따로 보고 | 기존 판독 재집계 |
| I-17 | 6 | `phase6_live.py:649-654` | lane section 경계에서 동일 차로가 끊김 | successor 연결 | 경계 통과 Route 재처리 |
| I-18 | 전체 | 운영 | 검증 오버헤드가 과대함(29분 실행에 14시간 이상 추적, 통합 검증 반복) | "필수/후속"을 Task 시작 시 구분하고, Phase 7은 실험 단위 체크리스트로 운영 | Phase 7 첫 실험의 소요 시간 기록 |

### P3 — 후속 정리
- `phase6_tiers.py:657`: 6 카메라 팩이 Level B pre-anchor를 무시하여 전방 클립과 시작 시점이 다르다.
- `Data/dashboard.py:524-532`: `media_status` 경합으로 일시적으로 MISSING을 반환할 수 있다.
- `phase6_evidence.py:173`: 후보 예산을 넘긴 사건이 부분 클립을 중복 발행한다.
- `Data/phase6_ingest.py:21`: `PROJECT_ROOT`를 하드코딩된 checkout 이름으로 추론한다.
- `Data/README.md`: `phase5-2`와 `phase6` 사이의 텍스트 충돌. 병합 시 수동으로 해결해야 한다.
- `rank_fixture`: 실제 검색 진입점이 없다는 사실을 문서 첫머리에 명시한다.

---

## G. Research Validity

| 질문 | 판단 |
|---|---|
| 1. 지금 검증할 수 있는 연구 질문 | "고정 모델의 Dev10 실패가 어떤 공식 이벤트로 나타나며, 그 직전 관측·예측·제어는 무엇이었나"(사례 기술). "Expert 데이터 품질 규칙이 어떤 장면을 걸러내나"(파이프라인 특성) |
| 2. 아직 검증할 수 없는 질문 | "실패 관련 데이터를 추가하면 Closed-loop 성능이 오르나". "어떤 데이터가 더 가치 있나". "실패 유형별 빈도". 이유는 실패 2건, 반복 없음, Fine-tuning 기준선 저하, Level B/C 미작동 |
| 3. 독립·종속변수 통제 | 독립변수(데이터 선택)는 발행 Version·Manifest SHA로 정확히 고정할 수 있다 **[CODE]**. 종속변수(Dev10 DS·성공)는 잡음이 커서 반복이 필요하다 |
| 4. Dev10 표본 충분성 | **불충분하다.** Route 10개는 회귀 감시용이고 효과 추정용이 아니다 **[INFER]** |
| 5. 평가·학습 분리 | Route 기하 수준에서만 분리되어 있다. 구간 중복은 미검사(I-04) |
| 6. Baseline 고정·동일 조건 비교 | 가능하다. 체크포인트 SHA, 공식 평가기, Runner 봉인이 있다 **[CODE]** |
| 7. Fine-tuning이 Closed-loop 개선에 기여하는지 판단 | 현재는 불가하다. C0 대조군이 먼저다(I-05) |
| 8. 개선과 기존 성능 저하를 동시에 분석 | 구조는 가능하다(같은 Route, 같은 Seed, Route별 결과). 반복 평가가 추가되어야 한다 |
| 9. Phase 6를 실패 탐색 시스템으로 활용 | Level A 기반 **실패 사례 수집·재생 도구로는 사용 가능**하다. 자동 위험 탐지·자동 원인 진단 도구로는 아직 아니다 |
| 10. 논문화 전 필요한 검증 | 더 큰 평가 집합(예: Bench2Drive 220 중 사전 등록한 부분집합), 반복과 신뢰구간, 독립 Holdout, C0 대조군, 데이터량을 맞춘 무작위 선택 대조군 |

참고할 공식 문헌(제목·학회만 표기하며, 결과 수치는 인용하지 않음):
- Ross, Gordon, Bagnell, "A Reduction of Imitation Learning and Structured Prediction to No-Regret Online Learning" (AISTATS 2011): DAgger, 실패 상태에서의 Expert 질의
- Codevilla et al., "Exploring the Limitations of Behavior Cloning for Autonomous Driving" (ICCV 2019): Closed-loop 평가 분산과 데이터 편향
- Jia et al., "Bench2Drive" (NeurIPS 2024 Datasets and Benchmarks): 평가 프로토콜
- Ghorbani & Zou, "Data Shapley" (ICML 2019); Koh & Liang, "Understanding Black-box Predictions via Influence Functions" (ICML 2017): Data Valuation
- Xie et al., "DoReMi" (NeurIPS 2023): Data Mixture 가중치

---

## H. Recommended Next Actions

### 1. Phase 7 이전에 반드시 해결 (작은 변경 위주)
1. **I-04** Dev10 구간 금지 목록과 독립 Holdout Route 지정
2. **I-06** 원본 Seed 0의 Dev10 반복 평가(3~5회)로 잡음 측정
3. **I-05** C0 대조군 Fine-tuning(공식 데이터만, 같은 레시피), BN 모드 확인, Effective Batch ≥16
4. **I-03** `yield_emergency_vehicle`을 HARD로, `min_speed`를 정보성으로 분리하고 9 Episode 재검사
5. 연구자의 가설·지표·분석 방법 사전 등록(1쪽)

### 2. Phase 7 실험과 함께 개선
- I-07~I-10: REVIEW 사유 축과 Anchor 단위 경고(D-4)
- I-13·I-14 및 Taxonomy GT 200 Anchor
- I-01·I-02·I-17: Level B 확장. 단, Phase 7 실패 정의는 우선 Level A 공식 이벤트로 한정하는 것을 권장
- Phase 5·6 Encounter 정의 통일(E-2)
- Phase 5.2 실제 3-GPU 발행본 왕복 1회

### 3. 현재 연구에 필요하지 않아 보류
- 자동 진단 규칙 7종의 고도화(특히 Perception). 실패 수가 늘기 전에는 효과가 작다
- `rank_fixture` 기반 물리량 유사도 검색의 실데이터화. I-04와 공통 Feature 정합이 먼저다
- 영상 Tier·독립 판독 원장의 추가 기능, MORAI 연동, VLA 확장

### 권장 최초 통제 실험 (예시이며 연구자 결정 필요)
- **질문:** "실패 유형과 관련된 데이터를 같은 양의 무작위 데이터 대신 섞으면, 기존 성능을 유지하면서 해당 유형의 실패가 줄어드는가?"
- **조건:**
  - C0: 공식 데이터 replay만
  - C1: C0 + 무작위 Expert 데이터 N개
  - C2: C0 + 실패 관련 Expert 데이터 N개(Level A 실패 Scenario 유형 기준, Dev10 구간 제외)
- **고정 항목:** 초기 가중치, step, LR, Effective Batch, Seed 3개
- **평가:** Dev10 반복과 독립 Holdout Route. 종속변수는 Route별 성공률, DS, 실패 유형별 빈도
- **적합한 연구 방향:** 현재 코드는 **Failure-driven Data Acquisition**(실패 Scenario에서 Expert 재수집)과 **Data Mixture**(C0 replay 비율)에 가장 잘 맞는다. Data Valuation·Learnability-aware Curation은 반복 평가와 C0 대조군이 확보된 다음 단계에서 타당하다. **[INFER]**

---

## I. Researcher Guide

**직접 이해해야 할 알고리즘·이론**
1. TFv6 출력이 Control로 이어지는 경로: Route 10점 → 횡 PID, Target Speed softmax 기대값과 정지 bin 0.9 규칙 → 종방향(`docs/12`). 인지 Head는 Planning Decoder의 직접 입력이 아니라 공유 Backbone의 보조 감독이라는 점은 `docs/02`의 서술을 LEAD 소스로 한 번 확인할 것 **[UNVERIFIED]**
2. Bench2Drive 점수: 완주율 × 감점 계수. 2091처럼 tick 제한으로 끝난 경우의 처리
3. Fine-tuning 시 망각과 replay, BN 통계, Effective Batch
4. 평가 분산과 반복 수의 관계

**읽어야 할 코드 (우선순위 순)**
1. `Data/expert.py`: 품질 판정 전부가 여기서 나온다
2. `Data/taxonomy.py:92-192`, `Data/scenario.py:24-186`
3. `Data/store.py:311-346`: 학습 적격 조건
4. `CARLA/tools/probe/phase6_live.py:608-742`, `phase6_hooks.py:386-452`: Level B 범위
5. `CARLA/tools/phase6_eval.py`: Runner 봉인과 성공 판정
6. `docs/PHASE6_CLOSEOUT.md`, `docs/16`, `docs/23`

**직접 검수할 실제 데이터**
1. Town02 장시간 정차 Episode의 정차 시작 ±10 s 영상: 신호 대기인지 Expert 오작동인지
2. `min_speed` 경고가 있는 Episode 1개
3. 17569 충돌 장면: 상대 Actor가 활성 Scenario Actor인지, 교차로인지(Level B 범위 판단)
4. Taxonomy GT 200 Anchor 중 Unknown 30개
5. Phase 5.1 학습본이 27529에서 정지한 구간: 저하 원인 가설용

---

*이 문서는 코드와 저장소 기록을 대상으로 한 정적 리뷰다. 위 판단 중 [UNVERIFIED]와 [INFER] 항목은 실행 근거로 확인한 뒤 결정에 사용해야 한다.*
