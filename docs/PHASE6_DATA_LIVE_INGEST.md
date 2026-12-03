# Phase 6 DATA Pilot 반입 계약 준비

`EDFW-P6-W3-DATA-LIVE-INGEST`와 `P6-DATA-001/002`의 기술 준비다. 승인 DATA 프로젝트 아래 독립 작업 트리 `.phase6-data-live-ingest`에서 기존 검수와 LEAD 코드가 있는 `ada1586416aaf100d3ffb65c408efbac0fbd3797`을 계승했다. 기존 Phase 6 작업 트리 `.phase6-data-w3`와 운영 앱은 유지했다.

## 원본 및 전송 계약

SIM Producer의 `phase6/v0.1` 캡처는 `carla_evaluation`을 실제 출처로 사용한다. 기존 DATA 합성 전용 `phase6_ingest.py` 반입 경로는 원래 합성 출처와 해시 계약을 유지한다. `Data/phase6_live.py`는 별도 DATA 전송 봉인 `intake.json`을 사용한다. 봉인 초안 `phase6-data-live-intake/v0.1-draft`는 Pilot, Batch, Run, Attempt, Route, 캡처 모드·상태·실행 상태와 역할별 상대 경로·바이트 수·SHA-256을 연결한다. Producer 원본의 JSON과 JSONL, 영상은 동일 바이트로 보관한다. 다음은 DATA 정규 staging 레이아웃이며 SIM 최종 Export 폴더와 추가 스트림 필드의 실제 호환성은 수신본으로 확인해야 한다.

| 역할 | 허용 상대 경로 |
| --- | --- |
| 평가 Batch·물리 Attempt | `run.json`, `attempt.json` |
| 공식 결과 원본 | `official/checkpoint_endpoint.json` |
| Producer 캡처 Manifest와 상태 | `capture/manifest.json`, `capture/status.json` |
| 경량 기록 5개 | `capture/observations.jsonl`, `capture/predictions.jsonl`, `capture/controls.jsonl`, `capture/exposures.jsonl`, `capture/official_events.jsonl` |
| 선택 근거 | `capture/candidates.jsonl`, `capture/failures.jsonl`, `capture/evidence.jsonl` |
| 선택 영상과 실제 PTS | `capture/media/<clip_id>/video.mp4` 또는 `video.mkv`, 같은 폴더의 `pts.jsonl` |

Run의 Batch, Attempt의 `evaluation_batch_id`·`evaluation_run_id`·`attempt_id`·`route_id`, Producer Manifest의 범위와 커밋 대조를 사용한다. 공식 JSON의 단일 `_checkpoint.records`는 Attempt가 증명하는 `official_record_route_id`와 대조한다. 원본 Producer 필드가 이 초안의 형태와 다르면 같은 바이트를 유지하고 해당 Adapter를 맞춘다. 5개 경량 스트림은 기존 `phase6/v0.1` 관측·예측·제어·노출·공식 이벤트 검증을 재사용한다. 추가 근거 초안은 `candidate_id`, `failure_event_id`, `evidence_id`와 Frame/Clock·관측/예측 또는 공식 이벤트 연결을 검증한다. 영상 PTS는 Run/Attempt, 실제 World Frame·관측 ID·시뮬레이션/Route 시각과 `pts`·`pts_time_base`를 연결한다. PyAV로 인코딩된 영상의 실제 PTS, 프레임 수와 컨테이너 종류도 확인한다.

`completed` 프로세스의 공식 주행 실패와 `error`/`interrupted` 실행을 구분한다. `capture_state`는 `complete`/`partial`/`absent`를 사용한다. 미보유 역할별 `missing_roles`에 경량 모드 미수집, 트리거 조건에 해당하는 파일 없음, 캡처 오류·실행 오류·중단과 설명을 저장한다. 실제 근거가 있는 영상은 `AVAILABLE`과 클립 길이를 제공한다. 영상 파일이 없으면 해당 사유를 표시한다.

## 검증 및 저장 경계

- 실제 `carla_evaluation` 봉인에는 최종 Producer 커밋과 Intake SHA, Pilot·Run·Attempt·Route에 결합된 독립 Producer Lock의 확인된 SHA-256이 필요하다. `cpu_contract_fixture`는 다른 저장소를 사용하며 실제 Producer Lock을 받을 수 없다. 반입 경로에서 승인을 발행하거나 통계 자격을 부여하지 않는다. 실제 수신본도 유효 노출과 연구 분석 범위가 별도로 확인되기 전까지 통계 비적격으로 남는다.
- 큰 파일은 1 MiB 단위로 해시하고 옮긴다. JSONL은 레코드 단위로 읽고 검증에 필요한 참조만 프로젝트 내부 임시 SQLite에 저장한다. 작은 제어 JSON에는 4 MiB, JSONL 한 레코드에는 1 MiB 한도를 둔다. 영상과 JSONL 파일 전체에 같은 한도를 적용하지 않는다. 승인된 Pilot·출처별 격리 저장소에서 원본 파일과 봉인 바이트의 누적 합계를 2 GiB로 제한한다. 수신 파일과 검증 작업 공간은 저장 공간이 추가로 필요하다.
- 봉인과 파일 바이트·유형·해시가 맞아야 저장한다. 심볼릭 링크, 경로 이탈, 미선언 파일, 중복 영상 역할, 다른 Run/Attempt/Frame 참조, PTS 불일치를 거부한다. 임시 검증본을 원자적으로 봉인하며, 같은 ID와 같은 봉인은 재검증 후 기존 경로를 반환한다. 같은 ID에서 다른 봉인은 충돌이다.
- `--pilot-evaluation-root`는 기존 대시보드의 `verification` 모드에서만 사용한다. 인증된 `/api/pilot/<run>/<attempt>/<sha>`에서 역할·길이·SHA와 상태를 조회하고, `/artifacts/<declared-relative-path>`에서 Range를 요청할 수 있다. `/frames/<world_frame>`은 정확한 프레임과 실제 적용된 이전 Prediction을 준다. 기존 검수 저장소 및 Expert 승인·발행 경로와 분리한다.

## 실행과 실제 확인 범위

