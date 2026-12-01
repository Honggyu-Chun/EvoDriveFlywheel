# Phase 6 SIM 전체 영상과 상세 증거

EDFW-P6-W3-SIM-VIDEO-TIERS / P6-SIM-003·006·007·010. Set A의 종료 기록과 두 봉인을 보존한다. 이 변경은 캡처와 Export 계층에 적용한다. [단일 서버 실행 절차](31_PHASE6_SIM_LIVE_ADAPTER.md) · [원본 Attempt Export 계약](32_PHASE6_SIM_LIVE_EXPORT.md)

## 캡처 프로필

| 선택 | 역할과 범위 |
| --- | --- |
| --route-video | 첫 evaluator world tick부터 끝까지 시뮬레이션 약 4 Hz. 이미 등록된 6 Camera의 128×128 타일을 384×256 MJPEG/Matroska로 기록한다. baseline/light/full 및 Full Reference와 독립이다. Frame 참조를 위해 이 옵션은 v0.1 관측 기록도 활성화한다. |
| --evidence-mode full --six-camera-evidence | 기존 Level A 공식 사건과 Level B 검출 ID의 10초 pre/5초 post. 시뮬레이션 약 4 Hz로 같은 Agent 입력의 원해상도 384×384 JPEG quality 95를 저장하고, 같은 tick의 제어와 주변 문맥을 붙인다. |
| --full-reference | 기존 전방 카메라 매 evaluator tick의 제한 참조. 단일 Camera 20 Hz 기록과 별도 한도·역할을 유지한다. |
| 세 추가 옵션 생략 | 기존 모드의 공식 출력과 계측을 사용한다. |

오버뷰 타일은 위에 전방 좌·정면·우, 아래에 후방 좌·정면·우 순서다. 고정 LEAD calibration으로 확인한 센서 yaw 중심은 0°, 57.5°, 122.5°, 180°, 237.5°, 302.5°이고 각 수평 FOV는 60°다. 기하학적 방위각 합집합은 약 350°이며 좌우에 각각 5° 틈이 있다. 실제 환경의 가림과 객체 분별력은 Pilot에서 확인한다.

같은 World Frame과 원본 센서 시각이 맞는 카메라만 사용한다. 하나 이상의 타일이 누락됐을 때 빈 타일은 이름과 이유를 남긴다. 전부 없으면 프레임을 생략한다. 원본 PTS는 실제 시뮬레이션 시각 간격에 맞추고, 드롭된 간격을 메우거나 직전 프레임을 복제하지 않는다. 예정 샘플 수, 실제 시작·끝, gap 사유와 시각, 파일 cap과 partial 상태를 기록한다.

## 사건 증거

한 샘플의 '.frame'은 ZIP_STORED 컨테이너다. 각 'rgb_N.jpg'의 길이·SHA를 기록하고, 관측된 BGRA의 원본 바이트 SHA도 별도로 남긴다. JPEG는 해상도를 유지하는 손실 압축이다. Calibration에는 CARLA Ego mount의 위치와 회전, 실제 LEAD pinhole 내부 파라미터, OpenCV Camera→ISO 8855 IMU 4×4 변환, 등록된 센서와 모델 입력 순서가 있다.

'PolicyRunner.forward'에 실제로 들어간 batch에서 RGB의 shape·dtype·바이트·SHA를 기록하고 작은 입력의 원바이트를 저장한다. 값을 정확히 복원할 수 있고 예산 안에 들어가면 RGB를 lossless PNG로 같이 저장한다. DATA 수신 시 PNG에서 float32 NCHW 원바이트를 복원해 실제 forward 입력 SHA와 비교한다. 복원본이 없는 경우 digest-only 이유를 남긴다. 관측한 현재 생성 Prediction과 실제 성공한 Ego apply_control에 쓰인 Prediction/Control은 각각 연결되며, 둘이 다를 수 있다.

상세 문맥은 같은 WorldSnapshot의 Ego 인접 40m에서 확인한 Actor 최대 24개, 월드 위치·속도·pose, 조회된 native type/bbox, 지도와 Ego lane을 포함한다. 최대 4,096개 snapshot을 확인하고 공간·수량·시각 범위와 잘림을 기록한다. 이벤트의 ID, Actor, 발생/최초 관측 시각과 원본 증거는 기존 'phase6-evidence/signals.jsonl'과 연결한다. 활성과 노출의 판정은 기존 관측 경계를 유지한다.

Semantic, depth, bbox, BEV semantic, radar features와 radar predictions의 실제 반환 여부를 기록한다. 공식 설정에서 꺼진 것은 'configured_off', 반환 값이 관측되지 않은 것은 'not_returned', 값이 있으나 예산상 텐서를 기록하지 않는 것은 'present_metadata_only'로 둔다. 시점·센서·제어·지도·Actor 근거가 비었으면 null과 사유를 기록한다. 보조 head를 별도로 실행하거나 Controller 결정을 재계산하지 않는다.

## DATA의 추가 파일 역할

기존 'phase6/v0.1'과 'sim_evaluation_attempt/v1'을 유지한다. 새 플래그를 선택한 Run에만 'phase6_video_tiers'가 추가되고, 봉인 Manifest의 'profile.video_tiers'와 'video_tiers'가 설정 및 실제 결과를 각각 나타낸다. 기존 합성 및 D-009 봉인의 파일과 SHA가 유지된다. 실제 수신 시 지원 역할을 확인하는 SIM Export 검증기를 사용한다.

