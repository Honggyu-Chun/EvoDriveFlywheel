# Phase 6 Wave 3 SIM 증거 어댑터와 단일 서버

EDFW-P6-W3-SIM-LIVE-ADAPTER / P6-SIM-005·006·007·010. 공식 Bench2Drive 판정과 TFv6 Controller는 고정한다. 기본·경량·전체 증거 모드를 비교하고 Full Recording Reference는 별도 옵션으로 선택한다. [Wave 2 시각·좌표 계약](30_PHASE6_SIM_WAVE2.md) · [Attempt Export와 DATA 수신](32_PHASE6_SIM_LIVE_EXPORT.md)

## 기록 범위

| 실행 옵션 | 평가 측 기록 |
| --- | --- |
| '--evidence-mode baseline' 또는 모드 생략 | 기존 런처의 공식 파일과 기준 timing |
| '--evidence-mode light' 또는 기존 '--capture-phase6' | 기존 기록 + Phase 6 관측·예측·제어·노출·공식 이벤트 JSONL |
| '--evidence-mode full' | 경량 기록 + 트리거와 한 카메라의 bounded 증거 clip |
| '--full-reference' | 모든 모드와 독립 선택. 관측·제어 연결에 필요한 Phase 6 JSONL과 동일 카메라의 매 제어 tick 참조를 함께 기록 |

어댑터는 기존 Agent가 소비한 PCAM_F0 ('rgb_2')의 384×384 BGRA와 같은 frame ID의 CARLA 콜백 원본 시각을 관측한다. 캡처는 원본 입력을 수정하지 않는다. Camera frame·timestamp가 world snapshot과 맞지 않으면 드롭 사유를 남긴다. 월드·시뮬레이터·Route 시각 및 관측 ID는 마이크로초 정밀도의 원본 clock과 연결된다. 같은 월드 tick의 성공한 Ego 'apply_control' 행에서 실제 'control_id', 'prediction_id', 생성/적용 시각과 reference를 가져온다. 시작 제동처럼 원래 예측 참조가 없는 제어는 그 이유를 유지하고, 적용 실패·중복·시각 불일치가 있으면 적용 참조를 NULL로 둔다.

PyAV는 CPU JPEG quality 80의 원본 패킷을 MJPEG/Matroska에 쓴다. PTS는 영상 원점에 대한 실제 시뮬레이션 시각 간격에 맞춘다. 파일을 닫은 뒤 다시 읽어 실제 패킷 수, PTS/DTS와 time base, 순서, 각 JPEG와 같은 SHA-256을 대조한 경우에만 MKV를 게시한다. 컨테이너의 일반 time base는 1/1000이며 원본 simulation time은 마이크로초로 별도 보존한다. 중간 드롭이 있으면 해당 시간 간격이 영상 타임라인에도 남는다. 참고 영상은 E2E/DATA 검증 자산이며 브라우저 재생 호환성은 교환 검토 범위다.

