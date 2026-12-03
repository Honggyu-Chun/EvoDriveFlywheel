# Expert 데이터 작업공간

프로젝트 루트에서 기존 고정 LEAD 및 Python 환경을 사용한다. 시뮬레이터 PC에서 CARLA를 시작한 뒤 신규 원본을 수집한다.

```bash
TFv6/.venv/bin/python Data/collect.py lead/noScenarios/short_route.xml
TFv6/.venv/bin/python Data/collect.py lead/noScenarios/short_route.xml --seed 1 --perturb
```

원본 전송은 다음 절차를 따른다.

1. PC의 `CARLA/data/<collection_id>/collection_manifest.json`과 해시를 확인한다.
2. `rsync`로 서버 프로젝트 안의 `Collected_Data/.incoming/<collection_id>/`로 전송한다.
3. 서버에서 `Data/raw.py`로 원본 검증과 활성화를 수행한다.
4. 서버에서 `Data/quality.py`로 실제 영상 및 학습 정답을 검사한다.

```bash
source TFv6/tools/phase4_env.sh
TFv6/.venv/bin/python Data/raw.py "Collected_Data/.incoming/$collection" Collected_Data/raw "$manifest_sha"
TFv6/.venv/bin/python Data/quality.py "Collected_Data/raw/$collection" "Collected_Data/quality_reports/$collection.json"
```

대시보드는 학습 서버의 loopback 포트 `8765`에서 실행한다. 브라우저에서는 HTTPS 주소를 열고 발급한 ID와 비밀번호로 로그인한다. 비밀번호 해시와 세션 서명 키를 담은 파일은 접근 권한 `0600`으로 생성한다. `--reviewer`에 실제 검수자 식별자를 지정한다.

```bash
source TFv6/tools/phase4_env.sh
TFv6/.venv/bin/python Data/auth.py Collected_Data/reviews/login.json "$reviewer"
TFv6/.venv/bin/python Data/dashboard.py --root Collected_Data \
  --credentials Collected_Data/reviews/login.json --reviewer "$reviewer" --port 8765
```

연구용 학습은 버전과 해시를 명시해 Slurm에 제출한다.

```bash
Data/submit.sh v0001 "$manifest_sha" --steps 50
```

별도 검증용 버전을 발행할 때에는 실제 검수 근거를 함께 기록한다.

```bash
TFv6/.venv/bin/python Data/store.py Collected_Data \
  --verification "$collection" --reason "$observed_quality_reason"
```

실측과 검증 상태는 [Phase 5 보고서](../docs/22_PHASE5_END_TO_END_VERIFICATION.md)와 [요구사항 추적표](../docs/PHASE5_REQUIREMENTS.md)에 있다.

## 연구자 영상 검수

검수 센터에서 클립을 열고 앞뒤 기본 4초를 더한 구간을 재생한다. 클립에 대해 승인 또는 거절을 선택한 뒤 사유를 저장한다. 거절은 해당 클립에 연결된 화면을 제외하며, 승인된 화면은 관련 경고와 품질 조건을 모두 충족해야 데이터셋에 포함할 수 있다. 발생 시각이 없는 근거는 주행 수준으로 표시한다.

데이터셋 관리에서는 **포함 후보 확인**으로 어떤 화면을 사용할 수 있는지 확인하고, 후보를 확정한 뒤 학습·검증 역할을 지정해 버전을 발행한다. 이 과정은 화면 목록과 Manifest 해시를 고정한다. 학습은 발행 버전과 해시를 지정해 Slurm에서 별도로 시작한다.

영상은 프로젝트 환경의 PyAV/FFmpeg `libx264`로 CPU에서 생성한다. 대시보드의 **영상 준비**를 사용하거나, 데이터 루트 안의 영상 캐시를 미리 만들 수 있다.

```bash
source TFv6/tools/phase4_env.sh
TFv6/.venv/bin/python Data/review_media.py Collected_Data "$collection"
```

`--view normal_view` 또는 `--view perturbated_view`로 생성 대상을 제한할 수 있다. 영상, 원본 시각 및 Scene ID 목록, 20 Hz 차량 상태는 `review_media/`에 저장한다. 원본 Manifest·품질 보고서 해시나 View가 달라지면 별도 캐시를 사용한다. 6대의 RGB가 동일한 시각에 기록된 경우만 영상 프레임으로 사용한다. 영상 시간은 첫 기록에서 시작하며 원본 시각은 Manifest의 `origin_us`와 프레임별 `anchor_us`로 확인한다. 카메라 기록에 빈 구간이 있거나 영상이 준비되지 않았으면 원본 프레임 화면에서 근거를 확인할 수 있다.

도로와 차량 지도에서 전방은 화면 위, 좌우는 실제 차량의 좌우다. Expert 수정 경로는 초록 실선, 실제 Ego 궤적은 파란 실선이다. 공식 원래 경로는 회색 점선이다. Spatial Route Label과 보라색 점·점선의 Temporal Waypoint Label은 영상을 멈춘 뒤 해당 Scene·View에 정답이 있을 때 확인할 수 있다. 주변 Actor는 원본에 기록된 위치와 차체 크기로 표시한다.

영상과 상태 데이터는 기존 로그인 세션을 요구한다. HTTPS 게이트웨이에서 인증된 MP4 요청의 `206 Partial Content`와 미인증 요청의 `401`을 확인할 수 있다. 승인 및 발행 계약을 시험할 때는 분리된 데이터 루트에서 대시보드를 `--purpose verification`으로 실행한다.

## 학습 서버 배포

3-GPU 기준 서버에서 이미 발행한 Version을 `Data/deploy.py export`로 내보낸다. 8-GPU 학습 서버에서 검증 후 `Data/deploy.py import`로 활성화한다. 신규 연구용 Job은 기준 서버의 최신 승인을 확인한 뒤 고정 Scene·View를 사용한다. [배포 명령](../docs/26_DATASET_DEPLOYMENT.md) · [서버별 Slurm 실행](../docs/27_MAIN_TRAINING_AND_SCALING.md)