| 상대 파일 | Manifest 역할 |
| --- | --- |
| phase6-tiers/status.json | video_tiers_status |
| phase6-tiers/gaps.jsonl | video_tiers_gap_journal |
| phase6-tiers/route-frames.jsonl | route_overview_source_index |
| phase6-tiers/route-pts.jsonl | route_overview_pts_index |
| phase6-tiers/route.mkv | route_overview_video |
| phase6-tiers/route-jpeg/<world_frame>.jpg | route_overview_jpeg |
| phase6-tiers/calibration.json | camera_calibration |
| phase6-tiers/camera-clips.jsonl | six_camera_event_index |
| phase6-tiers/camera-packs/<clip_id>-<world_frame>.frame | six_camera_event_pack |

DATA는 기존 PTS·공식 이벤트·관측 순서를 대조하고, 증거 camera frame과 실제 제어, calibration SHA, 각 JPEG/PNG 원바이트를 검증한다. 'route_overview_video', 전방 이벤트 클립, 'full_reference_video'는 별개로 보여 준다. 상세 팩은 정지 프레임 자료다. 각 파일의 역할·길이·해시와 평가 전용 상태, 동일 ID 다른 봉인·요청되지 않은 미디어 차단·Pilot 총 2 GiB 한도를 적용한다.

오버뷰 최대 1,024프레임, JPEG당 48 KiB, JPEG와 MKV 각각 48 MiB다. 상세 ZIP은 프레임당 2 MiB, Camera JPEG당 160 KiB, lossless RGB당 1 MiB, 상세 디스크 256 MiB다. Ring 41프레임, queue 64개, 활성 clip 8개이며 ring+queue payload 합계 96 MiB와 추가 저널 16 MiB를 넘기지 않는다. Actor·입력·샘플 수와 각 payload를 제한한다. 요청된 저장 한도와 실제 누락 범위를 남기며, 불완전 영상이나 인덱스는 검증된 원본을 덮어쓰지 않는다.

과거 27529의 6카메라 RGB를 CPU에서 재생했다. 오버뷰 80프레임의 MKV는 721,363바이트였다. 상세 팩 60프레임은 71,220,348바이트이며, 56프레임의 RGB를 byte-exact하게 복원할 수 있었다. 나머지 네 프레임의 입력은 용량 한도 때문에 digest-only다. 오버뷰만 처리한 루프는 p95 1.64 ms, 오버뷰와 상세 팩을 함께 처리한 루프는 p95 65.52 ms였다. 두 값은 CPU 재생의 캡처 비용이다. 실제 GPU tensor 복사와 Actor RPC 지연은 Pilot 대상이다.

### 브라우저 파생 영상

원본 MKV와 PTS는 봉인 안에 보존한다. 브라우저용 H.264은 봉인 밖의 승인된 파생 폴더에 만든다. 아래 명령은 MP4의 실제 프레임 수, PTS↔world frame 대응, 원본·파생·인덱스 SHA를 감사한다. 픽셀은 회색조 오차로 순서를 점검한다. 브라우저 파생은 이 계약의 원본 영상 역할에 넣지 않는다.

```bash
runtime="${EVO_PROJECT_ROOT:?set the approved absolute project root}"
work="$runtime/CARLA/runs/phase6-w1/worktree"
bundle="${BUNDLE:?verified sealed Attempt}"
derived="$work/CARLA/runs/phase6-w3-pilot/browser/${ATTEMPT_ID:?Attempt identifier}"
test "$(realpath -m "$derived")" = "$derived"
case "$bundle/" in "$runtime/"*) ;; *) exit 1 ;; esac
test "$(realpath -e "$bundle")" = "$bundle"
install -d -m 700 "$derived"
ffmpeg -v error -n -threads 1 -i "$bundle/phase6-tiers/route.mkv" \
  -an -vsync 0 -c:v libx264 -bf 0 -threads 1 -pix_fmt yuv420p "$derived/route.mp4"
"$runtime/TFv6/.venv/bin/python" -B "$work/CARLA/tools/phase6_browser_audit.py" \
  --project-root "$runtime" --source "$bundle/phase6-tiers/route.mkv" \
  --derivative "$derived/route.mp4" --timeline "$bundle/phase6-tiers/route-pts.jsonl" \
  > "$derived/route-audit.json"
```

### 별도 승인 후 파일럿 입력

단일 서버의 RPC가 확인되고 Manager가 Pilot을 지정한 뒤 기존 Runner에 다음 옵션을 사용한다. 전용 슬롯과 포트 계획은 단일 서버 절차에 있다. Full Reference 비교가 지정되면 해당 Route의 독립 Attempt에 '--full-reference'를 추가한다.

```bash
"${runner[@]}" run "${ports[@]}" --set dev10 --route 3255 --route 26405 \
  --evidence-mode full --route-video --six-camera-evidence --runs-dir "$pilot/dev-video-tiers"
```

현 단계의 결과는 CPU fixture와 과거 RGB 재생이다. CARLA 동기 tick, 6대 동시 영상 유효성, 처리 지연, 렌더링 경합과 폐루프 점수 비교는 실제 Pilot에서 계측한다.