- Level A는 고정 평가기의 충돌, 경로 이탈과 차로 위반, 진행 불가, 신호·정지·양보 위반, Scenario Timeout의 실제 TrafficEvent를 연결한다. criterion·원본 event key·Actor·발생 및 최초 관측 프레임과 시간을 쓰고, 위치가 확인되지 않은 사건의 발생 시각은 NULL로 남긴다.
- Level B는 실제 활성 시나리오 Actor와 같은 tick의 CARLA snapshot에서 차량과 차로·방향·순간 상대 속도를 대조한다. 명시적인 같은 주행 차로, 교차로 바깥, 주행 방향 및 전방 footprint가 맞을 때 양의 종방향 간격·접근 속도를 TTC에 사용한다. 초기 규칙은 2초 진입·3초 해소, 300 ms 지속·500 ms 해소 지속이다. 정상 대기·미노출·횡단 보행자·교차 경로·정확한 차로가 없는 상태에는 종방향 TTC를 부여하지 않는다. 후보와 Level C 노출은 공식 성패와 별도로 보존한다. PET는 사후 해석이며 라이브 승격에 쓰지 않는다.
- 전방 클립은 약 **4 Hz**로 기록한다. Level A의 요청은 감지 10초 전부터 감지 5초 후까지다. Level B는 지속 조건을 충족하면 같은 Actor·사건 ID의 검증된 최초 후보 10초 전부터 감지 5초 후까지 요청한다. 후보로 끝난 사건은 신호만 남긴다. 후보 시각을 검증할 수 없으면 partial 상태에 이유를 기록한다.
- 최대 이전 보존 여유는 기존 지속 조건 300 ms와 허용 관측 간격 250 ms를 더한 550 ms다. 전방 ring은 포괄적인 10.55초 범위에서 250 ms 간격과 기존 1 µs 허용치를 적용해 43칸이다. queue 64개, 활성 클립 8개, 후보 인덱스 1,024개, JPEG 프레임당 64 KiB, ring/queue payload 8 MiB, JPEG·MKV 각각 64 MiB 한도는 그대로 적용한다. 영상·시각 공백과 자원 한도는 실제 범위와 partial 사유로 기록한다.
- 신형 전방 저장기는 `status.json`에 `front_clip_window=phase6-front-candidate-window/v1`을 기록한다. Export/verify는 후보와 감지의 Actor·사건 ID·World Frame·시뮬레이션 및 경로 시각, 정확한 창 범위, 최대 63개 전방 표본·PTS를 대조한다. 이전 봉인의 감지 기준 창도 읽을 수 있다. [6카메라 Tier 3](33_PHASE6_SIM_VIDEO_TIERS.md)는 감지 10초 전·5초 후를 유지한다.
- Full Reference는 **최대 4,096프레임**, JPEG·MKV 각각 256 MiB다. 고정 evaluator가 20Hz에서 4,000번째까지 제어 tick을 허용하므로 3255 제어 구간 최대 약 200 시뮬레이션 초를 담을 수 있다. 4,000×64 KiB는 250 MiB로 영상 파일 한도 안에 컨테이너 여유가 있다. 메타데이터 journal 총 16 MiB와 영상/원본을 합산해도 2 GiB Pilot 디스크 예산 안이다. cap에 도달하면 'reference.json'과 상위 상태는 'partial'이고, 저장에 성공한 범위와 마지막 frame은 유지된다. 이 제한은 저장된 payload 기준이며 전체 프로세스 사용량은 Pilot에서 측정한다.

공식 checkpoint와 'outcome.json'은 기존 경로와 의미를 유지한다. 추가 파일은 Attempt의 'phase6-evidence/'에 기록한다. 'status.json'에서 Batch/Route/Attempt, 예산과 peak, 요청/수신·누락과 finalization 상태를 확인한다. 'signals.jsonl'은 원본 이벤트 ID, 'clip-jpeg.jsonl'과 'clips.jsonl'은 실제 영상 범위와 PTS, 'reference-jpeg.jsonl'과 'reference-pts.jsonl'은 같은 소스의 바이트·SHA와 적용 제어를 연결한다. 'drops.jsonl'에는 해당 tick과 이유가 있으며, 종료나 인코더 오류에서도 이미 기록한 JPEG와 journal을 읽을 수 있다. 영상 및 메타데이터는 평가 전용이다.

## 프로젝트 경로와 DATA 수신

SIM 장비에서 `EVO_PROJECT_ROOT`에 승인된 프로젝트 루트의 실제 절대 경로를 지정한다. Wave 3 코드와 Pilot 산출물은 그 안의 'CARLA/runs/phase6-w1/worktree'에서 관리한다. Runner는 입력과 출력의 실제 위치를 확인하고, 각 Attempt의 'tmp/'를 임시 폴더로 지정한다. 모드별 출력 폴더의 공통 상위에 '.phase6-runtime-cache/'를 둔다. Numba·CUDA·PyTorch·Triton·Hugging Face·Matplotlib 캐시는 그 아래에 두고, 외부로 연결되는 심볼릭 링크는 사용 전에 거절한다.

