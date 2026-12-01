# Dev10 독립 연구자 검수

독립 검수는 승인된 Dev10 최초 시도의 주행 영상만 열어 사람의 관찰을 모으는 화면이다. 독립 인스턴스에서는 기존 평가 목록, 점수, 자동 경고, 진단, Expert 데이터 관리 경로가 열리지 않는다. §43 기술 검증은 실제 봉인에 읽기 전용으로 접속하고, 저장은 별도 CPU 계약 자료에서만 수행한다.

## 연구자 사용 순서

1. 승인된 독립 검수 주소의 첫 화면에서 배정받은 독립 검수 계정으로 로그인한다. 주행 목록에서 Route를 고른다.
2. 모자이크를 재생한다. 화면에서 찾은 순간은 실제 프레임 선택으로 다시 열 수 있다. **검수 가능한 영상 구간**에는 보존된 첫·마지막 표본이 표시된다. 부분 영상은 표시한 범위만 검수 대상으로 삼고, 프레임에 카메라 누락이 있으면 해당 화면을 확인할 수 없는 것으로 기록한다.
3. 관찰이 있으면 영상의 실제 시작·근거·종료 프레임을 지정한다. 관찰 유형과 검수 가치, Actor 묘사 또는 확인한 ID, 판단 보류 등을 입력한다. Actor ID를 모르면 비워 둔다. 공식 실패를 별도 보유 근거로 확인했다면 근거 메모를 입력한다. 화면에서 평가기 판정을 자동 제공하지 않는다.
4. 끝까지 확인하면 **표시된 가시 구간을 검수했습니다**를 선택하고 완료한다. 관찰이 0건이면 **검수 완료, 관찰 사건 없음**이 표시된다. 미검수 지점과 보이지 않은 카메라 범위에 대한 결론은 생기지 않는다. 완료 뒤 변경이 필요하면 **검수 다시 열기**를 누른다. 수정·철회·재개 전 원래 판본은 이력에 남는다.

독립 기록은 인증된 개인 계정, 실제 Run·Attempt·Manifest, 검수 영상 SHA, 실제 선택 PTS와 Frame에 묶인다. 요청 재시도는 한 번만 반영하고, 다른 탭에서 변경된 판본은 현재 판본을 다시 불러와야 한다. 기술용과 실제 연구자용은 별도 인스턴스·API·쿠키 이름·저장소를 사용한다. Expert 승인, 공식 평가, 현재 연구 통계는 그대로 보존한다.

## 검수 부담 기록

쓰기가 승인된 화면은 선택 주행의 전경 시간이 흐른 구간과 재생·일시 정지, 영상 탐색·프레임 선택, 표식 지정 횟수만 모은다. 숨김·초점 해제, 영상 준비·탐색·버퍼링, 저장 응답 대기 중은 시간에서 제외한다. 키 입력과 절대 현지 시각을 부담 데이터에 추가하지 않는다.

측정 구간은 관찰 저장·철회·완료·재개 동작에서만 해당 판본에 붙는다. 같은 요청을 재시도하면 작업 ID와 측정 구간을 그대로 전송하며 원장은 같은 판본을 한 번만 저장한다. 새 편집은 이전 요청과 다른 작업으로 처리한다. 409로 최신 판본을 읽거나, 주행을 바꾸거나, 페이지를 새로 열면 확정되지 않은 측정은 버린다. 전경 시간과 조작 수는 확정 판본이 담은 구간의 기술적 합계로 해석한다.

## 보존 영상과 내보내기

전체 모자이크는 봉인된 타임라인 및 바이트를 검증한 H.264 재생본을 사용한다. 17569와 25378은 원래 모자이크가 미완료여서 보존된 전 구간 샘플 모자이크를 사용한다. 두 자료는 독립 전송에서 승인된 아카이브와 원래 봉인 JPEG의 Frame·시계·해시를 대조한 뒤 부분 재생본으로 표시한다. 사건 전방 클립과 자동 경고 정보는 독립 검수 입력에서 제외한다. 가시 구간 경계는 실제 존재하는 영상 샘플이다. 누락과 간격을 채우거나 임의의 종료 시각을 추가하지 않는다.

