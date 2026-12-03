# Phase 6 W3 SIM 실제 평가 Export 계약

P6-SIM-010 / EDFW-P6-W3-SIM-LIVE-EXPORT. 한 봉인은 Runner의 한 물리 Attempt를 담는다. 여러 Route의 같은 평가 배치는 원본 'run.json'을 각각 보존하고, 수신은 'evaluation_run_id/attempt_id'로 구분한다. [고정 Runner와 단일 CARLA 절차](31_PHASE6_SIM_LIVE_ADAPTER.md) · [전체 영상·6카메라 상세 역할](33_PHASE6_SIM_VIDEO_TIERS.md)

## 출처와 통계

| 분기 | 포맷 | 수신과 사용 |
| --- | --- | --- |
| 기존 합성 | 'schema=phase6/v0.1', 'source_kind=synthetic_producer_fixture', 기존 5개 JSONL | 기존 DATA loader와 SHA를 그대로 사용한다. 합성 통계·Expert 제외 동작이 유지된다. |
| 실제 평가 | 'schema=phase6/v0.1', 'bundle_type=sim_evaluation_attempt/v1', 'source_kind=carla_evaluation', 'data_role=evaluation_only' | 이 문서의 스트리밍 봉인·수신 경로를 사용한다. 완료한 공식 성적의 적격과 최종 연구 통계 승인을 구분한다. |
| CPU 계약 시험 | 같은 envelope, 'source_kind=cpu_contract_fixture', 'run.json' 안에 명시적 fixture 출처 | '--allow-fixture'가 필요한 평가 시험 전용이다. 공식 원본 예제의 바이트가 들어 있어도 공식 Run·최종 통계·Expert 적격은 모두 false다. 실제 평가 저장소에는 등록할 수 없다. |

기준 DATA '94b859cbfe6d9ee1b1d4bbadbfa8112e149448ad'의 'manifest_files()'는 합성 출처와 파일 5개를 요구하고, 파일당 4 MiB와 고정 'NOT_AVAILABLE'을 적용한다. 확인한 DATA 'ada1586'도 별도 합성 영상 fixture를 취급하며 실제 평가 분기는 아직 연결되지 않았다. DATA는 신뢰받은 송신 SHA로 envelope를 검증한 뒤 이 실제 분기로 전달한다. 기존 'Data/phase6_ingest.py'의 합성 분기와 sealed 영역은 그대로 유지한다. DATA Dashboard의 실제 영상 가용성은 'evidence.clip_media' 및 'evidence.full_reference'와 검증된 PTS를 사용한다.

'run.json', 'attempt.json', 디렉터리 이름, 5개 JSONL와 증거 자료의 Batch/Run/Attempt/Route/Frame 참조를 대조한다. Run은 고정 Set·경로 순서·모델·Protocol Manifest SHA를 증명해야 한다. 최종 공식 파일의 Route ID, 진행도, 적격, 원본 바이트·SHA·점수는 Runner의 'outcome.json'과 일치해야 한다. 공식 criterion의 알려진 위반·충돌·진행 불가 등은 등장 횟수와 원문 SHA를 대조하고, 불일치는 'official_event_audit=review'로 남긴다. Route Timeout은 별도 원본 집계를 보존한다.

`run.json`에 선택 필드 `phase6_runner`가 있으면 일반 export·verify·receive는 선언된 커밋의 로컬 Git blob 두 개를 검증한다. 독립적으로 커밋과 파일 목록을 확인한 소스 아카이브에 Git 메타데이터가 없으면 `verify --expected-runner-commit "$verified_commit"`을 사용할 수 있다. 이때 선언과 외부 pin이 같고, 검증기 자신의 추출된 소스 트리에서 두 파일의 SHA-256이 일치해야 한다. pin은 봉인과 별도로 확인한 값이어야 한다. 기존 `phase6_runner` 없는 봉인은 이 옵션 없이 검증한다.

실제 종료 점수가 유효할 때만 'official_route_result_eligible'이 true가 된다. Smoke/Pilot의 'final_statistics_eligible'은 연구 승인이 있기 전까지 false다. 미노출·불명·부분 캡처·TTC 후보는 자동으로 실패 또는 통계 분모가 되지 않는다. 실제 사유 없이 승격하거나 임의의 적격 필드를 추가한 봉인은 거절한다.

## 봉인 대상과 상태

바깥 'manifest.json'은 평가 ID, 'profile', 'official', 'telemetry', 'evidence', 'statistics', 'payload_bytes', 파일별 'role'·'bytes'·'sha256'을 기록한다. 원본 파일을 변환하지 않고 복사한다. 경로는 아래 허용 목록으로 제한한다.

