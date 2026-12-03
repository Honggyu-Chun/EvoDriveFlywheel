# Phase 6 DATA Wave 4 실패 검수 준비

`EDFW-P6-W4-DATA-REVIEW-PREP`와 `P6-DATA-002/003`의 기술 검증 기록이다. 승인 DATA 프로젝트의 작업 트리 `.phase6-data-w3`에서 경로 보정 커밋 `753cf2adfaff59f21989d850f461a12c0a3dc751`을 계승한다. 작업 브랜치는 `phase-6/data-review-prep-w4`다. 수신 원본과 Wave 3 보관본은 유지하고 이번 합성 영상과 검수는 `.phase6-data-w3-transfer/wave4`에 보관한다.

## 화면과 검수 기록

- 기존 Phase 5.1.1 Flask 앱의 인증, 세션과 Native Player의 PTS 처리 함수를 재사용한다. 격리 평가 루트를 설정한 검증 앱의 `/evaluation-review`에서 Run·Attempt·Manifest가 고정된 화면을 연다. 이벤트, 전후 근거 구간, 정확한 World Frame을 탐색할 수 있다. 이벤트 발생 시각이 없는 경우 발생 시점 이동을 비활성화한다.
- 원본 Rule ID·Rule Version, 자동 원인 후보, 측정값, 반대 근거, 적용된 예측과 같은 프레임에 새로 생성된 예측을 함께 확인한다. 원본 PTS/진단/적용 제어도 펼쳐볼 수 있다. Ego World와 모델의 계획 좌표계는 각각 표시하며, 확인되지 않은 변환을 사용하지 않는다. 기록된 Steering·Throttle·Brake를 시점에 맞춰 보여 준다.
- §66의 일곱 가지 판단을 사용한다. 일부 수정이나 원인 후보 추가에서 필요한 경우 구조화된 원인 선택을 제공한다. 중요한 미탐지 이벤트는 기존 Event와 조사한 Frame에 연결하는 의견으로 기록한다. 별도 Human Reference 이벤트 등록은 이 검증 범위에 포함되지 않는다.
- `synthetic_test_reviews.sqlite3`의 판본은 append-only다. 서버가 인증된 사용자와 UTC 시각을 기록하며, Event Revision, Manifest SHA, 선택한 원본 관측과 실제 적용 Prediction·Control ID를 확인한다. SQLite의 트랜잭션으로 두 판본의 동시 저장을 검사한다. 이전 판본과 변경 필드, 자동 원본 후보 및 Rule Version을 보존한다. `미검수` 상태와 `Evidence 부족` 상태는 독립적이다.
- 쓰기는 검증 앱의 명시적 테스트 옵션과 Wave 4 격리 저장소에서만 활성화된다. Fixture 및 리뷰의 `expert_eligible`, `statistics_eligible`은 `false`다.

## 기술 검증과 원본 계약

MP4는 Wave 3 SIM 합성 JSONL의 frame/time 구조에서 분리된 Run으로 생성한 도형 영상이다. 비디오에 합성 표시와 World Frame을 직접 넣었다. 생성 후 PyAV로 인코딩 결과를 다시 디코딩해 정수 PTS와 time base를 읽고 World Frame 및 관측 ID를 연결했다. 반입 시 선언된 대응을 실제 MP4 디코딩 결과와 다시 대조한다. PTS와 time base를 함께 바꿔 상대 시각만 같게 만든 부정 검사를 포함했다.

Linux Headless Chrome 143은 기존 로그인으로 격리 HTTPS 앱을 조회했다. 시험용 임시 인증서의 신뢰 예외는 브라우저 프로파일에만 적용했다. 비인증 `401`, 인증된 Range `206`, 실제 근거 구간 재생, 발생 영상 PTS `100,000 µs`, Frame 11의 영상 PTS `50,000 µs`와 디코딩 픽셀 `[39, 58, 79]`, 실제 적용 `pred:1`, 동시 생성 `pred:4`·`pred:5`를 확인했다. 두 탭의 오래된 검수는 `409`로 거부됐고 새로고침 후 새 판본을 추가했다. 격리 Expert 발행 미리보기가 평가 Run 키를 거부했고 발행 목록은 동일했다.

재현 명령은 격리 작업 트리에서 실행한다. 실행 전에 [승인 루트 설정](PHASE6_DATA_WAVE3.md#실행-명령)에 따라 `EVO_PHASE6_DATA_ROOT`를 내보낸다. 브라우저 출력은 아직 존재하지 않는 프로젝트 내부 디렉터리를 지정한다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
EVO_TEST_RAW="$root/Collected_Data/raw/ef5137e30b5b4cc1862ff1917a83bfac" \
  bash Data/phase6_run.sh -m unittest discover -s Data/tests -v
bash Data/phase6_run.sh Data/tests/phase6_review_fixture.py \
  "$root/.phase6-data-w3-transfer/wave4/chrome-next"
```

## 실제 Pilot와 연구자 확인 대기

§112의 CARLA→SIM Export→DATA 반입 전체 흐름과 §113의 Windows 연구자 단말 검증은 Pilot 수신이 필요하다. 실제 RGB/PTS, 영상과 지도 및 Expert Reference의 정합, 물리량의 품질, 전체 공식 결과와 분모, 다중 Run 필터, 실제 사용자 검수 및 LEAD 연결은 이 합성 실행에서 판정하지 않았다. 공식 평가 결과와 실제 연구자 판본은 생성하지 않았다.
