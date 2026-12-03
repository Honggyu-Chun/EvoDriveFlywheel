# Phase 6 Wave 3 DATA 반입 및 Feature 교환

`P6-DATA-001/002/004`의 검증용 변경이다. Phase 5.1.1 `ccc84257f26c24b3a5a3731599502ab8c1916496`에서 시작했다. 서버 작업 범위를 적용해 수신 루트를 프로젝트의 `.phase6-data-w3-transfer/incoming`에 두었다. `sim-synthetic-v01`에는 SIM Manifest 및 JSONL 5개, `train-features-v02`에는 TRAIN의 Manifest, 체크섬 목록과 Feature 파일이 들어 있다. 기존 SSH 경로를 이용한 Windows Manager 중계로 두 번들을 받았다. `Collected_Data` 및 운영 대시보드는 이번 반입의 대상이 아니다.

## SIM 번들과 격리 재생 조회

`Data/phase6_ingest.py`는 수신 SHA-256, 파일 종류·크기·SHA-256, 합성 출처, 좌표계, Run·Attempt·World Frame·관측·예측·제어 참조를 확인한다. 유효한 소스 파일은 `.phase6-data-w3-transfer/evaluation/sealed/<run>/<attempt>/`에 동일 바이트로 확정된다. 동일 키와 Manifest 해시의 재반입은 기존 확정 건을 반환하고, 같은 키에서 해시가 달라지면 충돌을 반환한다. 승인된 `phase6/v0.1` 합성 형식만 이 진입점에서 수용한다. 파일당 4 MiB 한도는 소형 교환 형식의 검증 한도다. 실제 Pilot의 미디어 용량과 반입 형식은 Pilot에서 별도로 확인한다.

- 수신한 SIM 자료는 6개 파일, 22,585 B다. Manifest SHA-256은 `69d16396ed04017428e33bcc7a5d3d89822564444a97f453afbc29ca8f57f8dc`다. 관측 5개, 예측 6개, 제어 7개, 노출 4개, 공식 이벤트 1개다.
- 공식 이벤트의 발생 월드 프레임은 12이고 최초 관측 프레임은 13이다. 프레임 11에서 적용한 제어는 50,000 µs 전에 나온 `pred:1`에 연결된다. 같은 프레임에서 새로 생성된 예측도 각자의 참조로 조회된다. 원본 센서 시각 불일치가 기록된 프레임 12에는 Sensor Age를 부여하지 않는다.
- 합성 실행은 연구 통계 및 Expert 편입 비적격으로 표시되고, Expert 발행 경로에 등록되지 않는다. 확인되지 않은 pose·노출·센서·제어 참조는 원본 사유와 함께 유지한다.

검증 앱에서만 `--purpose verification --evaluation-root <격리 evaluation 폴더>`로 읽기 전용 조회를 활성화한다. Phase 5.1.1 `create_app`의 기존 로그인 및 세션 검사를 같은 경로에서 적용한다. `GET /api/evaluation/<run>/<attempt>/<sha>`는 요약, 월드 프레임 시각, 노출과 공식 이벤트를 반환하고, `/frames/<frame>`은 정확한 프레임의 관측, 예측과 제어를 반환한다. 존재하지 않는 Run·Attempt·Frame 또는 달라진 Manifest를 조용히 다른 데이터로 대체하지 않는다. 합성 번들은 영상과 PTS가 없어 `NOT_AVAILABLE`로 표시된다.

Phase 5.1.1 Player와 타임라인 구현은 `Data/web/research.js`에 있다. 실제 Pilot 이후 Player를 연결하려면 같은 Run·Attempt·Manifest에 속한 영상과 PTS → 원본 World Frame 매핑, 실제 센서 시각과 적용 제어 참조가 필요하다. 브라우저에서 Seek와 PTS, 이벤트 경계, 좌표 표현, 인증과 Range를 대조해야 한다.

## TRAIN v0.2 교환

TRAIN 원본 7개 파일, 1,583,239 B를 받았다. `SHA256SUMS` 해시는 `2d105539a54a3d4e880706d6b77575d9e3057b7a92e20927c40ec676e07641ae`다. 원본 고정 LEAD-123D 리비전은 `49565fcf35fd02b03c322a5ab560631b9c706a53`이다. 앵커 30개와 Feature 450개에서 관측 기준 시각과 사건 기준 시각을 검사했다. Feature 값 330개는 원본 근거가 있으며, 120개는 사유가 있는 결측이다. 실측 노출, Encounter, 공식 학습 적격성은 이 표본으로 확정하지 않는다.

DATA의 Wave 2 공식 앵커 4행을 새 `phase6/v0.2` 산출물로 변환했다. 관측 기준은 실제 sync 앵커에서 가져오고 사건 기준은 독립 근거가 없어 `null`과 사유를 기록한다. Wave 2 원본과 인덱스를 보존했다. 공통 `12,800,000 µs` 정상·보정 뷰 두 행의 sync/Ego/전방 RGB는 저장 시각, 원본 행 인덱스 및 SHA-256이 각각 일치한다. Sync UUID는 원본 뷰별 값으로 유지된다.

## 실행 명령

운영 담당자가 승인한 DATA 프로젝트의 실제 절대 경로를 `EVO_PHASE6_DATA_ROOT`로 내보낸다. 실행기는 이 루트 바로 아래의 허용된 Phase 6 작업 트리에서만 실행한다. 프로젝트 루트·작업 트리·런타임·검증 입력에는 직접 경로를 사용한다. Python 실행 파일은 `TFv6/.venv` 안에 준비하고, 검증용 라이브러리는 `TFv6/phase4-local`에서 제공한다. 실행기는 임시 파일을 `.phase6-data-w3-transfer/runtime/tmp`, 캐시를 `runtime/cache`, 설정·상태·일반 출력을 `runtime/config`, `runtime/state`, `runtime/output` 아래로 보낸다. 실행 로그는 `runtime/logs`에 두고 검증 근거는 기존 `proof` 경로에 남긴다. 다른 작업 공간에서 상속된 라이브러리 검색 경로를 이어 쓰지 않는다.

```bash
export EVO_PHASE6_DATA_ROOT='<승인 DATA 프로젝트의 실제 절대 경로>'
cd -- "$EVO_PHASE6_DATA_ROOT/.phase6-data-w3"
bash Data/phase6_run.sh Data/phase6_ingest.py verify
bash Data/phase6_run.sh Data/phase6_ingest.py ingest
bash Data/phase6_run.sh Data/phase6_feature_exchange.py compare-train \
  --train-index-sha256 2d105539a54a3d4e880706d6b77575d9e3057b7a92e20927c40ec676e07641ae
bash Data/phase6_run.sh -m unittest discover -s Data/tests -p 'test_phase6_ingest.py' -v
```

실측 수집분으로 전체 회귀를 실행할 때는 `EVO_TEST_RAW`에 승인 루트 안의 `Collected_Data/raw/<collection_id>` 절대 경로를 지정한다. 실행기는 검증 입력의 실제 위치가 승인 루트 안의 지정 경로와 일치하는지 확인한다. 기존 테스트는 임시 복사본에 판정과 발행을 수행한다. 워크트리의 공식 모델 Config 복사본과 `CARLA/runs/phase5`도 프로젝트 안에 둔다.