실제 평가 번들의 DATA 수신 루트는 DATA 호스트에서 승인된 프로젝트 루트 아래의 '.phase6-data-w3-transfer/incoming'이다. 최신 연결에서 실제 경로가 일치하고 수신 폴더가 'amsl:amsl', 권한 '0700'임을 확인했다. 새 번들을 보내기 전에 수신 루트와 새 staging의 실제 위치·소유권·대상 미존재를 다시 확인한다. 등록된 합성 번들과 과거 사전검증 파일은 보존한다. Smoke와 전송에는 이 문서의 단일 서버·수신 경로를 적용한다.

## 읽기 전용으로 확인한 단일 슬롯

기존 E2E 서버의 PID 65402는 계정 'amsl'로 Epic 오프스크린에서 포트 2000/2001/2002를 사용한다. 읽기 전용 RPC에서 CARLA 0.9.16, Town04, synchronous 0.05초, frame 0, 차량·보행자·센서·동적 Controller 없음이 확인됐다. 관측 시점에 관련 TCP 연결과 평가기 프로세스는 없고 Traffic Manager 후보 8000은 비어 있었다. 관측은 전용 사용 예약의 근거 일부다. 운영자가 다른 사용자를 배제할 시간대를 확인한 다음 PID·프로세스 시작 시각·포트·월드·GPU를 다시 대조하고, 승인된 Pilot 작업이 끝날 때까지 협업 잠금을 유지한다. 다른 클라이언트가 잠금을 따르지 않는 경우를 대비해 시작 시 연결을 재확인한다. 기존 서버를 그대로 사용하며 두 번째 CARLA를 띄우지 않는다.

다음 명령은 **별도 Smoke/Pilot 승인을 받은 뒤에만** 시행한다. 활성 작업·연결이 보이면 그 원인을 먼저 확인한다. 문서에 기록된 PID 또는 시작 시각이 달라졌으면 운영자에게 새 소유 상태를 확인한다. Smoke의 월드 변경과 임시 센서 생성은 운영자의 전용 슬롯 승인에 포함되어야 한다.

```bash
set -euo pipefail
runtime="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
work="$runtime/CARLA/runs/phase6-w1/worktree"
pilot="$work/CARLA/runs/phase6-w3-pilot"
official="$runtime/CARLA/runs/phase6-w1/source/dev10-0.0.4.xml"
py="$runtime/TFv6/.venv/bin/python"
pid=65402
test "$(realpath -e "$runtime")" = "$runtime"
test "$(realpath -e "$work")" = "$work"
test "$(realpath -m "$pilot")" = "$pilot"
test "$(readlink -f "/proc/$pid/exe")" = "$runtime/CARLA/sim/CarlaUE4/Binaries/Linux/CarlaUE4-Linux-Shipping"
ss -H -ltnp '( sport = :2000 or sport = :2001 or sport = :2002 or sport = :8000 )'
ss -H -tnp state established '( sport = :2000 or sport = :2001 or sport = :2002 or dport = :2000 or dport = :2001 or dport = :2002 )'
nvidia-smi --query-gpu=memory.total,memory.free,utilization.gpu --format=csv
lock="$runtime/CARLA/runs/.phase6-shared-slot-2000.lock"
test "$(realpath -m "$lock")" = "$lock"
exec 9>"$lock"
flock -n 9
test "$(realpath -m "$pilot/tmp")" = "$pilot/tmp"
test "$(realpath -m "$pilot/.phase6-runtime-cache")" = "$pilot/.phase6-runtime-cache"
install -d -m 700 "$pilot/tmp" "$pilot/.phase6-runtime-cache"
export TMPDIR="$pilot/tmp" XDG_CACHE_HOME="$pilot/.phase6-runtime-cache" PYTHONDONTWRITEBYTECODE=1
for town in Town04 Town07 Town13 Town15; do
  "$py" -B "$work/CARLA/tools/carla_smoke.py" --port 2000 --map "$town" \
    --report "$pilot/smoke-$town.json"
done

runner=("$py" -B "$work/CARLA/tools/phase6_eval.py" --runtime-root "$runtime" --official-xml "$official")
ports=(--port 2000 --tm-port 8000 --server-pid "$pid")
"${runner[@]}" run "${ports[@]}" --set set_a --route 27529 --route 25975 \
  --runs-dir "$pilot/set-a"
"${runner[@]}" run "${ports[@]}" --set dev10 --route 3255 \
  --runs-dir "$pilot/3255-baseline"
"${runner[@]}" run "${ports[@]}" --set dev10 --route 3255 --route 26405 \
  --evidence-mode light --runs-dir "$pilot/dev-light"
"${runner[@]}" run "${ports[@]}" --set dev10 --route 3255 \
  --evidence-mode full --runs-dir "$pilot/3255-full"
"${runner[@]}" run "${ports[@]}" --set dev10 --route 3255 \
  --evidence-mode full --full-reference --runs-dir "$pilot/3255-reference"
```

