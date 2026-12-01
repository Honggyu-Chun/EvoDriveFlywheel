const layers = {
  applied_spatial: ['적용 Spatial Route', '#b65c0a', [], 'square', true, 'applied'],
  generated_spatial: ['신규 Spatial Route', '#b65c0a', [8, 4], 'diamond', true, 'generated'],
  applied_temporal: ['적용 Temporal Waypoint', '#6e3aa6', [5, 5], 'circle', true, 'applied'],
  generated_temporal: ['신규 Temporal Waypoint', '#6e3aa6', [2, 4], 'diamond', true, 'generated'],
  controller_reference: ['실제 Controller 조향 기준', '#007b78', [9, 3, 2, 3], 'square', false, 'applied'],
  ego_observed_track: ['관측 Ego 궤적', '#2467c7', [], 'circle', true, 'world'],
  retrospective_ego_track: ['후향 · 실제 미래 Ego 궤적', '#216c97', [3, 5], 'diamond', false, 'world'],
  official_navigation_route: ['실행 중 공식 Navigation Route', '#505866', [7, 4], null, false, 'world'],
  official_route_keypoints: ['공식 XML 정적 경유점', '#505866', [2, 5], 'square', false, 'world'],
  expert_reference: ['동일 관측 Expert Reference', '#167445', [], 'circle', false, 'world'],
  nearby_world_actors: ['GT Actor 위치', '#334155', [], 'square', true, 'world'],
  predicted_actor: ['모델의 Actor 예측', '#9d386e', [2, 5], 'diamond', false, 'applied'],
  map_lane_geometry: ['도로·차로 경계', '#657587', [10, 4], null, false, 'world'],
  risk_geometry: ['위험·충돌 영역', '#b62b35', [6, 3], null, false, 'world'],
};
const reasonText = {
  infrastructure_error: '인프라 오류로 관측이나 계획이 생성되지 않았습니다.',
  observations_not_recorded: '관측이 생성되지 않았습니다.',
  dense_runtime_route_not_recorded_in_producer: '주행 중 사용된 조밀한 경로 원본 미기록',
  pinned_route_xml_unavailable: '해시가 고정된 공식 XML을 이 호스트에서 조회할 수 없음',
  pinned_route_xml_digest_mismatch: '공식 XML과 이 Attempt의 경로 해시 불일치',
  pinned_route_xml_identity_mismatch: '공식 XML의 Route 또는 Town 불일치',
  route_xml_hash_not_recorded: 'Run의 공식 XML 해시 미기록',
  pinned_route_xml_geometry_invalid: 'XML 경유점 확인 불가',
  bounded_actor_snapshot_not_retained_for_frame: '이 관측에 맞는 CARLA Actor Snapshot 미기록',
  conflicting_same_frame_actor_snapshots: '이 관측에 묶인 Actor Snapshot끼리 불일치',
  no_actor_forecast_with_bound_as_of_source_in_seal: '이 시점에 묶인 Actor 예측 원본 미기록',
  no_independent_expert_reference_bound_to_this_observation: '이 관측에 정합된 독립 Expert 원본 미기록',
  no_verified_map_geometry_in_seal: '검증된 도로·차로 경계 좌표 미기록',
  no_verified_risk_region_geometry_in_seal: '정합된 위험 영역 좌표 미기록',
  no_applied_control_for_frame: '이 프레임의 적용 제어 미기록',
  multiple_same_frame_applications: '적용 제어가 여러 건이어서 기준을 특정할 수 없음',
  applied_controller_reference_not_recorded: '실제 Controller 입력 근거 미기록',
  controller_channel_evidence_not_recorded: '이 제어 채널의 실제 입력 근거 미기록',
  controller_internal_target_not_recorded: 'Controller 내부 추종 목표 미기록',
  no_prediction_generated_for_observation: '이 관측으로 생성된 예측 미기록',
  planning_geometry_not_recorded: '계획 좌표 미기록',
  missing_applied_prediction: '실제 Control이 사용한 예측과 원래 관측 연결 미확인',
  ego_world_poses_not_recorded: '선택 프레임까지의 월드 Ego 자세 미기록',
  future_ego_poses_not_recorded: '선택 프레임 이후의 월드 Ego 자세 미기록',
  unverified_coordinate_system: '원본 좌표계·축·단위를 확인할 수 없음',
};
const describe = (reason) => reasonText[reason] ?? reason ?? '기록 없음';
const info = (value) => value?.state === 'AVAILABLE' ? value.value : null;
const geometry = (item) => item?.value?.points ?? [];
const isPoint = (point) => Array.isArray(point) && point.length >= 2 && point.slice(0, 2).every(Number.isFinite);

