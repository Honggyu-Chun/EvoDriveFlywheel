const signals = {
  ego_speed: 'Ego 속도', target_speed: '적용 목표 속도', actor_speed: '관련 Actor 속도',
  clearance: '같은 차로 차체 간격', ttc: 'TTC', headway: 'Headway', acceleration: '가속도', jerk: 'Jerk',
  steering: '조향', throttle: 'Throttle', brake: 'Brake', cross_track_error: '횡방향 추종 오차',
  route_progress: '경로 진행률',
};
const markerTypes = {
  scenario_activation: ['시나리오 활성', '#5b6b7c'], exposure_start: ['노출 시작', '#14734e'],
  candidate: ['위험 후보', '#80570a'], failure_detection: ['실패 감지', '#a2490a'],
  official_failure: ['공식 실패', '#aa2840'], recovery: ['회복', '#214f9a'], event_end: ['이벤트 종료', '#713d98'],
};
const markerBasis = {
  first_recorded: '최초 확인 기록', occurred: '발생', first_observed: '최초 관측', official_trigger: '공식 Trigger',
  candidate: '후보', detected: '감지', recovery_candidate: '후보', recovery_confirmed: '확인', ended: '종료',
};
const missing = {
  infrastructure_error: '인프라 오류로 차량 계측이 생성되지 않았습니다.',
  observations_not_recorded: '차량 계측 기록이 없습니다.',
  no_observations_in_requested_page: '이 범위에 차량 계측 기록이 없습니다.',
  snapshot_velocity_not_recorded: '이 프레임에는 차량 Snapshot 속도가 기록되지 않았습니다.',
  applied_target_speed_not_recorded: '이 프레임에 적용된 Controller 목표 속도가 기록되지 않았습니다.',
  same_frame_actor_velocity_not_recorded: '같은 시각의 상세 팩에 관련 Actor의 월드 속도가 없습니다.',
  same_frame_actor_velocity_conflicting: '같은 시각에 관련 Actor의 여러 속도 값이 기록되어 있습니다.',
  related_actor_not_identified: '선택한 이벤트에서 관련 Actor 한 명을 특정할 수 없습니다.',
  same_frame_risk_signal_not_recorded: '이 프레임에 관련 Actor의 같은 차로 위험 신호가 없습니다.',
  applicable_risk_value_not_recorded_or_conflicting: '이 프레임의 유효한 위험 지표 값을 확정할 수 없습니다.',
  risk_context_inapplicable_or_unresolved: '같은 차로 위험 지표의 적용 조건을 확인할 수 없습니다.',
  headway_not_recorded_or_validated: '이 실행에 검증된 Headway 기록이 없습니다.',
  acceleration_not_recorded: '이 실행에 동일 시각 가속도 기록이 없습니다.',
  jerk_not_recorded: '이 실행에 동일 시각 Jerk 기록이 없습니다.',
  applied_steering_not_recorded: '이 프레임에 적용된 조향값이 기록되지 않았습니다.',
  applied_throttle_not_recorded: '이 프레임에 적용된 Throttle 값이 기록되지 않았습니다.',
  applied_brake_not_recorded: '이 프레임에 적용된 Brake 값이 기록되지 않았습니다.',
  multiple_same_frame_applications: '같은 프레임에 적용 제어가 여러 건 기록되었습니다.',
  cross_track_reference_not_validated: '검증된 추종 기준선과 오차 값이 없습니다.',
  per_frame_route_progress_not_recorded: '프레임별 경로 진행률이 기록되지 않았습니다.',
  marker_clock_not_recorded: '시각이 확인되지 않았습니다.',
  marker_clock_not_matched: '동일 시각의 관측 Frame을 확인할 수 없습니다.',
  marker_evidence_not_recorded: '시점이 기록되지 않았습니다.',
  risk_lifecycle_inconsistent: '위험 신호의 상태 순서가 일치하지 않아 시점과 근거를 확인할 수 없습니다.',
};
const describe = (reason) => missing[reason] ?? (reason ? `원본 기록 사유 · ${reason}` : '기록 없음');
const plotColor = '#326bd0';
const number = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 4 });

function windows(world) {
  if (world == null) return [null, null];
  const start = Math.max(0, Math.floor(world / 64) * 64 - 16);
  return [start, start + 95];
}

function trail(samples, point) {
  return samples.flatMap((sample, index) => {
    const vertex = point(sample);
    return index && sample.world_frame !== samples[index - 1].world_frame + 1 ? [null, vertex] : [vertex];
  });
}

