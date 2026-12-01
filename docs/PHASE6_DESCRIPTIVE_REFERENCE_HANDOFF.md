# 최초 Dev10 독립 판독 기술 요약

승인된 DATA 운영 담당자가 한 연구자의 독립 판독을 종료한 뒤 실행하는 읽기 전용 CLI입니다. 최초 Dev10에 사전등록 매칭 정책이 없으므로 판독 사례와 확보된 판독 범위를 기술하는 용도로 사용합니다.

## 실행

[승인 루트 설정](PHASE6_DATA_WAVE3.md#실행-명령)에 따라 `EVO_PHASE6_DATA_ROOT`를 내보내고 프로젝트의 `.phase6-data-reference-handoff` 체크아웃으로 이동합니다. 승인된 내부 인계 폴더의 절대 경로를 `PRIVATE_HANDOFF_DIR`에 설정한 뒤 아래 명령을 실행합니다. 이름 입력은 대화형 프롬프트에 표시되지 않습니다. JSON은 표준 출력으로 내보냅니다.

```bash
cd -- "${EVO_PHASE6_DATA_ROOT:?}/.phase6-data-reference-handoff"
umask 077
handoff_file=$(mktemp "$PRIVATE_HANDOFF_DIR/phase6-descriptive-XXXXXX.json")
bash Data/phase6_run.sh Data/phase6_reference_handoff.py > "$handoff_file"
```

원장은 고정 경로 `.phase6-data-w3-transfer/independent-reference/research/human-reference.sqlite3`를 한 읽기 트랜잭션으로 조회합니다. 공식 최초 Dev10의 10개 봉인, 저장소, 영상 SHA와 원래 관측 시계를 대조합니다. 실패하면 종료 상태 2를 반환합니다. 이 경우 인계 파일을 공유하기 전에 입력 및 오류를 확인합니다. 자동화된 호출은 `--reviewer`로 한 사람을 선택할 수 있습니다. 사람의 계정명을 명령 이력에 남기지 않으려면 프롬프트를 사용합니다.

## 읽는 법

- `not_started`는 선택한 사람의 저장 판본이 0개입니다. 관찰 건수와 완료 결과가 `null`입니다. 원장 파일이 없어도 같은 상태를 표시합니다.
- `in_progress`는 판본이 있으나 유효한 현재 완료 판본이 없는 상태입니다. 재개로 무효가 된 완료의 판본 번호와 당시 결과는 `invalidated_completions`에 남습니다.
- `complete`이면서 `completion_result=no_observations`일 때 표시된 가시 구간을 완료했고 기록한 관찰이 0건입니다. `with_observations`에는 현재 관찰 유형, Actor ID 미확인, 판단 보류와 선택한 근거 프레임의 원래 시계가 포함됩니다. 공식 실패 확인값은 연구자의 판단 항목으로 표시합니다.
- `visible_spans`는 가시 영상 표본, `completed_spans`는 유효한 완료 판본이 포함한 표본입니다. 첫·마지막 필드는 실제 표본을 포함한 끝점입니다. 단일 표본도 그대로 표기하고 마지막 표본 뒤에 250 ms를 더하지 않습니다. 부분 영상의 누락 구간에는 완료가 부여되지 않습니다.
- `saved_revision_count`는 전체 저장 판본 수입니다. `review_duration_seconds`와 `interaction_count`는 부담 데이터가 붙은 저장 판본의 합계입니다. `review_burden`에서 측정한 판본·Route 수와 전체 저장 판본·Route 수, 조작별 합계, 측정하지 못한 저장 판본 수를 확인합니다.
- 브라우저의 단조 시계로 보이는 전경의 선택 Route에서 영상 검수 가능 상태였던 시간만 셉니다. 탭이 숨겨지거나 창에 초점이 없을 때, 영상 로딩·탐색·버퍼링과 저장 응답 대기 중은 제외합니다. 조작은 재생·일시 정지, 영상 탐색, 실제 프레임 선택, 표식 지정을 셉니다. 측정된 저장 판본의 저장·철회·완료·재개는 각 판본에서 한 번씩 셉니다.
- `saved_segments_only`는 저장으로 확정된 일부 구간만 포함한다는 의미입니다. 저장하지 않고 넘어간 구간, 구버전 판본과 전체 검수 소요 시간은 확정할 수 없습니다. 측정 판본이 없으면 시간과 조작 건수는 `null`입니다. 조작 유형과 전경 시간은 영상 방식과 프레임 방식의 비교나 사람의 집중 시간 판정에 쓰지 않습니다.

계정명, 자유 메모, 자유 형식 Actor 이름, 원장 원문 및 작업 UUID는 요약에 담기지 않습니다. 기술 판독은 연구 요약 입력으로 사용할 수 없습니다. `v1_export.serializable`과 `confirmatory_eligible`은 `false`입니다. 사례 매칭과 정밀도·재현율 계산은 이 요약에 포함되지 않습니다.
