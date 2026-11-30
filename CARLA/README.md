# CARLA

LEAD의 공식 평가 경로에서 TFv6를 실행하는 연구 환경이다. 시뮬레이터 설치물과 실험 결과는 로컬에 두며, 기존 `TFv6/`의 가상환경·LEAD·체크포인트를 사용한다.

```text
CARLA/
├── sim/     CARLA 0.9.16 서버와 지도
├── cache/   설치 압축 파일과 다운로드 로그
├── runs/    주행별 평가 JSON, 계측, 영상
├── data/    향후 공식 py123d 데이터 저장 위치
└── tools/   서버 연결 검사와 공식 평가 실행 도구
    └── probe/   공식 평가 프로세스의 계측
```

처음 설치할 때는 [환경 구축](../docs/11_CARLA_ENVIRONMENT_SETUP.md), 센서·정책·제어 흐름을 이해할 때는 [폐루프 구조](../docs/12_CARLA_CLOSED_LOOP_PIPELINE.md), 실험 재현에는 [베이스라인 검증](../docs/13_CARLA_BASELINE_VERIFICATION.md)을 참고한다.
