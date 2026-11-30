# 11 · CARLA 0.9.16 연구 환경

## 연구 환경과 설치 범위

EvoDriveFlywheel은 CARLA에서 공개 TFv6를 평가하고, 같은 시뮬레이터에 있는 공식 LEAD Expert와 py123d 수집·학습 경로를 연구에 사용한다. MORAI·K-City·Precision MPC·DAgger 구현 기록은 향후 배포와 시뮬레이터 간 비교에 사용한다. CARLA 연구에서는 wall-clock 처리율과 real-time factor를 측정하고, MORAI 배포 단계에서 fresh planning 10 Hz와 100 ms end-to-end 목표를 검증한다. [폴더 구조](../CARLA/README.md) · [MORAI 설계 참고](09_MORAI_INTEGRATION_REQUIREMENTS.md)

| 항목 | 이 환경의 값 |
|---|---|
| 호스트 | Ubuntu 20.04.6 LTS, 커널 `5.15.0-139-generic`, Intel Core i7-13700 (16C/24T), RAM 31 GiB |
| GPU · 렌더링 | RTX 4080 SUPER 16,376 MiB, NVIDIA 드라이버 `560.35.03`, Vulkan `libvulkan.so.1`·NVIDIA ICD 확인 |
| Python | 기존 `TFv6/.venv/`의 CPython 3.10.22, PyTorch 2.8.0+cu128, CARLA Python API 0.9.16 |
| 공식 LEAD | `3764f79698922896638638df8062f2e064034610`, v1.5.1 |
| 공식 평가 구성 | 이 LEAD 커밋에 포함된 `3rd_party/leaderboard/bench2drive/{leaderboard,scenario_runner}`. 별도 Git submodule 항목 없음 |
| 서버·추가 지도 | CARLA 0.9.16 Linux 릴리스, 로컬 `CARLA/sim/` |
| 관측 시작 전 | GPU 점유 186 MiB, compute 프로세스 0, CARLA/MORAI 프로세스와 기본 포트 2000·2001·8000 점유 확인 결과 없음. 파일시스템 가용 약 439 GiB |

