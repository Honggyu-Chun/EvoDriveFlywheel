# 13 · TFv6 Vision-only의 CARLA 폐루프 검증

## 베이스라인과 실험 범위

| 항목 | 값 |
|---|---|
| CARLA · 평가기 | 표준 CARLA 0.9.16, 고정 LEAD v1.5.1의 공식 Bench2Drive evaluator |
| 모델 | Vision-only ResNet34 `seed0/model_0030.pth`, 단일 GPU BF16 autocast, 공식 Tracker |
| LEAD · 모델 리비전 | `3764f79698922896638638df8062f2e064034610` · `0a7a540df6a9dff6e0f3a64eb03222216b3f430c` |
| 모델 SHA-256 | `807839b53d82347da7911a94a44b7d9dd23afbbb0080ca6c04360d91713c71d3` |
| 설정 SHA-256 | `2c01fa4193125200424c276a2c300b0fd9b3ee18cc09e439442ae99bd78ab1dd` |
| 공식 경로 | Bench2Drive `25975.xml`, Town07, `VanillaSignalizedTurnEncounterGreenLight`, XML 기준 약 48.8 m |
| 선택 이유 | 공식 route 가운데 짧고, 녹색 신호 교차로의 회전·전진을 한 번에 관측할 수 있다. 교통 매니저 seed는 0이다. |

[경로 XML](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/routes/benchmark_routes/bench2drive/25975.xml) · [Phase 2 체크포인트·해시](07_INFERENCE_VERIFICATION.md) · [공식 폐루프 구조](12_CARLA_CLOSED_LOOP_PIPELINE.md)

## 실행과 계측 범위

[환경 구축](11_CARLA_ENVIRONMENT_SETUP.md)의 전용 서버를 시작한 뒤, 두 번째 터미널에서 실행한다. `--server-pid`에는 이 실행을 위해 시작한 `CarlaUE4-Linux-Shipping`의 PID를 전달한다. 주행별 결과는 새 `CARLA/runs/<timestamp>-25975-{timed,video}/`에 저장된다.

```bash
pgrep -af 'CarlaUE4-Linux-Shipping'
read -r -p 'Dedicated CARLA server PID: ' carla_pid
NUMBA_NUM_THREADS=2 TFv6/.venv/bin/python -B CARLA/tools/run_carla_baseline.py \
  --route 25975 --server-pid "$carla_pid"
NUMBA_NUM_THREADS=2 TFv6/.venv/bin/python -B CARLA/tools/run_carla_baseline.py \
  --route 27529 --server-pid "$carla_pid" --video
```

재현 도구는 `python -m lead`에 Phase 2 체크포인트 디렉터리, 공식 route XML, `--bench2drive`와 고유한 `--output-dir`을 전달한다. Python 계측은 공식 evaluator 프로세스의 호출 전후 시각과 실제 반환값을 기록한다. Timed 실행에는 영상·디버그 이미지 생성을 끄고 Video 실행에는 공식 demo·input·debug 영상과 debug PNG를 켠다. 영상의 비용 비교에 사용한 timed 실행은 영상과 같은 `--route 27529` 및 동일한 Numba 스레드 설정을 사용했다. [실행 도구](../CARLA/tools/run_carla_baseline.py) · [호출 계측](../CARLA/tools/probe/sitecustomize.py)

| 범위 | 기록 또는 계산 방식 |
|---|---|
| 공식 주행 결과 | `evaluation/checkpoint_endpoint.json`의 단일 route record, `scores`, `meta`, `infractions` |
| Agent 전체 시간 | 이미 수신된 센서를 넘겨받은 `run_step` 진입부터 공식 제어 반환까지. 영상 켠 경우 해당 호출의 영상 처리도 포함 |
| Feature·GPU | tick 상태 전처리, SceneData 조립·JPEG, feature build, batch·GPU 전송, GPU event forward, 제어 계산. GPU event는 같은 CUDA stream에서 기록하며 에이전트 계산 뒤 동기 완료를 확인하고 읽음 |
| Fresh planning | 6개 카메라 frame ID가 일치하고 정책 forward가 실행된 관측의 고유 개수를 wall-clock 간격으로 계산 |
| 시뮬레이션 처리율 | evaluator route 시간 대비 tick 수. RTF는 공식 game time ÷ 공식 system time. 전체 CLI 소요 시간에는 지도 로딩·모델 초기화·종료도 포함 |
| 하드웨어 | 1초 내외 `nvidia-smi`와 `psutil` 표본을 수집하고 실제 계획 실행 구간을 요약. `pmon`으로 서버·evaluator PID별 GPU SM 및 framebuffer를 구분. Torch의 peak allocated/reserved는 evaluator allocator가 기록 |