현재 독립 기록의 v1 적합 상태는 응답의 `v1_export`에서 볼 수 있다. 첫 Dev10에는 Attempt 시작 전 고정한 matching-policy 근거가 없다. 따라서 `phase6-trigger-human-reference/v1` 참조 파일이나 정밀도·재현율은 생성하지 않는다. 저장은 Actor 미확인, 판단 보류, 영상 구간의 실제 포함 끝 프레임을 그대로 남긴다. 추후 적합성 확인에는 v1의 COMPLETE/UNINSPECTED/UNRESOLVED, 양성 유형·Actor 및 Route 시계의 반개구간 경계에 대한 별도 일치 검증이 필요하다.

## 격리 실행 및 Windows 확인

이 변경은 운영 HTTPS나 기존 대시보드에 등록하지 않았다. 현재 Windows에 전달할 승인된 영구 진입 주소는 없다. 실행 승인과 별도 로그인 파일이 준비되면 DATA 서버에서 [승인 루트 설정](PHASE6_DATA_WAVE3.md#실행-명령)에 따라 `EVO_PHASE6_DATA_ROOT`를 내보낸 뒤 다음과 같이 읽기 전용으로 시작한다. `REFERENCE_INSTANCE`는 미리 준비한 격리 인스턴스 폴더이고, `reviewer.json`은 서버 소유의 권한 0600인 독립 자격 파일이다. `PORT`는 관리자가 배정한 별도 루프백 포트다. 자격 파일은 기존 운영 계정에서 복사하지 않는다.

```bash
cd -- "${EVO_PHASE6_DATA_ROOT:?}/.phase6-data-video-tiers"
TRANSFER="$EVO_PHASE6_DATA_ROOT/.phase6-data-w3-transfer"
bash Data/phase6_run.sh Data/dashboard.py \
  --purpose verification --root "$REFERENCE_INSTANCE" \
  --credentials "$REFERENCE_INSTANCE/reviewer.json" --reviewer "$REFERENCE_REVIEWER" --port "$PORT" \
  --pilot-native-capture-root "$TRANSFER/live-pilot/native-capture/carla/wave4-dev10-first" \
  --independent-reference-root "$TRANSFER/independent-reference/research" \
  --independent-reference-read-only
```

서버는 `127.0.0.1`에만 바인딩한다. Windows에서는 관리자가 승인한 격리 HTTPS 주소의 `/`로 연결하거나, 별도로 승인된 SSH 접속이 있을 때 DATA 루프백 포트로 포워딩한다. 다음 명령의 `WindowsPort`, `DataPort`, `DataSshAlias`는 각각 배정한 Windows 포트, DATA 루프백 포트, 기존 승인 SSH 별칭을 담은 PowerShell 변수다. 새 방화벽·공개 포트·운영 게이트웨이 변경은 이 검증에 필요하지 않다.

```powershell
ssh -N -L "127.0.0.1:${WindowsPort}:127.0.0.1:${DataPort}" "$DataSshAlias"
```

포워딩이 승인된 경우 브라우저에서 `http://localhost:<Windows-포트>/`에 접속해 발급받은 독립 계정으로 로그인한다. 서버와 Windows 사이의 연결은 SSH로 전달된다. 정상 로그인, 3514 전체 영상, 2091 부분 영상 또는 17569 보존 재생본에서 임의 프레임 이동, 빈 참조 상태를 확인한다. Windows에서 이 경로의 실제 접속은 별도 검증 항목이다.

실제 독립 검수는 기본적으로 읽기 전용이다. 관리자가 특정 연구자의 저장을 승인한 경우에만 위 명령의 마지막 옵션을 `--independent-reference-approved-reviewer "$APPROVED_REFERENCE_USERNAME"`으로 바꿔 실행한다. 승인된 이름은 독립 자격 파일의 `username`과 대소문자까지 일치해야 한다. 승인 이름이 비어 있거나 다르면 영상과 기록을 읽기 전용으로 제공한다. `--independent-reference-read-only`가 있으면 승인 이름이 일치해도 읽기 전용이다. 합성 계약 검수는 `--independent-reference-test`와 기술 전용 저장소를 사용하며 실제 승인 계정 옵션을 함께 지정하면 실행을 거절한다.