LEAD 기준 데이터 수집에는 표준 **0.9.16**을 쓴다. Bench2Drive의 공식 평가기에서 이 서버를 사용한다. upstream이 평가 호환으로 설명하는 0.9.15 중 Fail2Drive는 별도 simulator build를 요구하므로 표준 설치와 구분한다. Python API는 Phase 1의 wheel을 사용하고 CARLA 배포물의 `PythonAPI/carla`에서 navigation 등 소스 모듈을 읽는다. [CARLA 공식 요구사항](https://carla.readthedocs.io/en/0.9.16/start_quickstart/) · [LEAD 공식 평가 문서](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/docs/eval.md)

## 설치 파일과 명령

공식 `setup_carla.sh`는 본체를 풀고 추가 지도 압축을 `Import/`에 받은 뒤 `ImportAssets.sh`를 호출한다. 처음 시도한 기본 단축 주소는 CDN으로 리다이렉트한 뒤 HTTP 403을 반환했다. 스크립트가 지정한 공식 미러에서 본체를 받고, 폴더 구조 확정 후 받은 부분부터 `CARLA/cache/`에서 이어받았다. 본체의 일부 구간은 같은 미러에서 HTTP Range를 검증해 병렬로 받아 이어 붙였다. 추가 지도는 CARLA 릴리스에 링크된 공식 주소를 사용했다. 본체 압축 해제 직후 `CARLA/sim`의 디스크 점유는 20,338,331,648 bytes였다. 서버 실행 파일에 `ldd`를 적용했고 누락된 공유 라이브러리는 없었다. [공식 설치 스크립트](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/scripts/common/setup_carla.sh) · [CARLA 0.9.16 릴리스](https://github.com/carla-simulator/carla/releases/tag/0.9.16)

| 압축 파일 | 공식 Content-Length | 로컬 SHA-256 |
|---|---:|---|
| `CARLA_0.9.16.tar.gz` | 8,346,095,504 bytes (약 7.77 GiB) | `09e3ebb28df17962f0c997e66f4b914ad5ea6f1d6a6dbbf13c9f87eb38346d57` |
| `AdditionalMaps_0.9.16.tar.gz` | 14,818,817,800 bytes (약 13.80 GiB) | `70420896be66b454ebc97e4c80c3d90d80c9bfcfef78b6e23dd7b7cdf4f5649c` |

새 설치 경로에서 아래 순서로 실행한다. `CARLA/cache`와 `sim`은 같은 파일시스템에 둔다. hard link로 같은 압축 파일을 `Import/`에도 제공하면 지도 압축 파일을 복사할 공간이 필요 없다. 이미 사용 중인 `CARLA/sim/`이 있다면 버전과 내용부터 확인한다.

```bash
mkdir -p CARLA/{sim,cache,runs,data}
wget --continue -O CARLA/cache/CARLA_0.9.16.tar.gz \
  https://carla-releases.s3.us-east-005.backblazeb2.com/Linux/CARLA_0.9.16.tar.gz
wget --continue -O CARLA/cache/AdditionalMaps_0.9.16.tar.gz \
  https://downloads.carlasim.com/Linux/AdditionalMaps_0.9.16.tar.gz
test "$(stat -c %s CARLA/cache/CARLA_0.9.16.tar.gz)" -eq 8346095504
test "$(stat -c %s CARLA/cache/AdditionalMaps_0.9.16.tar.gz)" -eq 14818817800
tar -I pigz -xf CARLA/cache/CARLA_0.9.16.tar.gz -C CARLA/sim
ln CARLA/cache/AdditionalMaps_0.9.16.tar.gz CARLA/sim/Import/AdditionalMaps_0.9.16.tar.gz
(cd CARLA/sim && bash ImportAssets.sh)
test -x CARLA/sim/CarlaUE4.sh
test -d CARLA/sim/CarlaUE4/Content/Carla/Maps/Town13
```

공식 `ImportAssets.sh` 종료 코드는 **0**이었다. `Town13` 지도 디렉터리와 `Town13.umap`, `Town07.umap` 및 `Town07.xodr`를 확인했다. 설치물은 `Import`의 hard link를 빼면 약 29.3 GiB였고, 압축 파일을 유지한 전체 점유는 약 50.9 GiB였다. 설치를 위한 임시 공간은 이 호스트에서 확보한 약 439 GiB 안에 들어갔다.

## 런타임 환경변수

| 환경변수 | 사용 위치 |
|---|---|
| `CARLA_ROOT` | 저장소 기준 `CARLA/sim`, 서버와 CARLA Python 소스 경로 |
| `LEADERBOARD_ROOT`, `SCENARIO_RUNNER_ROOT` | `--bench2drive`에서 CLI가 고정 LEAD clone의 vendored 경로로 지정 |
| `PY123D_DATA_ROOT` | Phase 3 프로세스에서 `CARLA/data`, 향후 공식 수집의 저장 위치 |
| `LEAD_OUTPUT_DIR_ROOT` | `CARLA/runs`, 재현 도구는 매 실행마다 별도 `--output-dir`도 전달 |
| `PATH` | 공식 `start_carla`가 LEAD의 `scripts/cli/dotenv`를 찾도록 `scripts/cli`를 추가 |
| `VK_ICD_FILENAMES` | 공식 `start_carla`가 `/usr/share/vulkan/icd.d/nvidia_icd.json` 선택 |

고정 LEAD의 Python `read_dotenv`는 `CARLA_ROOT`를 clone의 로컬 `.env`에서 직접 읽는다. 서버 실행 셸에서 값을 export한 경우에도 공식 평가기가 같은 CARLA 설치를 읽도록 `.env`를 아래와 같이 맞춘다. 설치된 Phase 1 `.env`의 나머지 항목은 유지한다. [고정 LEAD 환경 로더](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/common/env.py#L7-L31)

```bash
TFv6/.venv/bin/python -B - <<'PYENV'
from pathlib import Path
from lead.common.env import DOTENV_PATH

base = Path.cwd() / "CARLA"
paths = dict(CARLA_ROOT=base / "sim", PY123D_DATA_ROOT=base / "data",
             LEAD_OUTPUT_DIR_ROOT=base / "runs")
lines = DOTENV_PATH.read_text().splitlines()
lines = [line for line in lines if line.partition("=")[0].strip() not in paths]
lines.extend(f"{key}={path}" for key, path in paths.items())
DOTENV_PATH.write_text("\n".join(lines) + "\n")
PYENV
```

Phase 2의 libjpeg-turbo 3.2.1은 Arrow RGB decode에 쓰였다. Live agent의 `_cameras`는 OpenCV의 JPEG round-trip을 사용한다. [공식 agent JPEG 처리](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/api/abstract_driving_agent.py#L307-L339) · [Phase 2 JPEG 환경](07_INFERENCE_VERIFICATION.md)

## 서버 시작과 연결 검사

저장소 루트에서 아래 명령을 실행한다. 공식 실행 스크립트는 `-RenderOffScreen`으로 카메라 렌더링을 유지한다. 기본 `Epic`을 사용하며, 서버 RPC와 streaming 기본 포트는 2000·2001이다. 별도의 전용 CARLA 서버에만 연결 검사를 사용한다. [공식 서버 실행 스크립트](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/scripts/cli/start_carla)

```bash
source TFv6/.venv/bin/activate
export CARLA_ROOT="$PWD/CARLA/sim"
export PATH="$PWD/TFv6/lead/scripts/cli:$PATH"
TFv6/lead/scripts/cli/start_carla 2000 2001
```

두 번째 터미널에서 Python API로 서버 버전, 지도 목록과 Town13, Town07 로딩, 동기 tick, 임시 Lincoln Ego와 384×384 BGRA 카메라를 검증한다. 검사 도구는 자신이 만든 두 액터를 정리하고 월드 설정을 원복한다.

```bash
TFv6/.venv/bin/python -B CARLA/tools/carla_smoke.py \
  --port 2000 --map Town07 --report CARLA/runs/smoke.json
```

실측 결과는 `CARLA/runs/smoke.json`에 있다. 서버와 클라이언트는 모두 0.9.16이었으며 API가 반환한 월드 목록 21개에 `Town07`과 `Town13`이 포함됐다. Town07에서 `synchronous_mode=true`, `fixed_delta_seconds=0.05`로 frame 17934–17945가 연속 진행했다. frame 17934에서 384×384 BGRA 589,824 bytes와 수평 FOV 60°를 수신했다. 정리 후 비동기 설정이 복구됐고 임시 액터는 0개였다.

초기 검사에서는 API가 반환한 기본 지도 이름과 제거 직전의 actor snapshot을 잘못 대조했다. 이름과 경로를 모두 인식하도록 고쳤고, 정리 뒤 새 tick에서 actor 목록을 확인했다. 서버를 교체할 때 종료 요청 뒤 이전 Unreal 프로세스가 포트를 유지한 사례가 있어, 시작 시 기록한 전용 서버 PID를 확인한 후 그 프로세스를 종료하고 재기동했다.

런타임 수치와 공식 폐루프 평가 결과는 [베이스라인 실측](13_CARLA_BASELINE_VERIFICATION.md)에 기록한다.