`forward_gpu_ms`는 GPU event 사이 시간이고 `forward_submit_ms`는 CPU 호출의 wall-clock이다. 공식 제어의 CPU tensor 접근이 수행 중인 CUDA 연산을 기다릴 수 있어 `control_ms`와 GPU 시간은 겹칠 수 있다. 그래픽 렌더링·물리·센서 전달의 개별 지연은 계측하지 않으며, 이 비용은 모델 계획 사이 wall-clock 및 공식 시나리오 소요 시간에 반영된다.

## 본체 설치 직후 확인한 공식 경로

추가 지도 다운로드 중에는 본체에 들어 있는 Town04의 Bench2Drive `27529.xml` (`PedestrianCrossing`)을 사용했다. 기본 Epic 렌더링과 기본 Numba 스레드 설정에서 `Completed`, 완료율 **100%**, 점수 **100**, 감점 계수 **1.0**이었다. `min_speed_infractions` 19건을 기록했고, 해당 평가기에서는 이 항목의 감점 계산을 사용하지 않는다. 충돌·신호 위반·경로 이탈·타임아웃 기록은 0건이다. 평가기는 경로 길이 69.967 m를 보고했다. 공식 위치 기록을 합산한 Ego 이동량은 약 69.91 m이고 최고 실측 속도는 7.73 m/s였다. [교차보행 공식 XML](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/routes/benchmark_routes/bench2drive/27529.xml) · [공식 감점 규칙](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/3rd_party/leaderboard/bench2drive/leaderboard/leaderboard/utils/statistics_manager.py#L22-L40)

712 agent tick 중 711개에서 모델을 실행했고, 이 711개는 각각 새 6뷰의 frame ID가 월드 frame과 같았다. 35.60초의 시뮬레이션이 wall-clock 424.42초 걸려 RTF **0.084×**, fresh plan **1.68 Hz**였다. GPU event forward p99 91.05 ms에 비해 Feature Builder는 평균 **396.54 ms**, p99 **783.02 ms**였다. 전체 호스트 CPU는 평균 72.3%였고, evaluator는 논리 코어 한 개를 100%로 한 기준에서 평균 1,586%를 사용했다. GPU peak 점유는 8,745 MiB였다. 라이브 공식 경로는 LiDAR raster를 조립한다. 체크포인트의 latent backbone은 이 텐서를 읽지 않는다. RANSAC 지면 제거에는 `numba.prange` 병렬 경로가 있다. 동일 경로와 Epic 설정으로 Numba 스레드 수의 영향을 별도 측정했다. [LiDAR 전처리](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/policy/transfuser/dataloader/point_cloud.py#L41-L65) · [RANSAC 병렬 처리](https://github.com/kesai-labs/lead/blob/3764f79698922896638638df8062f2e064034610/src/lead/common/sensors/ransac.py#L264-L337)

원본 결과 `CARLA/runs/20261130-162946-633539-27529-timed/`에는 `evaluation/checkpoint_endpoint.json`, `evaluation/metric_info.json`, `summary.json`, `ticks.json`이 있다. 예를 들어 월드 frame 9004에서는 동기 BGRA 384×384×4 영상 6장으로 float32 CUDA RGB `(1,3,384,2304)`를 만들었다. 현재 속도 1.060 m/s, 목표 속도 2.031 m/s, 출력 `[steer, throttle, brake]=[0.0, 1.0, 0.0]`이었고, 예측 Route와 Waypoint의 마지막 XY는 각각 `(11.50, -0.001)`, `(8.775, -0.003)` m였다.

### 전처리 병목 확인

같은 Town04 경로를 `NUMBA_NUM_THREADS=2`만 지정해 다시 실행했다. 공식 모델, 센서, Controller, Epic 품질과 0.05초 simulation tick을 사용했다. 두 실행의 경로 완료율과 점수는 모두 100으로 동일했고, 교통 상호작용과 종료 tick은 달라졌다. 새 계획 수는 각각 711개와 730개였다. 한 번씩 실행한 비교이므로 스레드 수에 따른 재현 범위나 효과를 모든 타운으로 확대할 수 없다.

| Town04 `27529`, Epic | 기본 스레드 | Numba 2스레드 |
|---|---:|---:|
| Feature Builder 평균 / p99 | 396.54 / 783.02 ms | 24.47 / 27.36 ms |
| GPU event forward 평균 / p99 | 62.37 / 91.05 ms | 34.63 / 22.24 ms |
| Agent 전체 평균 / p99 | 516.10 / 960.95 ms | 100.47 / 122.46 ms |
| 전체 CPU 평균 | 72.30% | 24.43% |
| 실제 계획 발생률 | 1.68 Hz | 5.85 Hz |
| 공식 RTF | 0.0839× | 0.2921× |

첫 forward의 cuDNN 탐색·초기화가 전체 평균보다 크게 들어갈 수 있다. 2스레드 실행 GPU event의 첫 구간은 약 10.57초였고 p99는 22.24 ms다. CUDA event는 같은 stream의 경과 시간이며 첫 호출의 설정 및 그 사이 GPU 유휴 구간도 포함할 수 있다. Phase 2의 공식 p99 14.36 ms는 warm-up 후 고정 입력으로 측정했다. Live tick은 움직이는 관측과 서버 렌더링을 포함한다. Numba CPU 스레드 수에 따라 전처리 시간이 크게 달라졌다. 2스레드 실행 원본은 `CARLA/runs/20261130-163813-979317-27529-timed/`에 보관한다.

## 공식 주행 영상과 디버그 이미지

Town04를 같은 Numba 2스레드 설정에서 영상과 함께 실행했다. 완료율 100%, Driving Score 100과 `min_speed_infractions` 19건을 다시 기록했다. 모델 718회, 35.95 sim s / 147.16 wall s, RTF 0.244×, fresh plans 4.92 Hz였다. `save_step_visualizations`의 평균 / p99는 영상을 끈 실행에서 4.86 / 6.13 ms, 영상 실행은 28.73 / 124.14 ms였다. 두 실행은 같은 지도와 seed의 별도 실험이며 교통 흐름과 종료 tick 차이가 있을 수 있다.

| 공식 아티팩트 | 로컬 파일 (`CARLA/runs/20261130-164044-062529-27529-video/evaluation/`) | 확인값 |
|---|---|---|
| 주행·상공 계획 오버레이 | `27529_demo.mp4` | H.264, 1920×1080 |
| 스티치된 카메라 6뷰 | `27529_input.mp4` | H.264, 2304×384 |
| 내비게이션·계획·인지·차량 제어 | `27529_debug.mp4`, `debug_images/` | H.264, 1858×832 및 PNG |

영상 세 개는 각각 5 fps, 35.8초였다. 공식 시각화 종료 과정에서 이미 정리된 demo 카메라의 destroy 경고를 기록했다. 평가 CLI는 0으로 종료됐고 세 영상 전체를 FFmpeg로 오류 없이 디코딩했다. 아래 대표 이미지는 공식 시각화 영상의 약 31초 지점이다. 디버그 화면에는 입력 영상, 좌측 BEV와 Route/Waypoints, navigation, 속도·가감속 값이 표시된다. 해당 시점 속도 명령은 0 m/s이고 공식 Controller가 brake를 출력한다. CARLA 0.9.16 렌더링과 LEAD 시각화에서 생성했다. [CARLA 릴리스](https://github.com/carla-simulator/carla/releases/tag/0.9.16)

![CARLA Town04 실제 주행과 상공 계획 시각화](assets/carla-demo.jpg)

![공식 TransfuserAgent의 6뷰 모델 입력](assets/carla-input.jpg)

![동일 관측의 TFv6 계획, 속도·조향·가감속, 보조 인지 디버그](assets/carla-debug.jpg)

## 추가 지도 설치 후 공식 경로 결과

| `checkpoint_endpoint.json` 필드 | Town07 `25975` |
|---|---|
| 상태 · route | `Completed`, `RouteScenario_25975_rep0`, weather ID `8` |
| 경로 길이 · Ego 실측 이동량 | 52.291 m (evaluator), 약 52.63 m (기록된 위치를 합산) |
| `score_route` · `score_penalty` · `score_composed` | **100% · 1.0 · 100.0** |
| Infraction | `min_speed_infractions` 19건. 충돌 3개 분류·적색 신호·정지 표지·차선 이탈·경로 이탈·blocked·timeout은 각각 0건 |
| 동기화·주행 | 1,035 agent tick, 초기화 이후 **1,034개 계획**에서 6뷰 frame ID와 월드 frame 일치. 최고 실측 속도 9.213 m/s |
| 실제 제어 | 절댓값 최대 조향 0.633, throttle 1.0, brake 1.0. 첫 이동 관측의 목표 속도 2.187 m/s에서 throttle 1.0 확인 |

공식 route 실행은 **51.75 sim s / 162.198 wall s**, CLI 전체는 181.41초였다. RTF **0.319×**, agent tick **6.38회/s**, 고유 동기 6뷰로 만든 fresh plan **6.42 Hz**를 기록했다. 시뮬레이터의 0.05초 fixed delta는 20 sim Hz다. 각 수치는 이 route 단일 반복이며 전체 Bench2Drive 점수와 구분한다.

| Town07 `25975`, Epic, Numba 2스레드, 영상 끔 | 평균 | p50 | p95 | p99 | 최대 |
|---|---:|---:|---:|---:|---:|
| Tick 센서·Ego 전처리 (ms) | 5.38 | 4.59 | 8.49 | 9.00 | 11.30 |
| SceneData 및 JPEG (ms) | 12.52 | 12.13 | 15.63 | 20.51 | 50.50 |
| Feature Builder (ms) | 22.18 | 22.37 | 24.02 | 24.81 | 28.28 |
| Batch·GPU 전송 (ms) | 3.47 | 3.09 | 5.62 | 5.85 | 7.74 |
| GPU event forward (ms) | 30.31 | 19.41 | 20.53 | 21.03 | 11,290.56 |
| 공식 Controller (ms) | 2.08 | 2.07 | 2.15 | 2.35 | 10.89 |
| Agent 전체 (ms) | 94.35 | 83.60 | 97.97 | 102.65 | 11,386.49 |
| 연속 계획 wall-clock 간격 (ms) | 155.72 | 145.51 | 163.38 | 167.53 | 11,433.15 |

첫 모델 호출이 약 11.29초를 차지했다. GPU event forward와 agent 전체의 최대·평균에 포함되어 있다. 월드 tick과 센서 대기가 구간 중 발생하며, Phase 2의 공개 로그 모델/오프라인 p99 14.36/23.31 ms와 각각 비교할 때 측정 경계를 확인한다. GPU 전체 peak 점유 **4,716 MiB**, 구간 중 평균/최대 GPU 활용 **23.3/34.0%**, `pmon`의 CARLA/evaluator framebuffer peak **3,398/1,032 MiB**, Torch peak allocated/reserved **1,040.5/1,140 MiB**였다. 전체 CPU 평균/최대 **25.3/29.6%**, 호스트 RAM 사용량 평균/최대 **6.98/7.04 GiB**였다. 1초 표본과 Torch allocator의 peak는 관측 대상과 범위가 다르다. [Phase 2 측정 범위](08_INFERENCE_BENCHMARK.md)

실측 파일은 `CARLA/runs/20261130-165157-517736-25975-timed/`의 `evaluation/checkpoint_endpoint.json`, `evaluation/metric_info.json`, `ticks.json`, `summary.json`, `hardware.jsonl`, `gpu-processes.log`다.

| 완료 기준 | 판정 |
|---|---|
| Phase 1 의존성·LEAD 추적 소스·Phase 2 seed 0 해시 | PASS |
| 표준 CARLA와 공식 추가 지도 설치 · Epic 서버 · 버전 · Town07 API와 BGRA | PASS |
| 공식 센서 경로 · 동기 6뷰 · Ego/navigation · GPU 계획 · 공식 제어 · 실제 이동 | PASS |
| 공식 Town04와 Town07 경로 종료 및 평가 JSON | PASS |
| 하드웨어와 폐루프 단계별 계측, 별도 공식 영상 실행 | PASS |
| 렌더링·물리·센서 전송의 개별 내부 시간 | NOT TESTED. 전체 wall-clock tick 지연에는 포함 |
| 전체 Bench2Drive, A5000 학습, MORAI 실시간 배포 | NOT TESTED · 후속 단계 |