export function nativeTimeseries({ base, scope, api, get, button, formatTime, draw, seek }) {
  const signal = get('series-signal'), chart = get('control-plot');
  const current = get('series-current'), status = get('series-window'), source = get('series-source');
  let frame = null, key, request, data;
  signal.replaceChildren(...Object.entries(signals).map(([id, label]) => new Option(label, id)));
  get('native-series').hidden = false;
  get('control-legend').hidden = false;
  get('control-legend').textContent = '파란 점은 원본 관측값입니다. 위쪽 색 표시는 이벤트이며 점선은 현재 영상 프레임입니다.';
  get('series-path-note').hidden = true;

  function renderMarkers() {
    get('series-markers').replaceChildren(...Object.entries(markerTypes).map(([kind, [label, color]]) => {
      const li = document.createElement('li'), name = document.createElement('strong');
      name.style.color = color;
      name.textContent = label;
      li.append(name, ' · ');
      const items = data?.markers.filter((item) => item.type === kind) ?? [];
      if (!items.length) li.append(data ? data.marker_status[kind] == null ? '현재 구간 밖에 기록 있음' : describe(data.marker_status[kind]) : '불러오는 중');
      for (const item of items) {
        const basis = markerBasis[item.basis] ?? item.basis;
        if (item.simulation_time_us == null) {
          li.append(`${basis} ${describe(item.missing_reason)} `);
        } else {
          const jump = button(`${basis} ${formatTime(item.simulation_time_us)} · Frame ${item.world_frame}`, () => seek(item.world_frame));
          jump.title = [data.sources[item.source], item.evidence_reason && describe(item.evidence_reason)].filter(Boolean).join(' · ');
          li.append(jump);
        }
      }
      return li;
    }));
  }

  function render() {
    const samples = data?.samples ?? [];
    const sample = samples.find((item) => item.world_frame === frame);
    const metric = signal.value;
    const value = sample?.values[metric];
    const unit = data?.metrics[metric]?.unit;
    current.textContent = [
      frame == null ? '선택 Frame 없음' : `World Frame ${frame}`,
      sample ? formatTime(sample.simulation_time_us) : null,
      value?.value != null ? [number.format(value.value), unit].filter(Boolean).join(' ')
        : data ? describe(value?.missing_reason ?? data.reason) : '물리량 불러오는 중',
    ].filter(Boolean).join(' · ');
    source.textContent = value?.source ? [
      data.sources[value.source],
      ['actor_speed', 'ttc', 'clearance'].includes(metric) ? `Actor ${sample.actor_id}` : null,
      ['applied_target', 'applied_control'].includes(value.source) ? sample.applied_control_id : null,
    ].filter(Boolean).join(' · ') : '';
    const ticks = [...samples, ...(data?.markers ?? [])].filter((item) => item.simulation_time_us != null)
      .map((item) => item.simulation_time_us);
    const range = ticks.length ? [Math.min(...ticks), Math.max(...ticks)] : null;
    status.textContent = range ? `시뮬레이션 ${formatTime(range[0])}–${formatTime(range[1])} · 원본 관측 ${samples.length}건`
      + (data.markers_truncated ? ' · 일부 이벤트 시점만 표시' : '') : '';
    draw(chart, [{color: plotColor, points: trail(samples, (item) => item.values[metric].value == null
      ? null : [item.simulation_time_us / 1e6, item.values[metric].value])}],
    sample ? sample.simulation_time_us / 1e6 : null, {
      domain: range?.map((time) => time / 1e6),
      labelY: (value) => [number.format(value), unit].filter(Boolean).join(' '),
      markers: data?.markers.filter((item) => item.simulation_time_us != null).map((item) => ({
        x: item.simulation_time_us / 1e6, color: markerTypes[item.type][1],
        lane: Object.keys(markerTypes).indexOf(item.type),
      })),
    });
  }

  function clearPage() {
    data = null;
    renderMarkers();
  }

  signal.onchange = render;
  return async function sync(world, event = null) {
    frame = world;
    const [start, end] = windows(world);
    const url = new URL(`${base}/series`, location.origin);
    if (event != null) url.searchParams.set('event_id', event);
    if (start != null) {
      url.searchParams.set('start_frame', start);
      url.searchParams.set('end_frame', end);
    }
    if (key !== url.href) {
      key = url.href;
      clearPage();
      const pending = api(key);
      request = pending;
      render();
      try {
        const result = await pending;
        if (request !== pending) return null;
        if (result.manifest_sha256 !== scope[2] || result.evaluation_run_id !== scope[0] || result.attempt_id !== scope[1]) {
          throw new Error('시계열의 평가 Run, Attempt 또는 봉인이 일치하지 않습니다.');
        }
        data = result;
        renderMarkers();
      } catch (error) {
        if (request !== pending) return null;
        key = null;
        render();
        throw error;
      }
    }
    render();
    return data;
  };
}