| 상대 파일명 | 역할 | 필수와 선택 |
| --- | --- | --- |
| 'run.json', 'attempt.json', 'outcome.json' | Run/Attempt Manifest와 Runner의 공식 판정 상태 | 모든 프로필에서 필수 |
| 'official/checkpoint_endpoint.json' | 공식 평가기 JSON 원본. 원래 위치와 SHA는 'outcome.json'에 보존 | 완료·주행 실패에서 필수. 인프라 오류·중단에서 미생성 사유와 함께 누락 가능 |
| 'phase6/manifest.json', 'phase6/status.json' | 기존 phase6/v0.1 원본 선언과 캡처 상태 | light·full 및 Full Reference. 오류·중단 전 자료는 'partial' 또는 'missing_error' |
| 'phase6/observations.jsonl', 'predictions.jsonl', 'controls.jsonl', 'exposures.jsonl', 'official_events.jsonl' | 세계·센서, 예측, 실제 제어, 활성·노출, 공식 이벤트 | light·full 및 Full Reference의 다섯 스트림. 기본 세 스트림에 원본 기록이 있어야 complete. 노출·공식 이벤트가 비어 있으면 종료한 Producer에서 'no_records'로 구분 |

정상 종료한 Producer에서 `MinSpeedTest`의 마지막 집계 이벤트가 최종 Agent 관측 다음 World Frame에 처음 노출될 수 있다. 공식 checkpoint와 일치하는 메시지·Ego Actor, 최종 관측의 발생 시계, 다음 World Frame의 0.05초 simulation 간격과 고정 Route 시계가 함께 확인되면 원문을 보존하고 `telemetry.terminal_event_without_observation`에 그 상태를 표시한다. 관측·예측·제어·영상의 Frame 참조 검증에는 이 종료 Frame을 추가하지 않는다.
| 'phase6-evidence/status.json', 'drops.jsonl' | 포함된 모드와 수집 범위·제한·실패 | full 또는 Full Reference의 상태와 조건부 드롭 저널 |
| 'phase6-evidence/signals.jsonl', 'clip-jpeg.jsonl', 'clips.jsonl' | 공식 failure trigger와 위험 candidate, 실제 JPEG 범위, 클립의 PTS·참조 | full에서 이벤트가 있었을 때. 미실행은 'not_requested', 이벤트 없음은 'no_records', 에러는 'partial' 또는 'missing_error' |
| 'phase6-evidence/<clip_id>.mkv', 'phase6-evidence/clip-jpeg/<clip_id>-<world_frame>.frame' | MJPEG/Matroska와 연결된 원본 JPEG | full에서 index와 짝이 맞는 선택 영상 및 원본. clip_id는 실제 event ID의 SHA-256이다. |
| 'phase6-evidence/reference.json', 'reference-jpeg.jsonl', 'reference-pts.jsonl', 'reference.mkv', 'phase6-evidence/reference-jpeg/<world_frame>.jpg' | 전체 참조 상태, JPEG index, 실제 PTS, 영상과 연결 원본 | '--full-reference' 선택 시. PTS 미완성 영상은 봉인에서 제외하고 기존 JPEG 및 부분 사유를 보존한다. |

표의 한 행에서 이름만 적은 파일은 같은 앞부분 디렉터리를 쓴다. baseline은 원본 평가 파일만 보존한다. light는 의도적으로 영상이 없으며, full은 light에 사건별 증거를 추가한다. Full Reference는 세 모드와 독립이며 실제 JPEG·영상은 검증된 파일만 포함한다. 영상이 없어도 기록된 Candidate/Failure와 Raw index는 근거가 있으면 남긴다. 인덱스에 없는 파일과 미완료 임시 파일은 E2E 원본에서 복구 대상으로 보존한다. 선언된 참조 파일이 변조·누락됐거나 JSONL 일부 행이 손상되면 수신을 중단한다.

신뢰받은 Pilot에서 관측한 원본 RGB callback 시각, 관측과 예측·제어 ID, 실제 적용 행, Level A의 원문 ID, Level B의 실제 활성 Actor·TTC를 대조한다. 코덱을 다시 demux해 실제 PTS/time base, 패킷 순서와 JPEG SHA가 맵과 일치해야 영상을 제공한다. 미확인 제어는 명시적 NULL 사유가 필요하다. 'reference-jpeg'는 4,096프레임, 상세 clip은 반열린 10초 pre/5초 post와 4Hz 정책을 사용한다.

## 바이트와 수신

파일 복사·SHA 계산은 1 MiB 블록, JSONL은 최대 2 MiB 행, 영상은 한 패킷씩 처리한다. 메모리에는 교차 참조에 필요한 프레임·ID·해시 인덱스를 둔다. 작은 제어 JSON은 4 MiB, 파일 인벤토리 Manifest는 32 MiB 이하이며, **4 MiB를 넘는 JSONL·영상**은 별도의 역할 상한으로 검사한다. Attempt별 다섯 JSONL 합 64 MiB, 상세 증거 저널 합 16 MiB, 상세 JPEG와 MKV 각각 64 MiB, Full Reference JPEG와 MKV 각각 256 MiB를 적용한다. 두 미디어 그룹의 상한은 각 모드의 최댓값이고 실제 바이트는 봉인 영수증에 기록된다.