function sampleLines(track) {
  return track.samples.flatMap((row, index) => index && row.world_frame !== track.samples[index - 1].world_frame + 1
    ? [null, row.xyz_m] : [row.xyz_m]);
}

function dot(ctx, x, y, marker) {
  if (marker === 'square') return ctx.fillRect(x - 3, y - 3, 6, 6);
  ctx.beginPath();
  if (marker === 'diamond') {
    ctx.moveTo(x, y - 4);
    ctx.lineTo(x + 4, y);
    ctx.lineTo(x, y + 4);
    ctx.lineTo(x - 4, y);
    ctx.closePath();
  } else ctx.arc(x, y, 3, 0, 2 * Math.PI);
  ctx.fill();
}

function projection(canvas, domain, model) {
  const {width, height} = canvas, margin = 25;
  const horizontal = model ? 1 : 0, vertical = model ? 0 : 1;
  const xs = domain.map((point) => point[horizontal]), ys = domain.map((point) => point[vertical]);
  const loX = Math.min(...xs), hiX = Math.max(...xs), loY = Math.min(...ys), hiY = Math.max(...ys);
  const scale = Math.min((width - 2 * margin) / Math.max(hiX - loX, 0.5),
    (height - 2 * margin) / Math.max(hiY - loY, 0.5));
  return (point) => [width / 2 + (point[horizontal] - (hiX + loX) / 2) * scale,
    height / 2 - (point[vertical] - (hiY + loY) / 2) * scale];
}

function plot(canvas, lines, domain, model) {
  const ctx = canvas.getContext('2d');
  const {width, height} = canvas;
  ctx.clearRect(0, 0, width, height);
  ctx.font = '12px sans-serif';
  ctx.fillStyle = '#536477';
  ctx.fillText(model ? '+X 전방 ↑ · +Y 우측 → (m)' : 'World +X → · +Y ↑ (m)', 9, 16);
  if (!domain.length) return;
  const project = projection(canvas, domain, model);
  if (model) {
    const [x, y] = project([0, 0]);
    ctx.strokeStyle = '#cbd5e1';
    ctx.lineWidth = 1;
    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.moveTo(x, 24);
    ctx.lineTo(x, height - 10);
    ctx.moveTo(9, y);
    ctx.lineTo(width - 9, y);
    ctx.stroke();
    ctx.fillText('0', x + 5, y + 13);
  }
  for (const {points, color, dash, marker, width: lineWidth, connect} of lines) {
    ctx.strokeStyle = ctx.fillStyle = color;
    ctx.lineWidth = lineWidth;
    ctx.setLineDash(dash);
    ctx.beginPath();
    let linked = false;
    for (const point of points) {
      if (!isPoint(point)) { linked = false; continue; }
      const [x, y] = project(point);
      if (linked && connect) ctx.lineTo(x, y);
      else ctx.moveTo(x, y);
      linked = true;
    }
    ctx.stroke();
    if (marker) for (const point of points.filter(isPoint)) dot(ctx, ...project(point), marker);
  }
  ctx.setLineDash([]);
}

