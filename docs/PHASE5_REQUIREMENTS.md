# Phase 5 요구사항 추적표

| ID | 요구사항 | 구현 | 확인 및 상태 |
|---|---|---|---|
| 5A-01 | 공식 고정 Expert, 센서, GT, Writer, map, 공식 평가 및 loader | `Data/collect.py`, `Data/finalize.py` | CARLA Town01 최초 공식 로그. 20 anchor와 98 tick, RGB 6개와 Writer 종료 확인 |
| 5B-01 | 공식 Route, XML provenance, 실제 seed·날씨·Actor·Trigger 기록 | `Data/collect.py`, `Data/probe/expert_events.py` | 실제 각 Route에서 CARLA frame, 월드 날씨, Script Actor, ScenarioRunner 활성화 기록. 시나리오 구성 실패 시 사유의 세분화는 추가 검증 필요 |
| 5B-02 | 일반 주행, 회전, 정적 우회, 보행자 횡단, 선행 감속의 실제 조건·해결 검증 | `Data/scenario.py` | 다섯 상황에 대한 실제 동작 근거를 확보했다. Town13 감속 증거가 부족해 Town12의 더 긴 경로를 재실행했다. [실측](22_PHASE5_END_TO_END_VERIFICATION.md) |
| 5C-01 | 독립 Scenario·Expert·Integrity·Training Sample 검사 및 승인 차단 | `Data/quality.py`, `Data/expert.py`, `Data/integrity.py`, `Data/samples.py` | 실제 정상·불완전 시도·미래 부족·손상 통제 파일과 공식 Label 확인. 9개 원본의 Box GT 243,420개 및 신호 GT Lane ID를 대조했고 근거리 footprint 간격을 계산했다. Instance ID 전체 Actor 매핑과 야간·정차 상황에서의 영상 이상 자동 판정은 추가 필요 |
| 5D-01 | 다중 Scenario·행동·환경·상호작용 분류 및 실제 궤적 | `Data/taxonomy.py`, `Data/policy.json` | 정차·재출발·회전·실제 우회 근거와 분포 조회. 차로 연결성 및 일부 드문 행동·상호작용의 실제 대조는 추가 필요 |
| 5E-01 | 원본 해시·임시 전송·안전한 등록, 검수 이력, 버전 및 Split | `Data/raw.py`, `Data/store.py` | SHA-256 전수 대조, 중복/원본 변조/빈 목록/구버전/interval 테스트. SQLite revision과 lock으로 발행·선택을 직렬화한다. DB commit 전후의 장애 복구에는 실패 주입 검증이 필요하다. 테스트 판정은 verification namespace에 기록 |
| 5F-01 | 대시보드 조회·시각화 및 실제 검수·발행·지속 | `Data/dashboard.py`, `Data/web` | Chrome과 실제 서버에서 RGB 6개·GT·승인 경고 사유·View 제외·태그·11개 발행 검증. Town XY 분포 제공. Town·날씨 필터와 버전별 Scene 포함 수 차이를 제공한다. 지도 위 차선 오버레이와 세부 조합별 분포 비교는 추가 필요 |
| 5G-01 | 승인된 Scene/View만 쓰는 실제 TFv6, Single·DDP, 활성 버전 고정 | `Data/samples.py`, `Data/train.py`, `Data/job.sh`, `Data/submit.sh` | Slurm 3383, 3385, 3386. Normal·perturbated exact gate, Split별 preflight, 해시, checkpoint load. Phase 5 캐시는 별도 증거가 준비될 때까지 비활성화 |
| 5H-01 | 기술 검증용 발행 후 full heads/BF16 학습·가중치 갱신·전송·폐루프 | `Data/tests`, `docs/phase5/results.json` | 실제 1·2 GPU 학습 및 두 공식 회귀 Route 100점. 검증용 승인과 연구용 승인을 분리하여 기록 |
| 5H-02 | 실패, 미실행, 승인·제외·변조·도구 충돌의 Negative tests | `Data/tests/test_pipeline.py`, 브라우저 검증 | 실제 로그를 이용한 반복 테스트. 단독 센서 Frame drift, 모든 손상 유형, 동시 발행 실패 주입 및 전체 UI 기능은 추가 검증 필요 |
| 5I-01 | 요구사항·통합·회귀 감사와 결과, Git 문서 | `docs/17_*`–`docs/22_*`, 이 표 | 소스 독립 리뷰와 실행 확인. 보고서의 미검증과 수동 승인 항목을 유지 |

## 주요 계약과 검증 위치