공식 파일과 criterion 원문, 영상 PTS·월드 프레임·실제 제어, 노출과 시각/좌표, 평가 및 종료 비용을 Attempt별로 검증한다. 초기 최소 비교는 3255의 baseline/light/full이다. 전체 참조와 상세 clip의 PTS를 같은 Attempt에서 비교한다. 라이브 센서 시각, 공식 이벤트 전수, 위험 조건, 영상·저장·latency 오버헤드와 점수 재현성은 실제 Pilot에서 확인한다.

## CPU 재현

격리 트리에서 프로젝트 Python, CUDA 마스크와 프로젝트 안의 임시 폴더를 사용한다.

```bash
runtime="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
cd "$runtime/CARLA/runs/phase6-w1/worktree"
proof="$PWD/CARLA/runs/phase6-w3-live-proof"
test "$(realpath -m "$proof/tmp")" = "$proof/tmp"
test "$(realpath -m "$proof/cache")" = "$proof/cache"
install -d -m 700 "$proof/tmp" "$proof/cache"
export TMPDIR="$proof/tmp" XDG_CACHE_HOME="$proof/cache" CUDA_VISIBLE_DEVICES="" PYTHONDONTWRITEBYTECODE=1
"$runtime/TFv6/.venv/bin/python" -B -m unittest discover -s CARLA/tests -v
"$runtime/TFv6/.venv/bin/ruff" check --no-cache CARLA/tools/phase6_eval.py CARLA/tools/probe/phase6_*.py CARLA/tests/test_phase6_*.py
```

테스트에는 비활성 시 capture 환경 격리, 같은 공식 checkpoint 바이트·상태·점수, 같은 실제 제어 반환과 이벤트, 이전 예측을 참조한 적용 제어, 드롭·시각 변경·PTS 오류, cap·중단·flush 및 JPEG 보존이 포함된다. 최대 tick 수의 별도 CPU 재생은 이전 27529의 영상 crop을 사용했고, clock·제어·이벤트는 합성으로 넣었다. 라이브 CARLA 실행 결과는 아직 없다.

E2E에 보관한 replay 스크립트와 기존 영상으로 용량 검증을 재현한다.

```bash
source_video="$runtime/CARLA/runs/20261130-164044-062529-27529-video/evaluation/27529_input.mp4"
OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  "$runtime/TFv6/.venv/bin/python" -B "$proof/capacity-replay.py" "$source_video" \
    "$proof" "$PWD/CARLA/tools/probe"
```
