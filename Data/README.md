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

## 학습 서버 배포

3-GPU 기준 서버에서 이미 발행한 Version을 `Data/deploy.py export`로 내보낸다. 8-GPU 학습 서버에서 검증 후 `Data/deploy.py import`로 활성화한다. 신규 연구용 Job은 기준 서버의 최신 승인을 확인한 뒤 고정 Scene·View를 사용한다. [배포 명령](../docs/26_DATASET_DEPLOYMENT.md) · [서버별 Slurm 실행](../docs/27_MAIN_TRAINING_AND_SCALING.md)
