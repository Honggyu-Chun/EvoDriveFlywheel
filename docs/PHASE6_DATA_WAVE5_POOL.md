# Phase 6 Wave 5 LEAD 분모 검증과 통계·검색 준비

`EDFW-P6-W5-DATA-POOL-INGEST`와 `P6-DATA-004/005/006/007`의 독립 준비 범위다. 승인 DATA 프로젝트의 `.phase6-data-w3` 작업 트리에서 Wave 4 `a802cd3378c1b2dae475b30c6c4f9c49858679d1`을 계승한다. 수신과 검증 경로, 실행 로그는 모두 프로젝트 안에 두었다.

## 실제 수신과 분모

`.phase6-data-w3-transfer/reference/train-pool-provenance-v01`의 8개 파일, 804,788 B를 읽기 전용으로 처리했다. Manifest SHA-256 `267368774355314e6c85f35be935c98f4dadbfc488732237ee7499ddb763d914`, SHA256SUMS, 파일 목록·크기·SHA-256과 공식 LEAD-123D 리비전 `49565fcf35fd02b03c322a5ab560631b9c706a53`이 일치했다. TRAIN의 고정 경로 스냅샷에서 온 43개 그룹의 JSON·CSV와 논리 로그·뷰 교집합을 대조했다. 전체 공식 트리를 DATA에서 다시 열거하거나 다운로드한 결과는 없다.

| 집단 또는 값 | 관측 범위 | 수치 |
| --- | --- | ---: |
| 공식 가용 경로 | 43개 시나리오 경로 그룹. 양쪽 뷰가 열거된 논리 로그 | 8,800개 논리 로그 / 17,600개 뷰 |
| 실제 조사 | TRAIN W1 메타데이터 조사 기록. 7개 그룹, 스트림 파일 47개, 지도 헤더 3개 | 9개 논리 로그 / 10개 뷰 |
| W3 카메라 앵커 | 뷰 단위 편의 표본. 동일 논리 로그·관측 시각 쌍은 27개 | 30개 뷰 앵커 / 3개 정상·보정 쌍 |
| W3 센서 시각 | 관측한 시각과 결측 | 유효 321 / 결측 69 / 전체 390 |
| W3 Feature | 관측 기준 시각 이전 특성과 결측 | 유효 330 / 결측 120 / 전체 450 |
| 공식 학습 적격성, Scene, 실제 Encounter·Exposure | 공식 분할 명부, Scene 입장 판정 및 사건 증거 필요 | 미확인(`null`) |

시나리오·뷰별 필드 256행을 W3 원본 30개 앵커 및 450개 특성에서 재계산하고 JSON·CSV 양쪽과 대조했다. W3 Source Lock에 포함된 7개 파일도 수신한 원본 바이트와 검증했다. 센서 결측 69개 중 로컬 스트림 미보유는 57개, 해당 뷰에 원래 없는 스트림은 12개다. 특성 결측 120개는 각각 30개인 네 항목으로 분리된다. footprint TTC 미계산, 필요한 행동의 권위 있는 주석 부재, 사후 PET의 사전 특성 제외, 해당 뷰에 원래 없는 스트림이다. 모든 W3 앵커의 실제 사건 기준 시각은 `null`이며 이유를 보존했다.

DATA 서버에서 참조한 로컬 근거 파일 120개, 377,658,000 B를 다시 해시했고 모두 W3 원천 및 Source Lock과 일치했다. sync Arrow 10개 원본의 행 번호로 30개 앵커의 실측 시각과 UUID를 확인했다. 카메라 영상 및 라벨 전체를 디코딩하거나, 실제 사건 노출과 지도 차선 결합을 추가로 판정하지 않았다.

## 통계와 검색 입력 경계

`Data/phase6_analysis.py`는 Context, Required Behavior, Observed Behavior를 각각의 근거·결측 사유와 함께 받는다. 실제 노출 여부, 유효 여부, 결과 확인 여부를 대조한다. 단위는 평가 세트·Run·Attempt·Exposure의 조합이며, 실제 확인된 Encounter ID의 충돌을 검사한다. 같은 사건의 반복 프레임과 뷰를 한 번만 집계한다. 같은 Attempt의 두 Manifest나 서로 다른 판정을 가진 반복 기록은 거부한다. 실패율은 실패 건수 / 성공과 실패가 확정된 유효 노출 건수다. 미확정·미노출·도달 전 종료·무효 노출은 따로 세고 분모가 0이면 `NA`로 기록한다.

사전 Feature는 측정 단위, 좌표계·축, 정의 버전과 관측·가용 시각을 확인한다. 데이터가 사전 기준 시각까지 확보된 경우만 수치로 사용한다. 합성 테스트에서는 CARLA Ego의 오른쪽 양수와 ISO Ego의 왼쪽 양수 사이의 변환을 검증했다. 중심선 TTC proxy와 footprint TTC는 별도 정의이며 사후 PET는 사전 입력에 받지 않는다. W3 실제 표본에는 관측 기준만 있어 실제 사건 기준으로 측정한 Dev10 Feature와 거리 점수를 산출하지 않는다.

연구용 학습 검색 경계는 독립적으로 검증된 공식 train 분할, 정확한 Scene 입장 근거, 로컬 원본 일치와 평가·Holdout 중복 대조 근거를 요구한다. 막힌 논리 로그에는 정상·보정 뷰 전체가 포함된다. 검증된 경로 그룹 또는 원본 해시가 중복돼도 제외한다. `lead-official-eligible.json`에서 검증된 목록은 비어 있으며 공식 적격 개수는 `null`이다. `lead-reference-catalog.jsonl`은 실제 조사한 앵커의 원본 식별자, 경로 시나리오, 좌표·단위, 원본 확인 상태와 결측을 보존한 별도 참고 목록이다. 명령값은 관측 자료로 유지하고 실제 행동 분류나 필요한 행동을 자동으로 확정하지 않는다.

합성 검색은 정확한 범주 확인, 유효한 물리 범위, 비교 가능한 필드 수와 정규화 차이 순으로 검사한다. 결측값을 0으로 넣거나 필수 물리 조건을 통과시키지 않는다. 여러 앵커가 한 논리 로그에서 반복되면 대표 후보 하나를 남기며, 이 조회 결과의 독립 Encounter 개수는 `null`로 둔다. 실제 Failure-Coverage Matrix, Dev10 분포와 연구자 판단은 실제 SIM Pilot과 공식 근거 수신 이후 검증할 범위다.

## 재현

아래 명령은 `.phase6-data-w3` 작업 트리에서 실행한다. 실행 전에 [승인 루트 설정](PHASE6_DATA_WAVE3.md#실행-명령)에 따라 `EVO_PHASE6_DATA_ROOT`를 내보낸다. `--output-name`은 새 이름을 지정한다.

```bash
root="${EVO_PHASE6_DATA_ROOT:?}"
out="$root/.phase6-data-w3-transfer/wave5"
bash Data/phase6_run.sh Data/phase6_pool.py --output-name pool-next
bash Data/phase6_run.sh Data/phase6_pool.py --reference-scenario SignalizedJunctionLeftTurn
bash Data/phase6_run.sh Data/phase6_analysis.py "$out/synthetic-fixture.json"
EVO_TEST_RAW="$root/Collected_Data/raw/ef5137e30b5b4cc1862ff1917a83bfac" \
  bash Data/phase6_run.sh -m unittest discover -s Data/tests -v
```