아래 명령은 격리 작업 트리에서 실행한다. 실행 전에 [승인 루트 설정](PHASE6_DATA_WAVE3.md#실행-명령)에 따라 `EVO_PHASE6_DATA_ROOT`를 내보낸다. 사용한 원본 W3 합성 입력은 그대로 두며 새 Fixture 디렉터리에서 생성한다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
qa="$root/.phase6-data-w3-transfer/live-pilot/contract-fixtures/example"
test "$(realpath -m -- "$qa")" = "$qa"
mkdir -p "$qa/evaluation"
seal=$(bash Data/phase6_run.sh Data/tests/phase6_live_fixture.py "$qa/staging" --large)
bash Data/phase6_run.sh Data/phase6_live.py "$qa/staging" "$qa/evaluation" "$seal"
bash Data/phase6_run.sh -m unittest discover -s Data/tests -p test_phase6_live.py -v
```

직접 생성한 명시적 CPU Fixture에서 관측 JSONL 4,506,968 B, MP4 8,415,487 B, 전송 합계 12,942,359 B를 사용했다. PTS 5개와 원본 World Frame 매핑, 인증 후 파일 5,000,000 B 지점의 Range, 무인증 차단, Frame의 실제 적용 Prediction, 경량·부분·누락 상태, 실제 봉인 충돌·파일 변조 및 누적 예산 차단을 검증했다. 정식 SIM 최종 명세와 실제 원본을 받은 뒤 봉인 및 원본 Adapter와 PTS를 다시 검증해야 한다. 이번 결과는 실제 CARLA 재생·공식 평가·연구 통계의 완료 근거로 사용하지 않는다.

## SIM 원본 봉인 작업본과 CPU 샘플 대조

SIM 작업본은 `manifest.json`에 `schema=phase6/v0.1`, `bundle_type=sim_evaluation_attempt/v1`, `data_role=evaluation_only`를 기록한다. 실제 실행용 출처 값은 `carla_evaluation`이다. 현장 시험 전 전달된 두 샘플의 출처는 모두 `cpu_contract_fixture`다. `Data/phase6_sim_export_check.py`는 수신 원본을 읽고 파일명·역할·길이·SHA-256을 확인한 임시 사본에서 참조를 대조한다. 작업 폴더는 검증 후 정리되고, 이 명령에는 평가 등록·브라우저 제공·승인 기능이 없다.

| 범위 | 확인한 SIM 파일 및 의미 |
| --- | --- |
| 평가와 원본 결과 | `run.json`, `attempt.json`, `outcome.json`, `official/checkpoint_endpoint.json`. Batch·Run·Attempt·Route를 대조하고, outcome의 파일 크기·SHA와 공식 JSON 내부의 Route 기록을 비교한다. |
| 경량 기록 | `phase6/manifest.json`, `phase6/status.json`, `phase6/{observations,predictions,controls,exposures,official_events}.jsonl`. 내·외부 Manifest 및 각 행을 대조한다. 정상 수집에서도 기록 0건인 스트림은 파일 없이 `no_records`다. |
| 영상 및 상세 증거 | `phase6-evidence/status.json`의 Schema는 `phase6/evidence-v1`이다. `signals.jsonl`의 사건과 `clips.jsonl`의 클립·PTS, `clip-jpeg.jsonl`의 원본 목록과 `clip-jpeg/<clip_id>-<world_frame>.frame`을 구분한다. 전체 영상은 `reference.json`, 두 JSONL 인덱스, `reference.mkv`, `reference-jpeg/<world_frame>.jpg`를 쓴다. 이벤트 MKV는 `<clip_id>.mkv`다. |
| 미포함 기록 | `drops.jsonl`은 SIM 문서에 있으며 수신된 두 샘플에는 없다. 정확한 역할 값과 `missing_error`를 포함하는 예외 조합은 최종 봉인으로 검증한다. |
| 적용 Control | 수신 CPU 샘플은 `reference.prediction_id`를 제공한다. DATA 전체 Control 검증이 요구하는 `reference.provenance`는 이 샘플에 없다. 읽기 전용 확인은 원본을 보존하며 Control 생성·적용 ID, Frame, Prediction ID·나이 및 영상과의 연결을 검사한다. 출처 필드에 대한 전체 검증은 보류한다. |

수신 위치는 승인 프로젝트 안 `.phase6-data-w3-transfer/reference/sim-live-export-cpu-golden`이다. 아래 해시는 DATA에서 받은 바이트 기준으로 계산했다. 실제 CARLA 송신자 확인에는 별도의 Producer 커밋과 신뢰 경로로 받은 봉인 SHA가 필요하다. 두 CPU 샘플의 공식 평가·최종 연구 통계·Expert 자격은 모두 비적격으로 유지했다.

| CPU 샘플 | Manifest SHA-256 | 실제 확인 결과 |
| --- | --- | --- |
| Full, Route 27529 | `e92351250aa76bdea198de9f38861dbb05f93036497b74a72b61a911fe1b0f71` | 39개·199,291 B. 부분 상태 클립 2편에서 패킷 3개씩, 전체 기준 영상에서 12개를 검증했다. Matroska의 MJPEG 패킷 SHA가 원본 JPEG와 같고 인코딩 PTS, World Frame, Observation, 적용 Prediction이 일치했다. |
| Light, Route 25975 | `ad35db41ed87feec15a141ec652176c4bf736677351d1d645eaad21f4a588384` | 9개·43,281 B. 영상 `not_requested`, 노출과 공식 이벤트 `no_records`를 확인했다. |

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
golden="$root/.phase6-data-w3-transfer/reference/sim-live-export-cpu-golden"
scratch="$root/.phase6-data-w3-transfer/runtime/tmp"
bash Data/phase6_run.sh Data/phase6_sim_export_check.py "$golden/000001-00000000000000000000000000000001" \
  --expected-sha256 e92351250aa76bdea198de9f38861dbb05f93036497b74a72b61a911fe1b0f71 --scratch "$scratch"
EVO_TEST_SIM_NATIVE="$golden" EVO_TEST_RAW="$root/Collected_Data/raw/ef5137e30b5b4cc1862ff1917a83bfac" \
  bash Data/phase6_run.sh -m unittest discover -s Data/tests -v
```

최종 SIM Export 커밋·공식 CPU 샘플·실제 Smoke의 봉인을 수신하면 원본 예외 상태, 센서와 제어 출처, 공식 이벤트 메시지 집계, 동일 ID 충돌 및 누적 Pilot 예산을 최종 계약과 맞춘다. MJPEG/Matroska의 실제 브라우저 재생과 인증된 Range는 원본 매핑을 보존하는 조회 방식으로 별도 확인한다. 기존 W3 합성 봉인과 DATA 전송 봉인 초안은 기존 경로에서 사용한다.

## 실제 Set A 인프라 오류 반입

`EDFW-P6-W3-DATA-SET-A-INFRA-INTAKE`는 동결 SIM Producer `0775cfc3edc5b6aa75593599bd1e5e73f17abd7e`의 Set A 경량 실행 배치 `aa18f4a3572a484bbd5fa5b64c0a0de7`에서 받은 오류 Attempt 2건을 DATA 검증 저장소에 등록한다. 동결 계약 문서 SHA-256은 `1d8711cc373896e1e32b29e3c41580b5cd03f8c6afeb4930d3b5631fe31ff201`이다.

| Route | Evaluation Run | 물리 Attempt | 송신 Manifest SHA-256 |
| --- | --- | --- | --- |
| 27529 | `76a878d7373d5cf1811ef93df9015fa8` | `000001-024f397619604905b9927e894d7259c5` | `24ffe5cd4efa1df0fd5f51d749456dd8c1f073060c3e38b377408cfe3e117680` |
| 25975 | `30ed3f6c44f45be0abbca1f1c634fe70` | `000001-592c4ce070bf45d78e428ef006b0cc64` | `5f19c05c47f624e8ac74ae4dce49b726047cfd83caaa3aaabf2ee139538843d7` |

각 Attempt의 네 파일은 총 4,012 B다. 봉인 `manifest.json`과 `run.json`, `attempt.json`, `outcome.json`이 `native-infra/<batch>/sealed/<run>/<attempt>/bundle`에 동일 바이트로 남는다. DATA 영수증과 Producer lock은 `bundle` 상위에 저장한다. 송신 경로의 Manifest SHA와 외부 lock SHA를 각각 검증하며 lock은 동결 Producer, 출처, 봉인 SHA·바이트, Batch·Run·물리 Attempt·Route에 결합한다. 같은 ID와 같은 봉인·lock으로 다시 호출하면 기존 영수증을 반환한다. 다른 봉인, 다른 Run, 변조, 경로 이탈 및 2 GiB 누적 한도 초과는 거절한다.

실제 `attempt.json`의 Route 필드는 `route`다. 봉인의 `route_id`와 원본 배치의 노선 순서에 대조한다. `outcome.json`의 `infrastructure_error`와 사유 `missing_or_ambiguous_official_checkpoint`, 계측의 `capture_manifest_missing`, 영상의 `not_requested`를 각각 보존한다. 공식 `_setup_simulation`의 180초 CARLA RPC 타임아웃은 Manager가 제공한 독립 근거로 구분해 표시한다. 공식 점수, 영상, Frame, Exposure는 원본에 없으며 각각 누락으로 조회된다. 공식·공개·연구 통계와 Expert 적격은 모두 false다.

별도 Expert 검증 루트가 있는 경우 기존 앱의 `verification` 모드와 `--pilot-native-infra-root`를 함께 지정한다. 인증 후 `GET /api/pilot/batches/<batch>`는 원본의 노선 순서, 수신 완료 상태, 오류 Attempt 수와 개별 조회 링크를 반환한다. 개별 조회는 실패 및 결측 사유와 네 원본 JSON의 인증된 링크를 제공한다. 프레임·미생성 미디어 조회는 404다. 이 분기는 실제 경량 인프라 오류 전용이다. 계측이나 영상이 포함된 실제 평가는 별도의 역할과 참조 처리가 필요하다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
transfer="$root/.phase6-data-w3-transfer"
batch=aa18f4a3572a484bbd5fa5b64c0a0de7
bash Data/phase6_run.sh Data/phase6_native_infra.py \
  "$transfer/incoming/sim-smoke-aa18f4a3-27529" "$transfer/live-pilot/native-infra/$batch" \
  24ffe5cd4efa1df0fd5f51d749456dd8c1f073060c3e38b377408cfe3e117680 \
  --producer-lock "$transfer/live-pilot/native-infra-attestations/$batch/27529.json" \
  --producer-lock-sha256 ee19c9e1c0f866a85a0898fa027bb89d64596546b64c09ffdff4252b6112c72d
EVO_TEST_SIM_INFRA=1 EVO_TEST_SIM_NATIVE="$transfer/reference/sim-live-export-cpu-golden" \
  EVO_TEST_RAW="$root/Collected_Data/raw/ef5137e30b5b4cc1862ff1917a83bfac" \
  bash Data/phase6_run.sh -m unittest discover -s Data/tests -v
```

## 기록이 있는 SIM 원본과 재생 검증

`EDFW-P6-W3-DATA-LIVE-CAPTURE-COMPAT`는 별도 작업 트리 `.phase6-data-native-capture`를 사용한다. `Data/phase6_native_capture.py`는 SIM 동결 Export의 `sim_evaluation_attempt/v1`을 원본 경로 그대로 보관한다. `run.json`, `attempt.json`, `outcome.json`, 공식 평가 JSON, `phase6/`와 `phase6-evidence/`가 포함된 경우 송신 바이트와 SHA-256을 유지한다. Producer 검증기 아카이브 SHA를 확인하고 내부 임시 위치에서 커밋 `0775cfc3`의 `phase6_export.py verify`를 매번 최초 반입에 실행한다. 배치 상한은 2 GiB이며 스트리밍 복사와 JSONL 행 단위 읽기를 사용한다. 파일 및 역할 상한은 동결 SIM 계약을 따른다. `drops.jsonl`의 역할은 동결 코드에서 확인한 `capture_drop_journal`이다.

CPU 계약 샘플과 실제 주행은 `native-capture/cpu`와 `native-capture/carla` 저장소에 구분한다. CPU는 송신 SHA와 `--allow-fixture`에 해당하는 모드로 검증하며 실제 Producer lock을 받지 않는다. 실제 주행은 승인된 incoming 경로와 독립 Producer lock이 필요하다. lock은 `schema=phase6-data-native-capture-lock/v2`, Producer 커밋, 출처, 봉인 SHA·길이 및 Batch·Run·Attempt·Route를 묶는다. 실제 인프라 오류 전용 저장소는 기존 경로로 이용한다. 원본 공식 점수와 Producer의 공식 결과 적격 필드를 보존하며 DATA 검증 레코드의 공개·연구 통계 및 Expert 적격은 false다. Dev10 연구 편입은 별도 판단이다.

봉인 바깥의 읽기 전용 SQLite 인덱스를 사용한다. 기존 Dashboard의 `verification` 모드 및 `--pilot-native-capture-root`에서 아래 조회를 제공한다. 세션 인증을 사용하며 원본 및 파생 영상의 Range를 허용한다. 목록은 기본 50건, 최대 100건 단위다.

| 경로 | 조회 내용 |
| --- | --- |
| `/api/pilot/native-captures` | 수신 Attempt, 출처, 적격 상태 및 조회 링크 |
| `/api/pilot/<run>/<attempt>/<sha>` | 공식 결과·계측·증거의 상태, 누락 사유, 원본 목록 |
| 위 경로 + `/events` 또는 `/videos` | 원본 공식 이벤트와 신호를 동일 Event ID로 조회하거나 검증된 영상과 PTS 링크 확인 |
| 위 경로 + `/timeline/<video>/<pts>` | 원본 영상의 정확한 PTS, 실제 World Frame와 적용 Control 참조 |
| 위 경로 + `/frames/<world_frame>` | 실제 관측, 같은 Frame의 Control·Prediction 및 그 Control이 참조한 Prediction |
| 위 경로 + `/artifacts/<path>` 또는 `/browser-videos/<video>` | 원본 파일 또는 H.264 파생 파일. 미생성 파일·Frame은 404 |

`Data/phase6_capture_browser.py`는 검증된 원본 MKV를 읽어 기존 관측마다 H.264/MP4 프레임을 하나씩 생성한다. PyAV로 원본과 출력의 실제 PTS를 다시 읽어 원본 맵과 대조한다. 파생은 봉인 밖에 두고 원본 영상 및 Manifest SHA, 원본 타임라인 SHA와 파생 SHA를 연결한다. 재생 편의를 위한 보간이나 시간 조정은 적용하지 않는다. 동일 봉인·영상의 파생은 기존 결과를 재사용한다. 재생 가능한 상태의 원본에서 수동으로 실행하는 CPU 작업이다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
transfer="$root/.phase6-data-w3-transfer"
golden="$transfer/reference/sim-live-export-cpu-golden"
store="$transfer/live-pilot/native-capture/cpu/compat-20261201"
bash Data/phase6_run.sh Data/phase6_native_capture.py \
  "$golden/000001-00000000000000000000000000000001" "$store" \
  e92351250aa76bdea198de9f38861dbb05f93036497b74a72b61a911fe1b0f71
bash Data/phase6_run.sh Data/phase6_capture_browser.py "$store" \
  98628ac9d4b856b19e4322502790735b 000001-00000000000000000000000000000001 \
  e92351250aa76bdea198de9f38861dbb05f93036497b74a72b61a911fe1b0f71 reference
EVO_TEST_SIM_INFRA=1 EVO_TEST_SIM_NATIVE="$golden" \
  EVO_TEST_RAW="$root/Collected_Data/raw/ef5137e30b5b4cc1862ff1917a83bfac" \
  bash Data/phase6_run.sh -m unittest discover -s Data/tests -v
```

Full CPU 원본 207,674 B와 Light 46,379 B를 수신했고 Full의 PTS 18개를 원본과 파생에서 각각 확인했다. Full 기준 영상 250 ms는 실제 World Frame 205와 동일한 관측·적용 Prediction으로 연결된다. Light는 영상 미요청이며 Frame 조회에는 원본 캡처가 있다. 실제 CARLA 캡처, 신규 멀티카메라 모자이크와 Windows 브라우저는 실제 번들 수신 후 검증 항목이다.

Linux Chrome 143은 별도 프로필에서 시작 중 종료 코드 133으로 중단돼 브라우저 seek를 확인하지 못했다. 원본 MKV와 파생 MP4에는 인증된 HTTP Range와 실제 디코드 PTS 대조를 수행했다. 검증 앱은 운영 프로세스와 분리된 저장소와 임시 Expert DB를 사용했다.

## SIM 영상 계층과 6카메라 상세 팩

`EDFW-P6-W3-DATA-VIDEO-TIERS`의 작업 트리는 `.phase6-data-video-tiers`다. 기존 `0775cfc3`용 봉인과 영수증을 사용하던 경로를 유지한다. `a669be49` CPU Fixture에는 동일 리비전의 동결 SIM 검증기를 사용하며, 이 검증기는 영상 계층의 구성과 상태를 다시 계산한다. 검증기는 역할별 길이·해시, World Frame, 실제 센서와 제어의 시각, 중복 프레임, 누락 타일, calibration, 내부 JPEG 및 lossless RGB의 길이·해시를 확인한다. DATA는 2 GiB 누적 한도, Producer의 역할별 크기 한도, 동일 ID 봉인 충돌을 적용한다. 기존 Full CPU와 영상 계층 CPU 표본은 같은 Run·Attempt에 서로 다른 SHA를 제공하므로 각각의 CPU 검증 저장소에 둔다.

| 역할 | 기존 검증 앱의 조회 |
| --- | --- |
| `route_overview_video` | `/videos` 역할 및 `/timeline/route_overview/<pts>`. 원본 모자이크 타일별 관측 또는 누락과 World Frame 링크를 제공한다. |
| `event_clip_video` | 같은 이벤트의 전방 카메라 영상과 해당 영상의 독립 PTS를 제공한다. |
| `full_reference_video` | 전체 전방 카메라 영상과 독립 PTS를 제공한다. |
| `six_camera_event_pack` | `/events`에서 이벤트별 `/camera-clips?event=…`로 이동한다. 각 팩의 Frame, 길이, SHA·calibration과 정지 카메라 JPEG를 조회한다. 누락된 카메라 JPEG는 404다. |

프레임 조회는 같은 tick의 실제 적용 Control과 해당 Prediction을 연결한다. 상세 팩이 별도로 보존한 현재 생성 Prediction도 원래 필드로 제공한다. ZIP은 인증된 원본 다운로드로 제공하고, JPEG 미리보기는 봉인된 ZIP의 선언된 항목을 읽어 길이·해시를 다시 대조한다. 영상 파생본은 원본 봉인 밖에 두고 재디코딩한 PTS와 프레임 수 및 대응 픽셀을 확인한다. 이 조회 경로에 연구자 판단을 쓰는 기능은 연결하지 않았다.

CPU 검증 경로는 아래와 같다. 브라우저 확인에 운영 서비스 또는 운영 DB는 사용하지 않는다.

- 반입 스테이징 `.phase6-data-w3-transfer/live-pilot/native-video-tiers-staging/cpu-a669be49`
- 검증 앱의 `--pilot-native-capture-root` `.phase6-data-w3-transfer/live-pilot/native-capture/cpu/video-tiers-a669be49`
- 검증 Run `98628ac9d4b856b19e4322502790735b`, 물리 Attempt `000001-00000000000000000000000000000001`, Manifest `56c78527b4b85d62a6bf3ef227c51ab83737e89fd32a7b6f95c223e72e7ff4a8`
- Windows 재현에는 위 스토어를 지정한 `--purpose verification` 앱, 독립 임시 Expert 루트, 검증 전용 로그인, 승인된 HTTPS 접속이 필요하다. 브라우저에서 인증한 뒤 `/api/pilot/<run>/<attempt>/<sha>/videos`의 `browser_url`을 열고 0.250초로 이동한다. `timeline/route_overview/250`은 World Frame 205를 반환한다. `camera-clips`에서 Frame 205의 `rgb_2` 이미지와 `rgb_6` 누락을 대조한다.
- Linux Firefox 136의 검증은 독립 프로필과 루프백 앱에서 실행했다. Chrome과 Windows는 이 결과의 적용 웹 환경에 포함되지 않는다. 실제 CARLA 캡처는 신뢰받은 Seal과 Producer lock을 받아 별도로 검증한다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
transfer="$root/.phase6-data-w3-transfer"
EVO_TEST_VIDEO_TIERS="$transfer/live-pilot/native-video-tiers-staging/cpu-a669be49" \
  EVO_TEST_SIM_NATIVE="$transfer/reference/sim-live-export-cpu-golden" EVO_TEST_SIM_INFRA=1 \
  EVO_TEST_RAW="$root/Collected_Data/raw/ef5137e30b5b4cc1862ff1917a83bfac" \
  bash Data/phase6_run.sh -m unittest discover -s Data/tests -v
```

### Dashboard 평가 검수 화면

`EDFW-P6-W3-DATA-NATIVE-REVIEW-PAGE`에서 기존 Dashboard의 **평가 검수** 메뉴를 기존 `/evaluation-review` 화면에 연결했다. 격리 앱에 구성된 저장소에 따라 CPU·실제 캡처, 실제 인프라 오류, 합성 검수가 같은 목록에 표시된다. 기존 합성의 `?run=…&attempt=…&sha=…` 주소를 계속 사용한다. Native 상세 주소에는 `source=native`와 정확한 Run·물리 Attempt·봉인 SHA가 포함된다.

영상 선택과 사건·World Frame 이동은 기존 HTML 영상 Player와 Phase 5.1.1에서 쓰는 표시 PTS 매핑을 사용한다. 전방 사건 클립과 Full Reference, 전체 모자이크의 타임라인은 각각 원본 맵을 사용한다. 영상 변경 직후 늦게 도착하는 표시 프레임이 사용자가 마지막으로 선택한 Frame을 덮지 않도록 표시 동기화를 제한한다. 같은 Frame의 실제 적용 Prediction·Control과 현재 생성 Prediction은 별도 항목이다. 팩에서 증거 Frame을 선택하면 영상과 관측이 함께 이동하고, 누락 타일과 카메라는 원본 상태대로 표시된다. 원본 MKV와 ZIP·Calibration은 인증 후 열린다.

격리 앱은 `--purpose verification`과 임시 Expert 루트 및 검증 전용 로그인으로 실행한다. 시험에는 다음 세 저장소를 지정했다.

- `--pilot-native-capture-root`에 `.phase6-data-w3-transfer/live-pilot/native-capture/cpu/video-tiers-a669be49`
- `--pilot-native-infra-root`에 `.phase6-data-w3-transfer/live-pilot/native-infra/aa18f4a3572a484bbd5fa5b64c0a0de7`
- `--evaluation-root`에 `.phase6-data-w3-transfer/wave4/chrome-02/evaluation`

Firefox에서 Dashboard 로그인 → 평가 검수 → Route 27529 CPU 자료를 열고 차량 충돌 버튼을 선택한다. 오버뷰의 0.250초, World Frame 205, 적용 `pred:11`·`ctl:12`, `rgb_6` 누락에 이어 네 영상 유형의 이동을 확인한다. 상세 팩의 Frame 210을 선택하면 0.500초와 `ctl:22`가 표시된다. 목록으로 돌아가 실제 오류 2건의 미요청 상태 및 합성의 기존 주소를 확인한다. Native 자료는 조회 전용이고 평가 점수·연구 통계·Expert 승인 상태는 원본 정책을 따른다. Windows는 승인된 격리 HTTPS 접속이 준비되면 같은 순서로, 실제 CARLA 자료는 신뢰받은 봉인과 Producer lock이 제공되면 별도로 검증한다.

### 실제 Native Capture Producer 확인

`EDFW-P6-W3-DATA-PRODUCER-ATTESTATION` 이후 실제 Native Capture의 검증기는 송신 측에서 별도로 확인한 **Producer lock SHA-256**과 lock의 정확한 커밋으로 결정한다. 허용 커밋은 `0775cfc3edc5b6aa75593599bd1e5e73f17abd7e`, `a669be49d53a535913431020c62f9d2d333f403b`, `92855c8a5f31e7f1e0ec3358e84430c77dddd237`다. 동결 아카이브의 SHA와 내장 Git HEAD, 고정 파일 목록을 검증하고, 원본 Run에 기록된 계측 해시를 선택한 아카이브의 **해당 리비전 파일**과 대조한다. 같은 `a669be49` 소스의 Light와 Full은 같은 검증기로 처리한다. 영상 포함 여부는 기록 모드와 필요한 해시 항목을 확인하는 데 사용한다.

`phase6-data-native-capture-lock/v2`에는 다음 항목이 모두 필요하다.

| 항목 | DATA가 대조하는 값 |
| --- | --- |
| `schema`, `producer_commit`, `source_kind`, `bundle_type` | v2 스키마, 허용 목록의 40자리 전체 커밋, `carla_evaluation`, `sim_evaluation_attempt/v1` |
| `manifest_sha256`, `bundle_bytes`, `run_sha256` | 송신 봉인 SHA, Manifest 포함 바이트 합, 원본 `run.json`의 선언·실측 SHA |
| `evaluation_batch_id`, `evaluation_run_id`, `attempt_id`, `route_id` | 원본 봉인 범위 및 Run의 Batch |
| `run_sources.baseline_sha256`, `run_sources.probe_sha256` | 원본 Run의 값과 동결 baseline·`sitecustomize.py` 파일의 SHA |
| `run_sources.phase6_observer` | 계측 활성 모드에서는 `hooks_sha256`, `records_sha256`. 미사용이면 `null` |
| `run_sources.phase6_evidence`, `run_sources.phase6_video_tiers` | 활성 모드에서는 원본 Run의 해당 `sources` 파일명→SHA 객체. 각 그룹을 요청하지 않았으면 `null` |

독립 전달된 Manifest SHA와 lock SHA를 각각 `Data/phase6_native_capture.py`의 위치 인수와 `--producer-lock-sha256`에 사용한다. `--producer-lock`은 봉인 밖의 파일을 가리킨다. 일치 확인 뒤 원본을 재검증하고, 영수증에는 정확한 검증기 커밋·아카이브 SHA·lock SHA가 남는다. 후속 커밋은 Manager가 승인한 동결 아카이브·파일 범위·SHA 대조가 완료될 때 허용 목록에 추가한다.

기존 실제 Set A 오류 영수증 두 건은 기존 인프라 저장소와 v1 lock을 사용한다. CPU Fixture는 고정 원본 Run 해시로 검증기를 선택한다. 새 CPU Fixture Run은 `--fixture-verifier`로 허용 커밋을 지정하며 CPU 전용 저장소와 출처를 유지한다. 정확한 리비전 교차 시험에는 두 동결 SIM의 `check_producer`, DATA v2 lock의 양성·음성 검사, 기존 오류·CPU 영수증 재조회와 동일 봉인 재시도를 사용했다.

#### `92855c8a` 정차 근거 Producer

승인 참조 `.phase6-data-w3-transfer/reference/sim-stop-provenance-92855c8a`에서 348,160 B 동결 아카이브, 내장 Git HEAD `92855c8a5f31e7f1e0ec3358e84430c77dddd237`, SHA-256 `344cdd6ba1783dea4025ddd9ae752c6f970d759d0d422bffbd0852e1d4d91190` 및 소스 21개를 대조했다. 이전 동결본과 비교해 `phase6_export.py`, `phase6_export_validation.py`, `phase6_hooks.py`, `phase6_records.py`의 변경도 확인했다.

세 리비전의 baseline·probe 파일 SHA가 같다. Baseline의 정확한 리비전 선택은 독립적으로 전달된 lock SHA와 lock의 전체 커밋으로 확인한다. Light는 관측 해시, Full은 해당 증거·타일 설정의 소스 해시까지 대조한다. `92855c8a` SIM 검증기의 레거시 호환 결과에는 이전 Producer의 출처가 유지된다. DATA의 실제 반입은 선택한 lock 커밋의 소스와 정확히 일치해야 하며, 다른 리비전의 관측 해시를 호환성 허용 목록으로 대신할 수 없다.

추가된 `ego_pose.snapshot_velocity`는 선택 필드다. 격리 CPU Fixture에서 동일 World Frame의 Ego Actor ID, 두 시계, CARLA 월드 축, m/s 값 또는 명시적 결측을 검증했고, 원본 값은 파생 Frame 조회에서 그대로 반환됐다. 변조한 Frame 시각·Actor·결측 사유는 거절됐다. 공식 CARLA 번들이 전달되면 독립 v2 lock과 원본을 별도로 검증한다.

### 영상과 동기화되는 물리량 및 이벤트 시점

`EDFW-P6-W3-DATA-NATIVE-TIMESERIES`는 기존 **평가 검수** 상세 화면과 Player를 사용한다. 영상의 표시 PTS가 가리키는 World Frame을 선택하면 프레임 상세와 물리량의 선택선이 함께 이동한다. 물리량과 이벤트 표시는 시뮬레이션 시간 기준이다. 원본 영상이 없는 구형 봉인에서 첫 계측 구간의 Frame을 직접 선택할 수 있다.

인증된 `GET /api/pilot/<run>/<attempt>/<sha>/series`는 `start_frame`, `end_frame`, `offset`, `limit`, 선택적 `event_id`를 받는다. Frame 구간 최대 600개, 페이지 최대 100개, 이벤트 시점 반환 최대 128개, 인덱스 조회와 응답에 기존 페이지 바이트 제한을 적용한다. 기본 구간과 UI의 인접 구간은 최대 96 Frame 번호다. 같은 봉인·Attempt의 관측, 적용 Control, 이벤트 및 필요한 팩을 읽기 전용 인덱스에서 조회한다. 노출 행은 봉인에 연결된 원본을 읽어 처음 확인된 활성·노출 기록만 사용한다. 화면은 같은 구간과 이벤트의 페이지를 재사용한다. 시뮬레이션·주행 기준 시계와 World Frame이 맞는 측정만 함께 표시하며, 다른 이벤트나 봉인으로 넘어간 뒤 도착한 응답은 화면에 반영하지 않는다.

| §64 물리량 | 출처와 적용 조건 |
| --- | --- |
| Ego 속도 | `ego_pose.snapshot_velocity`의 CARLA World XYZ 벡터 크기, m/s. 같은 Frame의 두 시계와 동결 WorldSnapshot 출처 확인 필요 |
| 목표 속도 | 실제 적용 Control의 Controller `reference.target_speed_mps`, m/s |
| 관련 Actor 속도 | 선택 이벤트에서 Actor 하나가 식별되고 동일 관측의 상세 팩에 CARLA World XYZ 속도가 있을 때 벡터 크기, m/s |
| 차체 간격, TTC | 같은 차로 종방향 차체 간격 m와 Producer TTC s. 해당 Actor의 같은 Frame에 적용 가능한 Level B 신호가 필요 |
| 조향, Throttle, Brake | 같은 Frame의 실제 적용 Control 행에 해당 값이 있을 때 원본 무차원 값. 실제 0은 0으로 표시 |
| Headway, 가속도, Jerk, 횡방향 추종 오차, 경로 진행률 | 현재 계약에서 검증된 Frame별 값 없음. 각 항목에 결측 사유 표시 |

시나리오 활성과 노출 시작은 각 상태를 처음 확인한 원본 Exposure 기록으로 표시한다. 후보, 감지, 회복 후보와 종료는 해당 Producer 신호의 시점이다. 종료 사유가 `recovery_confirmed`일 때 회복 확인도 함께 표시한다. 공식 실패의 발생과 최초 관측은 서로 다른 시각 근거로 보존한다. 같은 시각의 관측 Frame이 확인되지 않으면 탐색을 제공하지 않는다. 위험 신호와 속도의 결측에는 선을 잇거나 보간하지 않는다. World X/Y의 실제 Ego 위치와 `tfv6_plan_ego`의 적용 공간 경로·시간별 Waypoint는 별도 그림이다. 검증된 Expert 경로, 미래 실제 궤적 및 도로 경계가 제공될 때까지 이 그림에는 해당 데이터를 추가하지 않는다.

### 실제 평가 배치 요약

`EDFW-P6-W3-DATA-EVALUATION-OVERVIEW`는 §60의 분모와 출처를 기존 **평가 검수** 메뉴에 표시한다. 실제 평가 배치와 CPU·합성 검증 자료는 같은 메뉴의 서로 다른 목록에서 연다. 기존 상세 링크에는 원래 Attempt의 Run ID, 물리 Attempt ID, Manifest SHA가 유지된다.

- `GET /api/evaluation-catalog/overview`는 실제 CARLA 배치를 반환한다. `GET /api/evaluation-catalog/overview/<batch>/<run.json SHA-256>`는 해당 Batch·계획의 예정 Route 순서와 Attempt 행을 반환한다. 두 조회는 기존 인증과 기본 50·최대 100건의 페이지 제한을 적용한다. 기존 Attempt 목록 API는 그대로 열 수 있고 `source=verification`은 CPU·합성만 반환한다.
- 배치 묶음은 Batch ID와 봉인의 `run.json` SHA가 모두 같아야 한다. 같은 물리 Attempt의 동일 봉인은 한 번만 세고, 서로 다른 봉인이 충돌하면 공식 집계와 상세 링크에서 제외한다. 첫 시도는 동결 SIM이 생성한 `000001-…`이고 유일한 기록이 있어야 한다. 후속 Attempt는 목록에 보존한다. 후속의 재평가·진단·재시도 목적은 원본에 근거가 없는 경우 미기록이다.
- **예정**은 해당 봉인 Run의 XML 경로 목록이고, **시도**는 그 목록에서 하나 이상의 Attempt를 받은 고유 Route다. **유효**는 동결 SIM이 검증한 실제 최초 Attempt의 공식 결과 수다. **오류**와 **증거 부족**은 같은 최초 Attempt에서 각각 실행 상태와 수집 상태를 센다. 아직 수신하지 못한 Route가 실제로 실행됐는지는 미확인이다.
- 원본 공식 Driving Score와 Route Completion의 평균은 각각 사용 가능한 실제 최초 결과 수와 계획 수를 함께 표시한다. 현재 실제 Set A는 예정 2, 시도 2, 유효 0, 오류 2로 평균의 분모가 0이다. 역사적 답안을 포함한 CPU 계약 자료는 이 수치에 포함되지 않는다.
- Dev10은 동결 프로토콜 SHA와 등록 Route·Town·시나리오·XML SHA를 대조하고, 해당 계획의 분모와 등록 10개 분모를 함께 보인다. 등록 10개에 모두 유효한 실제 최초 결과가 필요하다. 현재 동결 계약에 공식 성공 판정 근거 및 연구 최초 평가를 입증할 자료가 없어 공식 성공률은 미산출이다. 공식 종료 상태나 완주율을 성공률로 대체하지 않는다.
- 예정 시나리오는 봉인 Run의 XML 설명에서 온다. 실제 시나리오 관측과 노출은 별도 필드에서 같은 Attempt의 원본 Exposure를 확인한다. 보존된 노출 상태가 불명확하면 미확인으로 표시한다. 공식 Event 원본 행 수는 증거 정보이며 실행 결과나 시나리오 성공 건수로 사용하지 않는다.

### Native 사건의 자동 진단 근거

`EDFW-P6-W4-DATA-NATIVE-DIAGNOSTIC-EVIDENCE`는 기존 **평가 검수**의 사건 상세에 §65의 자동 진단을 표시한다. SIM `56181c5c`의 `phase6-diagnostic-rules/cpu-v1`은 명시적인 CPU 검증 계약이다. 전달 아카이브의 정확한 SHA-256, 각 원본 Manifest와 합성 입력 및 진단 출력의 SHA-256을 확인한다. 동일 Run·Attempt·Route ID의 세 원본 봉인은 각각 별도의 격리 CPU 저장소에서 기존 동결 SIM 검증기를 통과했다. `case.json`과 `diagnosis.json`은 원본 봉인 밖에 원래 바이트대로 보존한다.

- `GET /api/pilot/<run>/<attempt>/<seal>/diagnosis?event=…`는 등록된 사건의 원본 진단과 검증된 프레임 링크를 반환한다. 기존 인증과 Native Capture 경로를 사용한다. 진단이 없는 기존 사건에는 미제공 상태를 표시한다.
- `/diagnosis/frames/<world_frame>?event=…&sha=…`와 `/diagnosis/source/{case,diagnosis}?event=…&sha=…`는 Event와 정확한 진단 SHA를 추가로 확인한다. 다른 사건, 진단 근거에 없는 Frame, 위조되거나 다른 봉인, 허용되지 않은 경로는 거절한다.
- 일곱 규칙 각각의 §55 14개 필드와 네 판정은 원본 그대로 제공한다. 화면은 관측 사건, 가능한 원인, 사용된 수치와 단위, 지지 및 반대 근거, 적용 조건, 확인 불가 사유를 표시한다. 출처 링크에서 봉인된 원본 또는 SHA가 확인된 합성 입력을 열 수 있다. 합성 입력에 기록된 SIM 경로는 출처 표시이며 원격 경로 접근에 사용하지 않는다.
- 출처의 World Frame, 시뮬레이션·주행 시각, 필요한 Observation·Prediction·Control ID를 원본에 대조한다. 발생 시점과 최초 관측 시점을 별도 버튼으로 제공한다. 근거 버튼은 기존 프레임과 시계열로 이동한다. 선택 영상에 그 Frame의 같은 봉인 PTS가 있을 때 영상 위치도 이동한다. 받은 세 CPU 봉인에는 영상이 없어 프레임과 물리량만 제공한다.

격리 자료를 확인할 때는 각 케이스에 서로 다른 비어 있는 CPU 저장소를 사용한다. 예를 들어 아래 명령은 승인 아카이브에서 `multiple`만 반입한다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
store="$root/.phase6-data-w3-transfer/live-pilot/native-capture/cpu/diagnostic-multiple"
mkdir -p -- "$store"
bash Data/phase6_run.sh Data/phase6_native_diagnostics.py multiple "$store"
bash Data/phase6_run.sh -m unittest discover -s Data/tests -p test_phase6_native_diagnostics.py -v
```

정상 CARLA Pilot의 진단 파생 계약은 공식 payload와 독립 출처를 받아 확인한다. 사람의 판단 쓰기와 Windows 연구자 단말 검증은 별도 범위다.

#### 진단 보고서의 DATA 재계산 검증

`EDFW-P6-W4-DATA-DIAGNOSTIC-REVERIFY`는 SIM `36c34fba714736f75a6828c60b243fb9ac51268c`의 `--verify-report`를 승인 프로젝트 내부 임시 디렉터리에서 실행한다. 450,560 B 아카이브의 SHA-256은 `d1eebd21700b3cb0e02cbf9a6f1d682fb50ad4175fdfed9f4a15beecad7274a0`다. 아카이브 Git HEAD와 파일 경로, 전달 증명의 소스 30개 SHA, 이전 `92855c8a` 캡처 검증 파일 21개의 동일 바이트, 전송된 계약 문서 및 프로젝트 Python 경로를 대조한다. 진단 검증기 선택과 캡처 Producer v2 허용 목록은 독립이다.

세 CPU 사례는 기존에 인증된 Native Capture의 원본, 합성 입력, 전달 JSON을 사용한다. 보고서에 남은 합성 입력의 프로젝트 상대경로는 CPU 바이트 재현용 임시 복사본 안에서만 구성한다. 동결 검증기가 원본·Event·Frame으로 보고서를 다시 계산하고 전달 SHA와 원래 JSON 바이트를 함께 비교한다. 화면에 연결된 기존 원본과 합성 입력 링크의 저장 위치는 그대로다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
capture="$root/.phase6-data-w3-transfer/live-pilot/native-capture/cpu/diagnostic-multiple"
bash Data/phase6_run.sh Data/phase6_diagnostic_reverify.py cpu multiple "$capture" \
  --run 98628ac9d4b856b19e4322502790735b --attempt 000001-00000000000000000000000000000001
EVO_TEST_SIM_INFRA=1 bash Data/phase6_run.sh -m unittest discover -s Data/tests -p test_phase6_diagnostic_reverify.py -v
```

`carla` 모드는 v2 Producer lock에 묶인 기존 격리 Native Capture에서 완료 또는 주행 실패 Attempt의 공식 결과와 Event 저널을 확인한다. 승인 `incoming`에서 별도로 전송한 보고서와 독립 SHA가 필요하다. `phase6-diagnostic-rules/carla-v1`의 동일 봉인·Event·Frame을 요구하며 재계산 성공은 조회 전용 검증 결과다. 기존 인프라 오류 두 건은 진단 검증에서 제외된다. 정상 CARLA 양성은 Pilot 원본과 보고서 수신을 기다린다.

### 실패·위험 검수 대기열

`EDFW-P6-W4-DATA-FAILURE-QUEUE`는 평가 검수 메뉴의 **실패·위험 검수**에서 연다. 인증된 `GET /api/failure-queue`는 원본에 근거한 사건과 경고를 기본 50건, 최대 100건으로 표시한다. Run, 모델, Route, Town, 시나리오, 공식 실패, 진단 경고, 실패 유형, 원인 후보, 심각도, 근거 및 검수 상태를 함께 거를 수 있다. CPU·합성 자료는 자료 출처로 분리한다. 실제 인프라 초기화 오류는 평가 목록과 기존 오류 상세에서 확인할 수 있다.

같은 봉인·Attempt의 동일 Event ID와 Actor가 확인된 경고 생명주기를 한 항목으로 표시한다. 공식 사건에는 같은 Actor와 원본 사건 키가 대조된 Level A 신호를 연결한다. Actor 미확인 신호, 연결 근거가 없는 Level A 신호와 다른 사건의 경고는 독립 항목으로 보존한다. 원본 경고 ID를 받은 경우 그대로 표시하고, 신호 저널에 별도 경고 ID가 없으면 Event ID와 읽기 전용 인덱스 행을 제공한다. 시간·물리량이 없거나 출처가 불충분한 항목에는 미확인 사유가 표시된다. 예정 시나리오는 XML로, 경고가 명시적으로 가리키는 시나리오는 연결된 노출 저널로 구분한다.

대기열 링크는 `/api/failure-queue/replay`에서 Run·Attempt·봉인·Event·Actor·Frame을 대조한 뒤 기존 영상 및 프레임 상세를 연다. 진단이 확인된 경우 그 입력 Frame을 우선 사용한다. 실제 발생이 미기록이면 같은 봉인의 사건 최초 관측 시간을 사용할 수 있다. 해당 Frame의 센서 관측이 누락됐으면 원본 결측 상태를 표시한다. 영상 탐색은 기존 PTS가 있는 Frame에서 이루어진다. 하나의 Event ID 아래의 서로 다른 Actor 그룹이 있으면 구분된 사건 요약과 해당 Frame의 공통 원본 물리량으로 연다.

합성 검수의 기존 append-only 저장소에서 최신 판본을 읽는다. 검수 작성 권한은 기존 기술 검증 설정을 따르며, Native에 연결된 판본이 없으면 미확인이다. 대기열 조회는 기존 Expert 승인과 연구 평가 분모를 변경하지 않는다. 정상 CARLA Pilot의 실제 경고와 공식 실패·진단 조합은 원본 수신 후 확인한다.

### 사건 사이를 이동하고 정상 주행을 비교하기

`EDFW-P6-W4-DATA-REPLAY-COMPARISON`은 **평가 검수** 상세에서 §62의 탐색을 제공한다. **이전 이벤트**와 **다음 이벤트**는 같은 Run·Attempt·Manifest의 검수 항목을 기록 시각 순서로 연다. 첫 항목과 마지막 항목을 표시하며, 조회 중 사용자가 새 항목을 선택하면 마지막 선택을 적용한다. 최초 대기열 링크의 진단 근거 Frame은 유지하고, 사건 탐색 버튼은 발생 또는 검증된 최초 관측 Frame으로 이동한다. 시간이나 PTS가 없을 때는 각각의 누락을 표시한다. **근거 구간 재생**은 해당 사건·Actor의 전방 클립을 처음부터 재생하며, 요청한 주행 시간과 실제 확보 범위 및 누락 사유를 표시한다.

`GET /api/failure-queue/attempt`는 정확한 `run`, `attempt`, `sha`와 기존 페이지 제한을 적용한다. 각 항목을 열 때 기존 `/api/failure-queue/replay`에서 Event, Actor, 그룹, 프레임과 봉인을 다시 확인한다. 모자이크, 두 사건 클립, Full Reference의 PTS와 상세 카메라 팩을 기존 영상·계측 인덱스에서 읽는다.

**정상 주행 비교**에서 별도 Attempt를 명시적으로 선택한다. 인증된 `/api/pilot/<run>/<attempt>/<sha>/comparison`은 참조 Run·Attempt·Manifest를 함께 검증한다. 모델, 평가 계획과 프로토콜, Route·Town·시나리오·XML이 일치해야 한다. 실제 CARLA 비교에는 동결 Producer lock, 일치가 확인된 날씨, 공식 정상 완주 기록, 공식 이벤트와 대조된 완전한 계측, Full 모드의 수집 근거와 완전한 참조 영상이 필요하다. 고정 Bench2Drive `RouteRecord`가 저장하는 공식 위반 항목 12개가 명시적으로 존재하고 각 목록이 비어 있어야 한다. 공식 위반 총수 `num_infractions`는 0 이상의 정수이며 모든 위반 목록 길이의 합과 일치해야 한다. 목록이나 총수의 미기록, 필수 항목 누락, 형식 오류, 총수 불일치, 기록된 위반은 각각 미확인 사유로 표시한다. 기록된 실패나 위험 신호도 기존 비교를 차단한다. 정상 완주 판정은 같은 조건에서 관찰된 참조이며 원인 검증에는 별도의 실험이 필요하다.

양쪽의 World Frame, 시뮬레이션·주행 시간과 PTS를 각 영상의 원본에서 독립적으로 읽는다. 비교 영상에서 프레임을 바꿔도 현재 주행의 위치는 유지된다. 비교 Attempt의 봉인, 원본 영상 SHA, Manifest 및 평가 결과를 확인할 수 있다. 테스트의 정상 참조는 동결 검증기를 통과한 별도 CPU 봉인이며 JPEG부터 합성 표시를 넣었다. 기존 실제 Set A 인프라 오류는 정상 비교의 근거가 될 수 없다. 정상 CARLA 양성 비교와 Windows 연구자 단말 확인은 Pilot 자료 수신 이후에 검증한다.

### 평가 상세의 주행 경로와 계획

`EDFW-P6-W4-DATA-PLANNING-LAYERS`는 §63 / §126을 기존 **평가 검수** 상세에 연결한다. 영상, 사건 또는 실제 World Frame에서 이동하면 같은 관측의 계획과 물리량을 함께 조회한다. 적용 계획, 현재 관측에서 만든 신규 계획, CARLA 월드 관측을 별도 그림으로 표시한다. TFv6 두 그림의 공통 축은 +X 전방, +Y 우측이고 동일 축척을 사용한다. 각 오른쪽·왼쪽 값은 해당 계획 입력 관측의 좌표다. 검증된 변환이 없는 동안 월드 궤적에 겹치지 않는다.

- 적용 Prediction은 같은 봉인의 실제 적용 Control, 원래 Prediction과 입력 Observation을 대조한다. 실제 적용 시점, Prediction 생성과 Control 생성의 순서, Prediction age 및 fresh 상태를 사용한다. Controller 조향 참조는 실제 기록된 입력 modality의 좌표를 사용하며 Throttle·Brake의 실제 적용 목표 속도는 m/s로 표시한다. 내부 추종 목표에 별도 기록이 없으면 미기록이다.
- 월드에서는 선택 시점까지 관측된 Ego만 기본 표시한다. `후향 · 실제 미래 Ego 궤적`을 켰을 때만 같은 봉인의 이후 원본 위치를 최대 96개 조회한다. 선택 Frame이 바뀌면 후향 표시를 해제하고 이전 조회 결과는 폐기한다. 양쪽 Ego 선은 Frame이 끊겼거나 pose가 비어 있으면 이어 그리지 않는다.
- 해시·Route·Town이 일치하는 로컬 고정 XML은 실행 전 정적 경유점으로만 표시한다. 런타임 공식 Navigation Route는 원본이 확보될 때까지 독립 미기록 항목이다. 차로 ID는 식별 정보다. GT Actor는 같은 관측에 정합된 CARLA WorldSnapshot 상세 팩에서만 표시한다. Expert Reference, Actor 예측, 경계 및 위험 영역의 정합 근거가 현재 봉인에 없으면 각 레이어의 미기록 사유를 표시한다.
- 기존 인증 아래 `GET /api/pilot/<run>/<attempt>/<sha>/planning`에서 정적 문맥을 읽는다. `GET …/frames/<frame>?planning=1`은 원본 선택 Frame과 해당 시점의 계획·관측을 제공한다. 후향 조회 `GET …/frames/<frame>/retrospective-ego`는 별도 응답이다. 잘못된 봉인·Frame 또는 미인증 요청은 거절한다.

검증용 비대칭 CPU 봉인 `24c09dcb…`와 Controller 기준 CPU 봉인 `ef3174b3…`에서 각 v2의 Frame 101/102, 관측 102와 후향 102를 원본 좌표·시각·SHA와 대조했다. CPU 봉인은 연구 통계, 공식 평가 및 Expert 승인에서 제외된다. 기존 Set A 초기화 오류에는 동적 경로와 적용 계획·관측을 생성할 자료가 없다. 정상 CARLA Pilot과 Windows 연구자 브라우저의 사용 확인은 실제 자료가 도착한 뒤 수행한다.

### D-010 실제 종료 이벤트와 오프라인 검증기

D-010에서 고정 실행 Producer `92855c8a`의 마지막 Agent 관측 이후 공식 `MinSpeedTest`의 종료 집계가 처음 기록되었다. 정규 검증기가 거절한 해당 봉인은 독립 전달 SHA, 영상·계측 목록 및 v2 실행 Lock을 대조한 뒤 `975027ff`의 오프라인 검증기를 **명시적으로 등록한 Manifest SHA**에만 사용한다. 두 검증기 소스는 같은 동결 실행 아카이브에 전달 patch의 해당 부분을 적용해 재현한 바이트다. 반입 영수증은 실행 Producer·Lock과 오프라인 검증기·패치 SHA를 각각 기록한다.

종료 집계의 시각은 마지막 원래 발생 Frame과 다음 공식 집계 Frame을 구분한다. 이벤트 버튼은 원래 관측 Frame으로 이동하고, 종료 집계 Frame에는 관측·적용 제어·영상 Frame을 추가하지 않는다. 기존 실제 초기화 오류는 별도 Store 및 원본 영수증을 보존한다. D-010은 평가 전용 검증 자료이며 연구 통계·공개·Expert 적격은 별도 승인 근거가 필요하다.

D-011의 Route 25424 보완 기술 실측은 별도 `native-capture/carla/wave3-d011-25424` 저장소에서 확인한다. 봉인 `6969e6a8…`는 같은 `975027ff` 검증기의 적용 범위에 별도 등록하며, 실행 Producer는 `92855c8a`다. D-010의 계획 7건 집계와 검증 묶음은 기존 범위에 둔다.

### Wave 4 Level C 기술 Run 읽기 전용 검수

`Data/phase6_level_c_technical.py`는 승인 inbox의 동결 아카이브와 독립 Manager 파일을 읽고 두 Run을 검증한다. 아카이브를 파일시스템에 풀거나 평가 저장소에 반입하는 단계가 없다.

```bash
bash Data/phase6_run.sh Data/phase6_level_c_technical.py 3255
bash Data/phase6_run.sh Data/phase6_level_c_technical.py 26405 \
  --run 1223a68af928544daed99af2e3636f20 --attempt 000001-8991ea14e9754099b22e496153aa9d5b \
  --seal 34c301a75d9be02f95ddf987d3d2f39c8c2bb790b5dd53f485623824dc89a0bc --world-frame 8452
```

상세 조회에서 `--world-frame`과 `--event ID REVISION` 중 하나를 선택한다. 기술 Run·Attempt·봉인 지문을 모두 지정한다. 봉인 지문은 독립 전달 자료에 기록된 출처 식별이며, 원본 Manifest 전체와 검증기는 이 전달에 포함되지 않았다. 관측과 post-tick 동작 상태의 시계를 분리한다. 공식 사건은 canonical 행 SHA와 ID·revision으로 연결하고 발생과 최초 관측을 따로 반환한다. 종료집계의 관측 결측과 시나리오 귀속 결측을 원본대로 유지한다.

공식 경로 점수는 동일 Run의 checkpoint에서 확인한다. Actor의 이동과 관측된 행동 트리 분기가 보존돼도 실제 적용 Controller/Prediction, 시나리오 노출·성공·실패, 독립 정상 참조와 영상 PTS는 이 계약에서 계속 `null`이다. 기존 Wave 3 영상은 해당 Wave 3 Run·Attempt의 근거로만 사용한다.

정식 공통 프로필은 전체 10개 예정 Route와 물리 Attempt를 확인할 공식 실행 계획, 원본 `sim_evaluation_attempt/v1` 봉인, Count·SHA를 검증할 source manifest와 Event revision을 요구한다. `phase6-data-native-capture-lock/v2`는 기존 기본 계약이다. Level C를 정식 경로에 연결하기 전에 독립 Lock에서 원본 봉인·Run·Attempt·Route·프로필과 등록된 Level C 소스 SHA, 파일 역할 및 sidecar schema를 결합하는 다음 계약을 확인한다. 실제 실행 Producer(`ed8b431b`는 이 기술 Run의 기록값)와 Export/종결 호환 및 sidecar 검증기의 정확한 리비전·동결 바이트를 별도로 검증한다. 정식 Profile에서 공식 Event와 귀속 상태를 확인한 뒤 사건별로 별도 검증한다.

### 공식 최초 Dev10 평가 전용 반입

동결 Producer `4cbad1ec`의 24개 Git 파일, 고정 실행 계획, 독립 D-007 공식 등록과 SIM 배치 Lock을 사용한다. `dev10_first_capture`는 10개 순서가 모두 포함된 계획과 full, 6카메라 모자이크·사건 Evidence, Level C 수집을 요구한다. v2 DATA Lock의 `run_sources`에 두 Level C 파일 SHA 객체를 추가하고, 원본 `run.json` SHA로 프로필 role과 schema를 결합한다. 구형 v2 Lock의 다섯 값은 유지한다.

```bash
transfer="${EVO_PHASE6_DATA_ROOT:?}/.phase6-data-w3-transfer"
bash Data/phase6_run.sh Data/phase6_native_capture.py \
  "$bundle" "$transfer/live-pilot/native-capture/carla/wave4-dev10-first" "$manifest_sha" \
  --producer-lock "$lock" --producer-lock-sha256 "$lock_sha"
bash Data/phase6_run.sh Data/phase6_dev10_level_c.py "$sidecar" \
  --run "$run" --attempt "$attempt" --seal "$manifest_sha" --status-sha256 "$status_sha" \
  --timing-sha256 "$timing_sha"
```

공식 전용 Store는 등록된 배치와 동일 Run SHA의 첫 물리 Attempt 하나씩을 저장한다. 같은 봉인의 재반입은 기존 영수증을 반환한다. 원본 Route 점수·오류·결측 및 연구 통계 제외 플래그를 보존한다. SIM 오프라인 patch는 등록된 원본 Run과 Export 경로를 허용하는 변경이다. DATA는 발행된 봉인을 동결 `4cbad1ec` 검증기의 `verify`로 확인한다.

선택 Sidecar는 봉인 밖에서 독립 전달된 상태 SHA와 저널 SHA를 대조한다. 원본과 일치하는 관측 Frame·시각 및 공식 Event ID·revision·canonical SHA를 집계한다. 드롭·부분 기록과 같은 발생 Frame에서 확인되지 않은 Actor 귀속을 그대로 표시한다. 연구 Encounter 분모, 학습 또는 공개 적격은 이 자료에서 부여하지 않는다.
