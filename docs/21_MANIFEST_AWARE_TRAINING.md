# Manifest 기반 TFv6 학습

`Data/train.py`는 등록된 버전의 Manifest SHA-256, 모든 Split 파일 해시, 원본 해시, 품질 근거를 대조한다. 검수 후 품질 근거가 갱신되면 새 작업의 시작을 차단한다. 학습이 시작된 뒤의 버전 선택 변경은 실행 중인 작업의 이미 확정된 Scene 목록에 영향을 주지 않는다.

정확한 식별자는 Episode ID, 공식 Log 이름, Anchor 타임스탬프, View를 포함한다. Normal과 perturbated view는 공식 loader의 동일 Anchor pairing으로 확인한다. 해당 View의 공식 `perturbate_sensor` 메타데이터를 대조한다. Collection별 Arrow Map 경로를 사용한다. 래퍼는 공식 TFv6의 SamplePart, Collate, Lightning DataLoader를 재사용한다. 매 rank의 실제 Scene·View와 Manifest 해시를 JSONL로 저장한다.

학습은 공식 Seed 0 기반 Full Multi-task, BF16, AdamW를 사용한다. 검증 작업은 GPU당 배치 2와 rank당 worker 2를 사용했다. 본 학습의 Slurm 제출 기본은 검증한 3 A5000, GPU당 배치 8, rank당 worker 2, 기본 DDP bucket, `gradient_as_bucket_view=True`, NCCL P2P 비활성화다. Phase 5는 정확한 Manifest 및 View에 묶인 전용 캐시 구축 전까지 캐시 읽기를 끈다.

`DistributedSampler`는 필요한 경우 같은 승인 목록의 항목을 반복해 rank별 개수를 맞춘다. 공식 DataLoader는 `drop_last=True`다. `--preflight --split validation`은 지정한 검증 Scene의 정답을 전부 확인한다. [실행 방법](../Data/README.md) · [Phase 4 학습 환경](14_TRAINING_ENVIRONMENT_AND_DATASET.md)

## Phase 5.1 기술 검증

브라우저에서 발행한 기술 검증 v0001을 RTX A5000 3장의 Slurm 3388에서 확인했다. 표본 규모에 맞춰 GPU당 배치 2를 썼다. 실제 배치의 화면 식별자와 고정 목록을 대조했고 2 optimizer step과 체크포인트 strict reload가 통과했다. [분할 수와 실측](23_PHASE5_REFINEMENT_AND_RESEARCHER_GUIDE.md)