export function nativePlanning({base, scope, api, get, formatTime, checkedLink}) {
  const panel = get('native-planning'), status = get('planning-state');
  const input = {}, states = {}, detailLists = {}, layerRecords = {};
  let config, current, anticipated = null, future, futureVersion = 0, loadingFuture = false, error;
  const matches = ({evaluation_run_id, attempt_id, manifest_sha256}) =>
    [evaluation_run_id, attempt_id, manifest_sha256].every((value, index) => value === scope[index]);
  const atSameAnchor = (a, b) => ['world_frame', 'observation_id', 'simulation_time_us', 'route_time_us', 'monotonic_time_ns']
    .every((key) => a[key] === b[key]);
  const timeOf = (at) => at ? `Frame ${at.world_frame} · ${at.observation_id ?? '관측 ID 미기록'} · 시뮬레이션 ${formatTime(at.simulation_time_us)} · 주행 ${formatTime(at.route_time_us)}` : '기록 없음';
  const coordinates = (xy) => `[${xy.join(', ')}] m`;

  function appendSource(node, ref) {
    if (!ref) return;
    const name = ref.file, row = document.createElement('div');
    if (name.startsWith('phase6/') || name.startsWith('phase6-tiers/') || name === 'run.json') {
      const link = document.createElement('a');
      link.href = checkedLink(`${base}/artifacts/${name.split('/').map(encodeURIComponent).join('/')}`);
      link.textContent = name;
      row.append(link);
    } else row.append(name);
    row.append(` · SHA-256 ${ref.file_sha256}`);
    if (ref.field) row.append(` · ${ref.field}`);
    if (ref.world_frame != null) row.append(` · ${timeOf(ref)}`);
    node.append(row);
  }

  function entry(id, facts = {}) {
    const [, color, dash, marker, , group] = layers[id];
    const {series = [], rows = [], source, reason, configuredState, lineWidth = 3, connect = true} = facts;
    return {id, color, dash, marker, group, series, rows, source, reason, lineWidth, connect,
      available: configuredState ?? series.some((line) => line.some(isPoint))};
  }

  function planData(id, predictions, field, missing) {
    const items = predictions.map((prediction) => ({prediction, item: prediction[field]}));
    return entry(id, {
      series: items.map(({item}) => geometry(item)),
      rows: items.map(({prediction, item}) => {
        const points = geometry(item), offsets = item?.value?.time_offsets_us;
        const status = prediction.matches_applied_prediction && id.startsWith('generated')
          ? ' · 이 프레임의 적용 예측과 동일' : id.startsWith('generated') ? ' · 이 프레임의 실제 적용과 별도' : '';
        return {text: `${prediction.prediction_id}${status} · 입력 ${timeOf(prediction.input_observation)} · ${points.length
          ? `첫 XY ${coordinates(points[0])} · ${points.length}점` : describe(item?.reason)}`,
        source: item?.source, additional: offsets ? `입력 관측 기준 Waypoint 오프셋 ${offsets.map(formatTime).join(', ')}` : null};
      }),
      reason: missing ?? items[0]?.item?.reason,
    });
  }

  function trackData(id, layer) {
    const item = info(layer);
    return entry(id, {series: item ? [sampleLines(item)] : [], source: layer?.source, reason: layer?.reason,
      rows: item?.samples.map((row) => ({text: `${timeOf(row)} · ${row.xyz_m ? coordinates(row.xyz_m) : '위치 미기록'}`})) ?? []});
  }

  function controllerData(layer) {
    const used = info(layer), steer = info(used?.channels.steer), points = steer?.geometry?.points ?? [];
    return entry('controller_reference', {
      series: [points], lineWidth: 7, reason: used?.channels.steer.reason ?? layer?.reason,
      source: layer?.source,
      rows: points.length ? [{text: `${used.control_id} → ${used.prediction_id} · ${steer.modality} · 첫 XY ${coordinates(points[0])}`,
        source: used.channels.steer.source}] : [],
    });
  }

  function actorData(data) {
    const sample = info(data), actors = sample?.actors;
    return entry('nearby_world_actors', {series: actors ? [actors.map((actor) => actor.origin_world_m)] : [],
      rows: actors ? [{text: `기록된 Snapshot Actor ${actors.length}명${sample.radius_m != null ? ` · 반경 ${sample.radius_m} m` : ''}${sample.truncated ? ' · 표본 제한 있음' : ''}`},
        ...actors.map((actor) => ({text: `Actor ${actor.actor_id} · ${actor.type_id ?? '유형 미기록'} · ${coordinates(actor.origin_world_m)}`}))] : [],
      configuredState: Array.isArray(actors), connect: false, source: data?.source,
      reason: data?.reason});
  }

  function modelClock(node, predictions, applied) {
    node.textContent = predictions.length ? predictions.map((item) =>
      `${item.prediction_id} · 입력 Frame ${item.input_observation.world_frame} · ${formatTime(item.input_observation.simulation_time_us)}`).join(' / ')
      + (applied ? ` · 적용 ${applied.control_id} @ Frame ${current.anchor.world_frame}${applied.prediction_age_us == null
        ? '' : ` · 예측 시간차 ${formatTime(applied.prediction_age_us)}`}` : '') : '계획 연결 미확인';
  }

  function renderController(layersAtFrame) {
    const layer = layersAtFrame.controller_reference, used = info(layer);
    const parent = get('planning-controller');
    parent.replaceChildren();
    if (!layer) return;
    const note = document.createElement('p');
    note.textContent = used
      ? `실제 Controller Reference · ${used.control_id} · ${used.prediction_id} · 적용 Frame ${layer.source.world_frame} · ${formatTime(layer.source.simulation_time_us)}`
      : `실제 Controller Reference · ${describe(layer.reason)}`;
    parent.append(note);
    if (!used) return;
    const list = document.createElement('details'), title = document.createElement('summary');
    title.textContent = '조향·Throttle·Brake 채널과 원본';
    list.append(title);
    appendSource(list, layer.source);
    for (const [name, channel] of Object.entries(used.channels)) {
      const row = document.createElement('div');
      const value = info(channel);
      row.append(`${name} · ${value ? value.modality : describe(channel.reason)}${value?.target_speed_mps == null ? '' : ` ${value.target_speed_mps} m/s`}`);
      appendSource(row, channel.source);
      list.append(row);
    }
    const reason = document.createElement('div');
    reason.textContent = describe(used.internal_tracker_target.reason);
    list.append(reason);
    parent.append(list);
  }

  function renderLayer(item) {
    const {id, available, rows, source, reason} = item, toggle = input[id];
    layerRecords[id] = item;
    toggle.disabled = !available && (id !== 'retrospective_ego_track' || !current || !config?.coordinate_frames.carla_world);
    states[id].textContent = available ? (rows[0]?.text ?? '기록 있음')
      : id === 'retrospective_ego_track' && loadingFuture ? '후향 기록 조회 중'
      : id === 'retrospective_ego_track' && !toggle.checked && current ? '선택하면 이후 원본 관측을 조회'
      : describe(reason);
    const holder = detailLists[id];
    holder.hidden = !source && !rows.some((row) => row.source || row.additional) && rows.length < 2;
    if (holder.open) renderSources(id);
  }

  function renderSources(id) {
    const {rows, source} = layerRecords[id];
    const detail = detailLists[id].lastElementChild;
    detail.replaceChildren();
    appendSource(detail, source);
    for (const row of rows) {
      const text = document.createElement('p');
      text.textContent = row.text;
      detail.append(text);
      appendSource(detail, row.source);
      if (row.additional) detail.append(row.additional);
    }
  }

  function render() {
    const data = current?.layers ?? {};
    const applied = info(data.applied_plan), generated = info(data.newly_generated_predictions) ?? [];
    const used = applied?.prediction ? [applied.prediction] : [];
    const objects = [
      controllerData(data.controller_reference),
      planData('applied_spatial', used, 'route_xy_m', data.applied_plan?.reason ?? (used.length ? null : 'missing_applied_prediction')),
      planData('generated_spatial', generated, 'route_xy_m', data.newly_generated_predictions?.reason),
      planData('applied_temporal', used, 'waypoints_xy_m', data.applied_plan?.reason ?? (used.length ? null : 'missing_applied_prediction')),
      planData('generated_temporal', generated, 'waypoints_xy_m', data.newly_generated_predictions?.reason),
      trackData('ego_observed_track', data.ego_observed_track),
      trackData('retrospective_ego_track', future),
      actorData(data.nearby_world_actors),
    ];
    for (const id of Object.keys(layers).filter((key) => !objects.some((item) => item.id === key))) {
      const item = data[id] ?? config?.[id];
      const points = geometry(item);
      objects.push(entry(id, {series: [points], source: item?.source, reason: item?.reason,
        rows: points.length ? [{text: `실행 전 고정 XML · ${points.length}개 경유점`}] : [],
        connect: id !== 'official_route_keypoints'}));
    }

    const selected = [];
    for (const item of objects) {
      const family = item.group === 'world' ? 'carla_world' : 'tfv6_plan_ego';
      if (item.id !== 'official_route_keypoints' && item.available && !config?.coordinate_frames[family]) {
        item.available = false;
        item.reason = 'unverified_coordinate_system';
      }
      if (!item.available && !item.reason) item.reason = config?.reason ?? error;
      renderLayer(item);
      if (item.available && input[item.id].checked) selected.push(item);
    }
    const seriesFor = (group) => selected.filter((item) => item.group === group)
      .flatMap((item) => item.series.map((points) => ({...item, points, width: item.lineWidth})));
    const modelDomain = [[0, 0], ...objects.filter((item) => item.group !== 'world' && item.available)
      .flatMap((item) => item.series.flat()).filter(isPoint)];
    plot(get('planning-applied-plot'), seriesFor('applied'), modelDomain, true);
    plot(get('planning-generated-plot'), seriesFor('generated'), modelDomain, true);
    const world = seriesFor('world');
    plot(get('planning-world-plot'), world, world.flatMap((item) => item.points).filter(isPoint), false);
    modelClock(get('planning-applied-clock'), used, applied);
    modelClock(get('planning-generated-clock'), generated);
    const lane = info(data.lane_at_observation);
    get('planning-world-context').textContent = [
      config?.route.town,
      lane ? `도로 ${lane.road_id} · 차로 ${lane.lane_id} (식별 정보)` : '차로 식별 정보 미기록',
      'CARLA map X/Y',
    ].filter(Boolean).join(' · ');
    status.textContent = error ?? (config?.reason ? describe(config.reason) : current ? timeOf(current.anchor)
      : anticipated == null ? '선택 Frame 없음' : `Frame ${anticipated} 계획 불러오는 중`);
    renderController(data);
  }

  function clearFuture() {
    futureVersion++;
    future = null;
    loadingFuture = false;
    input.retrospective_ego_track.checked = false;
  }
  async function loadFuture() {
    const version = ++futureVersion;
    const anchor = current?.anchor;
    future = null;
    loadingFuture = input.retrospective_ego_track.checked && Boolean(anchor);
    render();
    if (!loadingFuture) return;
    try {
      const response = await api(`${base}/frames/${anchor.world_frame}/retrospective-ego`);
      if (version !== futureVersion) return;
      if (!matches(response) || !atSameAnchor(anchor, response.anchor) || response.view !== 'retrospective-ego')
        throw new Error('후향 궤적의 봉인 또는 기준 관측이 일치하지 않습니다.');
      future = response.retrospective_ego_track;
    } catch (problem) {
      if (version !== futureVersion) return;
      future = {reason: problem.message};
    } finally {
      if (version === futureVersion) { loadingFuture = false; render(); }
    }
  }

  for (const [id, [label, color, dash, marker, checked]] of Object.entries(layers)) {
    const wrap = document.createElement('div'), heading = document.createElement('label');
    wrap.dataset.planningLayer = id;
    heading.className = 'planning-layer-label';
    const toggle = document.createElement('input');
    toggle.type = 'checkbox';
    toggle.id = `planning-toggle-${id}`;
    toggle.checked = checked;
    toggle.onchange = id === 'retrospective_ego_track' ? loadFuture : render;
    const swatch = document.createElement('span');
    swatch.textContent = (dash.length ? '┄' : '━') + ({square: '■', circle: '●', diamond: '◆'}[marker] ?? '');
    swatch.style.color = color;
    swatch.setAttribute('aria-hidden', 'true');
    heading.append(toggle, swatch, label);
    const state = document.createElement('p');
    state.className = 'planning-layer-state';
    const details = document.createElement('details'), caption = document.createElement('summary');
    caption.textContent = '기록과 출처';
    details.append(caption, document.createElement('div'));
    wrap.append(heading, state, details);
    get('planning-layers').append(wrap);
    input[id] = toggle;
    states[id] = state;
    detailLists[id] = details;
    details.addEventListener('toggle', () => {
      if (details.open && layerRecords[id]) renderSources(id);
    });
  }

  panel.hidden = false;
  return {
    async load() {
      try {
        config = await api(`${base}/planning`);
        if (!matches(config)) { config = null; throw new Error('계획 출처의 봉인이 일치하지 않습니다.'); }
        get('planning-context').textContent = 'TFv6 모델 좌표는 +X 전방, +Y 우측입니다. 각 계획의 입력 관측을 기준으로 표시하며 확인된 World 변환이 없습니다.';
      } catch (problem) { error = problem.message; }
      render();
    },
    clear(frame = null) {
      anticipated = frame;
      current = null;
      clearFuture();
      render();
    },
    show(detail, projection) {
      if (!projection) { error = '이 프레임의 검증된 계획 조회 자료를 열 수 없습니다.'; render(); return; }
      if (!matches(detail) || !atSameAnchor(detail.observation, projection.anchor))
        throw new Error('계획과 원본 관측의 봉인 또는 시각이 일치하지 않습니다.');
      if (config) error = null;
      current = projection;
      render();
    },
  };
}