| 계약 | 구현 진입점 | 실행 증거 | 확인 상태 |
|---|---|---|---|
| 공식 XML·Agent·Writer·6 RGB | `collect.main`, `expert_events.install`, `finalize.main` | Town01 Seed 0 공식 결과, `normal_sync_rows` 98, 20 Anchors. [수집 결과](phase5/results.json) | 통과 |
| 공식 Trigger와 해결 | `scenario.inspect`, `scenario.interaction` | Town04 교차로, Town10HD 우회, Town12 보행자 경로 교차 및 같은 선행차의 정지·재출발. Town02 실패와 Town13 미확인은 승인 차단 | 대표 5종 통과. 전체 공식 Route 유형 미검증 |
| Camera frame·GT Sync·지도 | `integrity.inspect`, `integrity.inspect_gt` | 카메라 Anchor의 CARLA sensor frame 대조, 243,420개 객체 GT, Lane ID 지도 검증, 실제 모델 샘플 전수 점검 | 대표 로그 통과. Instance 및 영상 이상 정책 일부 미검증 |
| 활성화·원본·권한 | `raw.verify`, `raw.ingest`, `store.Repository.edit`, `store.Repository.publish` | 실제 SHA 전송 대조 및 `test_detect_modified_ipc_and_reject_path_escape`, `test_reject_unapproved_empty_duplicate_wrong_hash_and_tail` | 실제 등록·승인 차단 통과. 중단 시 복구 검사 남음 |
| 제외 상속과 버전 고정 | `Repository.exclusion`, `Repository.selection`, `train.parse_pinned` | `test_interval_exclusion_is_inherited_and_clear_restores_prior_selection`, `test_exact_ids_exclusion_and_later_edits`, Slurm 3386 | 통과 |
| 연구자 승인 분리 | `Repository.evaluate`, `Repository._set_current`, `dashboard.create_app` | SSH 터널 Chrome의 verification 발행과 `research_current_exists=false` | 기술 검증 통과. 연구자 검수 대기 |
| 화면과 실제 장면 선택 | `scene_detail`, `version_scenes`, `scenes`, `versions` | Chrome 6대 RGB, Object GT, TFv6 Label 및 제외·태그·버전 비교 | 주요 동작 검증 |
| 정확한 Split/Scene/View | `train.dataset_for`, `ExactScenes.read`, `ExactDataset.postprocess_outputs`, `ManifestLEAD.on_train_batch_start` | `v0004` preflight, DDP 3386의 배치 JSONL, 17 train 및 63 validation | 두 View와 분리 통과 |
| 기존 Phase 4 및 CARLA 회귀 | `train_phase4.validate_dataset`, 공식 Bench2Drive 평가 | Phase 4 9개 Log 표본, Phase 5 checkpoint로 27529·25975의 100점 실측 | 통과 |

## Phase 5.1 추적 결과

| 요구사항 | 기존 상태 | 구현 및 테스트 | 실측과 확인 범위 |
| --- | --- | --- | --- |
| 5.1-A 기준 저장 및 재현 | 9건과 기술 검증용 버전 4개 | 운영 SQLite·보고서·고정 목록 백업, 실제 Chrome 재생 비교 | 이전 화면에서 선택 고정 중 카메라 요청 3개 관측 |
| 5.1-B 재생·정답·편집 동기화 | 카메라와 선택 시점이 달라질 수 있었음 | `Data/web/app.js` 및 Dashboard 이미지 ID, Chrome 재생·정지·제외·동시 요청 | 표시 및 제외 요청 ID 일치, 오래된 요청 거절. Windows 단말 직접 조작 대기 |
| 5.1-C 시나리오·전문가 품질 | 공식 위반 중심 | `Data/collect.py`, `scenario.py`, `expert.py`, `policy.json` | 강수 65 실측 98틱. 기존 9건 재검사. 물리 급변의 기계적 원인은 추가 대조 필요 |
| 5.1-D 원본 및 정답 정합 | 일부 영상과 객체 매핑 미확인 | `integrity.py`, `samples.py`, 봉인 원본과 카메라 drift fixture | 46,824 카메라 영상, 9,155 객체 픽셀 수, 미래 위치 전수. BEV·내비게이션 독립 정답 구현과 모든 센서 손상 조합은 미검증 |
| 5.1-E 분류 | 차선 번호 변화와 궤적 중심 | `taxonomy.py` 지도 인접과 실제 이벤트, 재분류 결과 확인 | 실제 차선 변경·회피·양보 등. 추월·끼어들기·맞은편 차량·자전거 표본은 부족 |
| 5.1-F 한국어 분포 및 검수 | 통합 탐색 기능 제한 | `Data/web`, 압축된 분포 응답, 공식 지도와 화면 drill-down | Chrome 6개 화면, 막대·교차표와 지도, 390 px 너비 확인. 이전 고정 버전의 일부 분류 스냅숏은 결측 |
| 5.1-G 저장 및 발행 장애 | 감사 로그와 파일 등록 간 장애 증거 부족 | `store.py` 파일 동기화·등록·current 감사. 봉인 실데이터의 실패 주입 | 디스크 쓰기, 이동 직후 오류, 동시 발행, 포인터 복구. 물리 디스크 장애와 실제 강제 종료 조합은 미검증 |
| 5.1-H Manifest 및 실제 GPU | 1 GPU와 2 GPU | 브라우저 v0001, Slurm 3388, 실제 배치 ID 대조 및 strict reload | A5000 3장, 전역 배치 6, 2 step. 12개가 정확한 학습 부분집합 |
| 5.1-I 운영과 연구자 안내 | 초행자 안내 부족 | 한국어 도움말, 연구용 런타임 배포, 검수 가이드 | 운영 백엔드와 HTTPS 게이트웨이 활성. 연구자 승인과 연구용 발행 대기 |
| 5.1-J 반복 검증 | Phase 5 기록 | 기존 결함·단위 검증, 실제 운영/학습 대조, 최종 독립 코드 검토와 재시험 | 남은 제약 및 실측은 [Phase 5.1 가이드](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)에 기록 |

[현황 화면](phase5/refine-overview.jpg) · [장면 재생](phase5/refine-scenes.jpg) · [분포 탐색](phase5/refine-distribution.jpg)
