# 데이터셋 관리와 대시보드

`Collected_Data/raw/<collection>`은 검증된 원본이다. 전송은 같은 파일시스템의 `.incoming/<collection>`을 거쳐 크기와 SHA-256 대조 후 활성화한다. `quality_reports`는 재검수 가능한 결과다. `quality_archive`는 발행 시점의 검수 근거를 해시로 보존하며, `reviews/audit.sqlite`는 검수의 이전 상태와 사유를 보존한다. 확정 파일은 `datasets/<version>`에 저장한다. 검증본은 `verification/<version>`에 저장한다. 연구자가 선택한 최신 연구용 버전은 `current.json`으로 찾는다.

연구용 승인에는 Episode와 정확한 Scene/View의 승인, 최신 품질 정책, 상위 상태·Anchor·시간 구간 제외 확인이 필요하다. REVIEW 승인에는 해당 경고의 검토 근거를 기록한다. Hard Failure와 필수 검사가 끝나지 않은 데이터는 서버에서도 승인을 막는다. 분류 수정을 원본 데이터 및 자동 태그와 별개로 저장한다. 발행 시 동일 Episode와 같은 경로 형상의 변형은 한 Split으로 유지한다. 과거 버전 파일과 Audit Revision은 읽을 수 있다.

| 화면 | 기능 |
|---|---|
| Overview, Collections | 실제 Arrow 용량과 검수·학습 가능 View 집계, Town·Route·상태 검색 |
| Distribution | 행동 및 환경 교차 분포, 검수 전후 비교, 물리량의 결측 개수, 실제 Ego Trajectory 및 Town 좌표 |
| Quality review | Scenario·Expert·Integrity 근거, 경고 사유, 일괄 승인, Episode 제외, 재검수 및 변경 기록 |
| Scene explorer | 동일 Anchor의 6대 카메라, GT, 공식 입력·정답, 실제 궤적, 타임라인 및 View·Anchor·시간 범위 제외 |
| Dataset versions | Split과 Scene 목록 검토, 포함 수량과 제외 사유 확인, 버전 발행 및 현재 연구용 버전 선택 |

학습 서버는 loopback에 바인딩한다. 브라우저는 HTTPS 게이트웨이를 통해 접속하고 발급한 ID와 비밀번호로 로그인한다. 테스트는 별도 데이터 루트와 verification namespace에서 실행했다. [실행 방법](../Data/README.md) · [실측 요약](22_PHASE5_END_TO_END_VERIFICATION.md)

## Phase 5.1 화면과 발행 상태

메뉴, 도움말, 자동 판정과 입력 폼은 한국어로 제공한다. 재생과 편집은 동일한 화면 식별자 및 품질 보고서 해시를 사용한다. `Data/store.py Collected_Data --audit-publications`로 등록되지 않은 폴더, 손상 목록 및 current 포인터 갱신 대기를 확인한다. [연구자 사용법과 실제 화면](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)