모든 Pilot Attempt가 같은 Export 저장소를 사용한다. Manifest를 포함한 봉인 합계 **2 GiB**를 두 저장소에서 각각 적용한다. 수신한 폴더는 봉인과 별도로 검증하며, DATA는 검증한 동일 바이트만 내부 staging에 복사하고 fsync 뒤 원자적으로 게시한다. 같은 ID와 같은 봉인은 재사용할 수 있다. 같은 ID에 다른 SHA, 심볼릭 링크, 탈출 경로, 선언하지 않은 파일·역할·용량 또는 잘못된 참조는 거절한다. 송신 SHA만으로 수신 신뢰를 정하므로 수신 폴더 안의 자체 SHA를 권위로 사용하지 않는다. 송신 원본과 수신 staging은 전송 중 각각 디스크 공간을 사용한다.

SIM 장비의 `EVO_PROJECT_ROOT`에는 해당 장비에서 승인된 프로젝트 루트의 실제 절대 경로를 지정한다. 아래 명령은 공식 평가를 시작하지 않는다. 별도 승인 후, 공식 Runner의 완료 출력에 나타난 Batch Run ID와 물리 Attempt ID를 사용한다. 단독 차량/센서 smoke 도구는 공식 파일을 만들지 않는다. 첫 공식 Smoke를 '3255-smoke' 버킷에서 수행했으면 다음 방식으로 내보낸다.

```bash
runtime="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
work="$runtime/CARLA/runs/phase6-w1/worktree"
pilot="$work/CARLA/runs/phase6-w3-pilot"
tool="$work/CARLA/tools/phase6_export.py"
py="$runtime/TFv6/.venv/bin/python"
run="$pilot/3255-smoke/${RUN_ID:?official Runner batch ID}"
attempt="$run/attempts/3255/${ATTEMPT_ID:?official Runner physical Attempt ID}"
"$py" -B "$tool" --project-root "$runtime" export \
  --run "$run" --attempt "$attempt" --store "$pilot/exports"
```

출력 영수증의 'path'는 'exports/sealed/<evaluation_run_id>/<attempt_id>'다. 신뢰받은 별도 채널에서 'manifest_sha256'을 공유한다. DATA 운영자가 프로젝트 안의 수신 실제 경로·소유·기존 충돌 여부를 확인한 후 승인된 전송으로 새 디렉터리 안에 파일 트리 그대로 받는다. DATA는 SIM 커밋의 Export 도구, 고정 경로 Manifest와 SHA 검증에 쓰는 Producer 코드를 프로젝트 내 격리 체크아웃에 반영한 뒤 아래 명령으로 검증·봉인한다. DATA 장비의 `EVO_PROJECT_ROOT`에는 DATA에서 승인된 프로젝트 루트의 실제 절대 경로를 지정한다. 프로젝트 Python 3.10 및 PyAV 15.1.0은 양쪽 장비에서 확인했다.

```bash
root="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
data="$root/.phase6-data-w3"
transfer="$root/.phase6-data-w3-transfer"
incoming="$transfer/incoming/${NAME:?verified intake directory}"
sha="${MANIFEST_SHA256:?trusted sender manifest seal}"
test "$(realpath -e "$incoming")" = "$incoming"
test "$(stat -c %u "$transfer/incoming")" = "$(id -u)"
py="$root/TFv6/.venv/bin/python"
tool="$data/CARLA/tools/phase6_export.py"
"$py" -B "$tool" --project-root "$root" verify \
  --bundle "$incoming" --expected-sha256 "$sha"
"$py" -B "$tool" --project-root "$root" receive \
  --bundle "$incoming" --expected-sha256 "$sha" --store "$transfer/evaluation-pilot"
```

## CPU 검증

공식 CARLA를 실행하지 않고 'test_phase6_export.py'에서 baseline·light·full·전체 참조, 오류로 누락된 원본, 4 MiB 초과 JSONL, 원본 SHA, 출처 승격, 역할·경로·Run/Attempt/Frame·재봉인한 PTS·통계 적격, 중복·충돌·누적 예산을 확인한다. Phase 5.2 기존 27529와 25975의 공식 JSON을 추가로 읽어 바이트를 보존하는 예제를 생성한다. 이 예제의 Run, 시각, 입력 RGB, 후보와 적용 제어는 CPU 전용이며 'cpu_contract_fixture'를 유지한다. 실제 Smoke, 대용량 데이터 전송과 DATA 운영 loader 배포는 별도 확인 항목이다.
