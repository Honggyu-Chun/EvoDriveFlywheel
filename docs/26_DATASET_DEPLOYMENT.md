# 26 · 승인 데이터셋 배포

기준 서버는 이미 발행한 연구 또는 기술 검증 Version을 Export한다. Export는 SQLite에서 해당 발행 등록만 읽고, 현재 승인과 원본을 검사한다. Bundle은 원본 Manifest와 세 Split 목록, Scene별 발행 시점 분류, 보존된 품질 보고서, 정책과 택소노미 버전, 발행 증거, 코드·LEAD·py123d 리비전을 보존한다. 원본 Collection에 Expert 설정, 지도, Arrow inventory가 포함된다.

기준 서버에서 같은 코드를 체크아웃한 후 기존 발행 증거의 값을 사용한다.

```bash
TFv6/.venv/bin/python -Bu Data/deploy.py export \
  --purpose "$purpose" --version "$version" --manifest-sha256 "$manifest_sha" \
  --bundle "$export_dir"
```

출력된 Bundle SHA-256을 인증된 경로로 전달한다. 승인된 SSH 경로의 수신 임시 폴더로 Bundle을 복사한다. 같은 Collection이 학습 서버에 있으면 해당 Collection 디렉터리를 전송 대상에서 제외할 수 있다. 수신 서버에 필요한 원본이 모두 있는 경우에는 `export --metadata-only`로 내보낼 수 있다. 수신 서버는 이미 있는 원본도 전체 SHA-256으로 검증한다.

```bash
rsync -a --partial -- "$export_dir/" "$approved_training_ssh:$incoming_dir/"
```

학습 서버에서 수신 작업이 끝난 경로를 지정한다.

```bash
source TFv6/tools/phase4_env.sh
TFv6/.venv/bin/python -Bu Data/deploy.py import \
  --purpose "$purpose" --version "$version" --manifest-sha256 "$manifest_sha" \
  --bundle "$incoming_dir" --bundle-sha256 "$bundle_sha"
```

Import는 Bundle 인덱스, 발행본, 목록과 품질 근거를 대조한다. 모든 참조 원본의 Hash와 Map·Expert 설정을 확인한 후 포함된 Scene/View를 공식 Loader로 해석한다. Split별 대표 항목에서 Feature·Label을 생성한다. 검증이 끝나면 `Collected_Data/deployments/<purpose>/<version>/`을 원자적으로 활성화한다. 원본은 `deployments/raw/`에서 재사용한다. 수신 중단 후 동일 Bundle로 다시 시도할 수 있다. 같은 Collection ID에서 Hash가 바뀌면 오류가 발생한다. 목적이 다른 발행은 독립된 경로에서 관리된다.

신규 연구용 학습은 시작 시 기존 SSH 키와 확인된 호스트 키를 사용해 기준 서버의 `Data/deploy.py status`를 실행한다. 정책 또는 품질 보고서 변경, 현재 수동 제외, 원본 Hash 불일치, SSH 오류, 혹은 명시적으로 제한된 Version은 실행을 차단한다. 기준 서버가 Version 전체를 제한할 때는 `Collected_Data/deployment_blocks/<purpose>/<version>.json`을 운영자가 유지한다. 학습 서버는 배포 등록만 사용하고 운영 Audit DB와 로그인 자료는 Bundle에 포함되지 않는다. [연구용 실행 인자](27_MAIN_TRAINING_AND_SCALING.md)
