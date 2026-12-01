import { t } from './ko.js';

export const judgments = {
  normal: '정상적인 Expert 행동',
  pedestrian_yield: '정상적인 보행자 양보',
  obstacle_avoidance: '정상적인 장애물 회피',
  appropriate_stop: '적절한 감속 및 정차',
  normal_restart: '정상적인 재출발',
  abnormal_expert: '비정상적인 Expert 행동',
  sensor_simulator: '센서 또는 시뮬레이터 이상',
  poor_quality: '학습 데이터 품질 부족',
  defer: '판단 보류',
  other: '기타',
};

function judgmentKeys(findings) {
  if (!findings.length) return Object.keys(judgments);
  const metrics = findings.map((finding) => finding.metric).join(' ');
  const keys = new Set(['normal', 'abnormal_expert', 'poor_quality', 'defer', 'other']);
  if (/deceleration|stopped|headway|ttc|scenario/.test(metrics))
    ['appropriate_stop', 'normal_restart'].forEach((key) => keys.add(key));
  if (/scenario|clearance|deceleration/.test(metrics)) keys.add('pedestrian_yield');
  if (/scenario|clearance|tracking_error/.test(metrics)) keys.add('obstacle_avoidance');
  if (/image|sensor|integrity|training|jerk/.test(metrics)) keys.add('sensor_simulator');
  return Object.keys(judgments).filter((key) => keys.has(key));
}

export function judgmentField({ el, field, select, details }, parent, findings = [], value = {}) {
  const options = [['', '판단을 선택하세요'], ...judgmentKeys(findings).map((key) => [key, judgments[key]])];
  const choice = select(options, value.choice ?? '', '검수 결과');
  const comment = el('textarea');
  comment.maxLength = 1200;
  comment.value = value.comment ?? '';
  comment.setAttribute('aria-label', '추가 설명');
  const extra = details(parent, '추가 설명', '');
  extra.append(comment);
  parent.insertBefore(field('검수 결과', choice), extra);
  choice.addEventListener('change', () => { if (choice.value === 'other') extra.open = true; });
  return {
    choice, comment,
    draft: () => ({ choice: choice.value, comment: comment.value }),
    value: () => {
      if (!choice.value) throw new Error('검수 결과를 선택하세요.');
      if (choice.value === 'other' && !comment.value.trim()) throw new Error('기타를 선택했으면 설명을 입력하세요.');
      return [judgments[choice.value], comment.value.trim()].filter(Boolean).join(' / ');
    },
  };
}

function preceding(rows, time, key) {
  let a = 0, b = rows.length;
  while (a < b) {
    const i = (a + b) >>> 1;
    if (rows[i][key] <= time) a = i + 1;
    else b = i;
  }
  return rows[a - 1] ?? null;
}

export function presentedVideoFrame(rows, seconds) {
  const pts = Math.round(seconds * 1e6);
  const actual = preceding(rows, pts + 1000, 'pts_us');
  return actual && Math.abs(pts - actual.pts_us) <= 1000 ? actual : null;
}

const tracks = [
  ['modified', 'Expert 수정 경로', '#188257', [], 'Expert가 장애물과 상호작용에 대응해 바꾼 목표 경로.'],
  ['actual', '실제 Ego 궤적', '#326bd0', [], '원본에 기록된 차량 이동 위치.'],
  ['original', '공식 원래 경로', '#717982', [5, 5], '경로 파일에 지정된 원래 주행 경로.'],
  ['spatial', 'Spatial Route Label', '#bf6a10', [], '선택한 Scene·View에서 만든 공식 공간 경로 정답.'],
  ['temporal', 'Temporal Waypoint Label', '#793cac', [4, 4], '선택한 Scene·View의 실제 미래 위치에서 생성한 시간별 학습 정답.'],
  ['actors', '주변 Actor', '#92532c', [], '같은 시각의 월드 GT. 주변 물체의 실제 크기와 방향.'],
  ['lanes', '도로·차선', '#a6afbc', [], '기록된 지도 기준의 차선 경계와 중심.'],
];

export function egoBEV([x, y], [egoX, egoY], yawDegrees) {
  const yaw = yawDegrees * Math.PI / 180;
  const dx = x - egoX, dy = y - egoY;
  return [
    -Math.sin(yaw) * dx + Math.cos(yaw) * dy,
    -Math.cos(yaw) * dx - Math.sin(yaw) * dy,
  ];
}

function drawMap(canvas, tick, timeline, frame, map, visible, labels) {
  const ctx = canvas.getContext('2d');
  const { width, height } = canvas;
  ctx.fillStyle = '#f5f7fb';
  ctx.fillRect(0, 0, width, height);
  if (!tick) return;
  const scale = Math.min(width, height) / 65;
  const px = (point) => {
    const [right, back] = egoBEV(point, tick.xy, tick.yaw);
    return [width / 2 + right * scale, height / 2 + back * scale];
  };
  const path = (points, color, dash = [], lineWidth = 2, markers = false) => {
    if (!points?.length) return;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.setLineDash(dash);
    ctx.lineWidth = lineWidth;
    ctx.beginPath();
    points.forEach((point, i) => i ? ctx.lineTo(...px(point)) : ctx.moveTo(...px(point)));
    ctx.stroke();
    ctx.setLineDash([]);
    if (markers) for (const point of points) {
      ctx.beginPath();
      ctx.arc(...px(point), 3.5, 0, Math.PI * 2);
      ctx.fill();
    }
  };
  const box = (x, y, angle, length, widthM, color) => {
    ctx.save();
    ctx.translate(...px([x, y]));
    ctx.rotate((angle - tick.yaw - 90) * Math.PI / 180);
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.strokeRect(-length * scale / 2, -widthM * scale / 2, length * scale, widthM * scale);
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(length * scale / 2 + 5, 0);
    ctx.stroke();
    ctx.restore();
  };
  if (visible.has('lanes')) for (const lane of map?.lanes ?? []) path(lane.points, lane.color || '#a6afbc', [], 1);
  const [original, modified] = timeline.paths[String(frame?.anchor_us)] || [];
  if (visible.has('original')) path(original, '#717982', [5, 5]);
  if (visible.has('modified')) path(modified, '#188257', [], 3);
  if (visible.has('actual')) {
    const segment = timeline.ticks.filter((point) => Math.abs(point.t - tick.t) < 15e6);
    path(segment.filter((point) => point.t <= tick.t).map((point) => point.xy), '#326bd0', [], 3);
  }
  if (labels?.world_transform && labels.scene_id === frame?.scene_id) {
    const { origin, yaw_rad: yaw } = labels.world_transform;
    const world = (points) => points?.map(([x, y]) => [
      origin[0] + x * Math.cos(yaw) - y * Math.sin(yaw), origin[1] + x * Math.sin(yaw) + y * Math.cos(yaw),
    ]);
    if (visible.has('spatial')) path(world(labels.spatial_route), '#bf6a10', [], 2.5);
    if (visible.has('temporal')) path(world(labels.temporal_waypoints), '#793cac', [4, 4], 2.5, true);
  }
  if (visible.has('actors')) for (const [id, , x, y, yaw, length, widthM] of tick.boxes)
    box(x, y, yaw, length, widthM, String(tick.actor) === id ? '#bb452e' : '#92532c');
  box(...tick.xy, tick.yaw, timeline.vehicle.length, timeline.vehicle.width, '#1e3055');
  ctx.fillStyle = '#3c4d62';
  ctx.font = '14px sans-serif';
  ctx.textAlign = 'center';
  ctx.fillText('전방 ↑', width / 2, 22);
  ctx.textAlign = 'left';
  ctx.fillText('← 좌측', 12, height - 12);
  ctx.textAlign = 'right';
  ctx.fillText('우측 →', width - 12, height - 12);
}

function drawSpeeds(canvas, ticks, mark) {
  const ctx = canvas.getContext('2d');
  const { width, height } = canvas;
  const start = Math.max(ticks[0]?.t ?? 0, mark - 5e6), stop = mark + 5e6;
  const segment = ticks.filter((tick) => tick.t >= start && tick.t <= stop);
  const ceiling = Math.max(4, ...segment.map((tick) => Math.max(tick.speed ?? 0, tick.target ?? 0)));
  ctx.fillStyle = '#f5f7fb';
  ctx.fillRect(0, 0, width, height);
  for (const [metric, color] of [['speed', '#326bd0'], ['target', '#188257']]) {
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    let first = true;
    for (const tick of segment) {
      if (tick[metric] == null) { first = true; continue; }
      const x = 12 + ((tick.t - start) / (stop - start)) * (width - 24);
      const y = height - 9 - tick[metric] / ceiling * (height - 18);
      if (first) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
      first = false;
    }
    ctx.stroke();
  }
  const x = 12 + ((mark - start) / (stop - start)) * (width - 24);
  ctx.strokeStyle = '#555d6c';
  ctx.beginPath();
  ctx.moveTo(x, 0);
  ctx.lineTo(x, height);
  ctx.stroke();
}

function findingTitle(finding) {
  if (finding.rule !== 'expert.official') return finding.title;
  return finding.value?.warnings?.min_speed_infractions?.length
    ? '공식 주행 평가 · 저속 경고' : '공식 주행 평가';
}

export async function renderResearch(ctx, signal, reviewMode) {
  const { el, card, field, select, button, details, pill, api, go, target, state, fmt, clock, run, refresh } = ctx;
  if (!state.active) return;
  const collection = state.active;
  const wanted = state.requested ?? {};
  const prefix = `/api/collection/${collection}`;
  const bundle = await api(`${prefix}/review-events`, { signal });
  signal.throwIfAborted();
  const { report } = bundle;
  let { events } = bundle;
  if (wanted.id && !report.scenes.some((row) =>
    row.id === wanted.id && row.anchor_us === wanted.anchor_us && row.view === wanted.view)) {
    target.append(el('p', '요청한 고정 Scene·View가 현재 품질 보고서에 없습니다.', 'error'),
      button('현재 보고서로 열기', () => go(state.page, collection)));
    return;
  }
  const views = [...new Set(report.scenes.map((row) => row.view))];
  const view = views.includes(wanted.view) ? wanted.view : views[0];
  const topline = el('div', '', 'review-topline');
  const progress = el('div', '', 'review-progress');
  topline.append(field('주행', select(state.collections.map((item) => [
    item.collection_id, `${item.spec.town} · ${item.spec.route_id}`,
  ]), collection, '주행 선택', (id) => go(state.page, id))), progress);
  target.append(topline);
  if (!view) {
    target.append(el('p', '이 주행은 기록된 Scene·View가 없습니다.'));
    return;
  }

  const layout = el('div', '', 'review-workspace');
  const viewport = card('카메라 6대', layout);
  const geography = card('도로와 차량', layout, '차량 전방이 위입니다. 화면 왼쪽과 오른쪽은 차량 기준입니다.');
  target.append(layout);
  const player = el('video');
  player.controls = true;
  player.playsInline = true;
  player.preload = 'metadata';
  player.setAttribute('aria-label', '주행 영상');
  player.hidden = true;
  const status = el('p', '영상 상태를 확인하는 중입니다.', 'subtle');
  status.setAttribute('role', 'status');
  const frameStatus = el('p', '', 'observation-status');
  const connection = el('details');
  connection.append(el('summary', 'Scene·View 연결'));
  const provenance = el('pre');
  connection.append(provenance);
  const eventButtons = el('div', '', 'controls');
  const mapCanvas = el('canvas');
  mapCanvas.width = 680;
  mapCanvas.height = 445;
  mapCanvas.setAttribute('role', 'img');
  mapCanvas.setAttribute('aria-label', '도로·경로와 실제 차량 위치');
  const speedCanvas = el('canvas');
  speedCanvas.width = 680;
  speedCanvas.height = 87;
  speedCanvas.setAttribute('role', 'img');
  speedCanvas.setAttribute('aria-label', '전후 5초 실제 속도와 목표 속도');
  const metrics = el('dl', '', 'playback-metrics');
  const layerList = details(geography, '지도에 표시할 요소', '');
  const visible = new Set(['modified', 'actual', 'lanes']);
  const actors = details(geography, '주변 Actor 상세', '현재 20 Hz 기록 시점 기준');
  const actorsBody = el('div');
  actors.append(actorsBody);
  geography.insertBefore(mapCanvas, layerList);
  geography.append(el('p', '파랑 실제 속도 · 초록 목표 속도', 'subtle'), speedCanvas, metrics);
  for (const [key, name, color, , help] of tracks) {
    const control = el('input');
    control.type = 'checkbox';
    control.checked = visible.has(key);
    const caption = el('span', name);
    caption.className = `map-key map-key-${key}`;
    const label = el('label', '', 'map-layer');
    label.title = help;
    label.append(control, caption, el('small', help));
    layerList.append(label);
    control.addEventListener('change', () => {
      if (control.checked) visible.add(key);
      else visible.delete(key);
      paint();
      run(loadLabels);
    });
    if (key === 'modified' || key === 'actual')
      geography.querySelector('h2').after(el('span', name, `map-key map-key-${key} map-default`));
  }

  const listedEvents = () => events.filter((event) => !reviewMode || event.status !== 'PASS');
  const clips = () => listedEvents().filter((event) => event.peak_us != null);
  const runChecks = () => listedEvents().filter((event) => event.peak_us == null);
  let activeEvent = listedEvents().find((event) => event.id === wanted.event)
    ?? (reviewMode ? clips().find((event) => !event.decision && event.status === 'REVIEW')
      ?? clips()[0] ?? runChecks().find((event) => !event.decision) ?? runChecks()[0] : null)
    ?? null;
  let receipt = null, saving = false;
  let manifest, timeline, map, tick, frame, presented, shown, labels;
  let callback, animation, lastBucket, labelsRequest, clip;
  const byId = new Map(report.scenes.map((row) => [row.id, row]));
  const controls = el('div', '', 'controls');
  const loop = el('input');
  loop.type = 'checkbox';
  const near = select([['3', '3초'], ['4', '4초'], ['5', '5초'], ['8', '8초'], ['12', '12초']], '4', '이벤트 앞 재생 범위');
  const far = select([['3', '3초'], ['4', '4초'], ['5', '5초'], ['8', '8초'], ['12', '12초']], '4', '이벤트 뒤 재생 범위');
  const fallback = button('원본 프레임·GT 보기', () => go('frames', collection,
    shown ?? { view, anchor_us: tick?.t ?? activeEvent?.peak_us ?? wanted.anchor_us }));
  const generation = button('영상 준비', async () => {
    generation.disabled = true;
    await checkMedia(true);
  });
  const previous = button('이전 클립', () => switchEvent(-1));
  const next = button('다음 클립', () => switchEvent(1));
  const playClip = button('클립 구간 재생', async () => {
    if (!manifest || activeEvent?.start_us == null) return;
    clip = {
      start: videoTime(activeEvent.start_us - Number(near.value) * 1e6),
      stop: videoTime(activeEvent.end_us + Number(far.value) * 1e6),
    };
    player.loop = false;
    player.currentTime = clip.start;
    await player.play();
  });
  previous.disabled = next.disabled = playClip.disabled = generation.disabled = true;
  eventButtons.append(previous, next, playClip, field('앞', near), field('뒤', far));
  controls.append(
    field('화면 유형', select(views.map((kind) => [kind, t(kind)]), view, '화면 유형',
      (kind) => go(state.page, collection, { view: kind, event: activeEvent?.id, anchor_us: tick?.t ?? wanted.anchor_us }))),
    field('배속', select([['0.5', '0.5배'], ['1', '1배'], ['2', '2배']], '1', '재생 배속', (rate) => { player.playbackRate = Number(rate); })),
    field('반복', loop), generation, fallback,
  );
  viewport.append(controls, status, player, frameStatus, eventButtons, connection);
  loop.onchange = () => { player.loop = loop.checked && !clip; };
  function videoTime(us) {
    return Math.max(0, Math.min((manifest.duration_us - 1) / 1e6, (us - manifest.origin_us) / 1e6));
  }
  function stopClip() { clip = null; player.loop = loop.checked; }
  function selectEvent(event) {
    if (saving) return;
    receipt = null;
    activeEvent = event;
    stopClip();
    player.pause();
    if (event.peak_us != null && manifest) player.currentTime = videoTime(event.peak_us);
    renderEvent();
  }
  function switchEvent(offset) {
    const list = clips();
    const index = list.indexOf(activeEvent);
    const choice = list[index + offset] ?? (index < 0 ? list[0] : null);
    if (choice) selectEvent(choice);
  }

  function paint() {
    if (!timeline || !manifest || signal.aborted) return;
    const us = Math.round(player.currentTime * 1e6);
    const abs = manifest.origin_us + us;
    frame = presented ?? preceding(manifest.frames, us, 'pts_us');
    tick = preceding(timeline.ticks, abs, 't');
    if (tick && abs - tick.t >= 50_000) tick = null;
    const fresh = frame && us >= frame.pts_us - 1000 && us < frame.pts_us + manifest.observation_us;
    shown = fresh && presented && !player.seeking && player.paused ? byId.get(frame.scene_id) ?? null : null;
    frameStatus.textContent = player.seeking ? '영상 탐색 중입니다.' : fresh
      ? `RGB ${clock(frame.anchor_us)} · 차량 ${tick ? clock(tick.t) : '기록 없음'} · ${frame.scene_id ? t(view) : '품질 보고서에 연결된 Scene 없음'}`
      : '이 시각에 동기화된 새 RGB 관측이 없습니다.';
    player.classList.toggle('observation-gap', !fresh);
    if (connection.open) provenance.textContent = JSON.stringify({
      collection, view, scene_id: fresh ? frame.scene_id : null,
      anchor_us: fresh ? frame.anchor_us : null, telemetry_us: tick?.t ?? null,
      origin_us: manifest.origin_us, source_hash: report.source_hash, quality_hash: bundle.quality_hash,
    }, null, 2);
    drawMap(mapCanvas, tick, timeline, fresh ? frame : null, map, visible, labels);
    drawSpeeds(speedCanvas, timeline.ticks, abs);
    if (tick) {
      metrics.replaceChildren();
      for (const [name, value, unit] of [
        ['실제 속도', tick.speed, 'm/s'], ['목표 속도', tick.target, 'm/s'],
        ['Throttle', tick.throttle, ''], ['Brake', typeof tick.brake === 'boolean' ? (tick.brake ? '작동' : '해제') : tick.brake, ''],
        ['진행방향 가속도', tick.accel, 'm/s²'], ['가속도 변화율', tick.jerk, 'm/s³'],
        ['선행차 차간 시간', tick.headway, 's'], ['선행차 TTC', tick.ttc, 's'], ['경로 오차', tick.route_error, 'm'],
        ['관련 Actor', tick.actor == null ? null : String(tick.actor), ''],
      ]) {
        const text = value == null ? '기록 없음' : typeof value === 'number' ? fmt(value) : value;
        metrics.append(el('div'));
        metrics.lastElementChild.append(el('dt', name), el('dd', `${text} ${unit}`.trim()));
      }
      if (actors.open) actorsBody.textContent = tick.boxes.map(([id, label]) => `#${id} (${label})`).join(', ') || '주변 기록 없음';
    } else metrics.replaceChildren();
    if (clip && player.currentTime >= clip.stop) {
      if (loop.checked) player.currentTime = clip.start;
      else { player.pause(); stopClip(); }
    }
  }
  connection.ontoggle = paint;
  const syncFrame = (_at, data) => {
    presented = presentedVideoFrame(manifest.frames, data.mediaTime);
    paint();
    if (player.paused) run(loadLabels);
    callback = player.requestVideoFrameCallback(syncFrame);
  };
  const raf = () => {
    if (signal.aborted) return;
    const bucket = Math.floor(player.currentTime * 20);
    if (!player.paused && lastBucket !== bucket) {
      lastBucket = bucket;
      paint();
    }
    animation = requestAnimationFrame(raf);
  };
  async function loadLabels() {
    if (!shown || (!visible.has('spatial') && !visible.has('temporal'))) return;
    const captured = shown;
    if (labels?.scene_id === captured.id) return paint();
    labelsRequest?.abort();
    labelsRequest = new AbortController();
    const response = await api(`/api/scene/${collection}/${captured.anchor_us}/${view}`, {
      signal: AbortSignal.any([signal, labelsRequest.signal]),
    });
    if (shown?.id === captured.id && response.scene_id === captured.id && response.view === view &&
      response.quality_hash === bundle.quality_hash) { labels = response; paint(); }
  }
  for (const event of ['play', 'pause', 'timeupdate', 'loadeddata', 'seeking', 'seeked']) player.addEventListener(event, () => {
    paint();
    if (event === 'seeking') presented = null;
    if (!player.requestVideoFrameCallback && ['loadeddata', 'seeked'].includes(event))
      presented = preceding(manifest.frames, Math.round(player.currentTime * 1e6), 'pts_us');
    if (event === 'pause' || event === 'seeked') run(loadLabels);
  });
  signal.addEventListener('abort', () => {
    if (callback != null) player.cancelVideoFrameCallback(callback);
    if (animation != null) cancelAnimationFrame(animation);
    player.pause();
    player.removeAttribute('src');
    player.load();
  }, { once: true });
  player.addEventListener('error', () => {
    if (!signal.aborted) status.textContent = '브라우저에서 영상을 열지 못했습니다. 원본 프레임을 확인하세요.';
  });

  const queue = card(reviewMode ? '검토할 클립' : '주행 클립', target);
  queue.classList.add('timed-review');
  const runQueue = card(reviewMode ? '주행 전체 검수' : '주행 전체 평가', target,
    '발생 시각이 없는 평가를 표시합니다. 이 주행 한 번 전체에 적용됩니다.');
  runQueue.classList.add('whole-run-review');
  const findingsHost = card('', target);
  const eventList = el('div', '', 'event-list');
  const runList = el('div', '', 'event-list');
  queue.append(eventList);
  runQueue.append(runList);
  target.insertBefore(queue, layout);
  target.insertBefore(runQueue, layout);

  const actionHost = el('section', '', 'clip-action');
  viewport.append(actionHost);

  function renderProgress() {
    progress.replaceChildren();
    const title = queue.querySelector('h2');
    if (!reviewMode) {
      progress.append(el('span', `자동 검사 기록 · ${t(report.episode_status)}`, 'subtle'));
      return;
    }

    const needsReview = events.filter((event) => event.status === 'REVIEW' && event.scene_ids.length);
    const approved = needsReview.filter((event) => event.decision?.verdict === 'approve').length;
    const declined = needsReview.filter((event) => event.decision?.verdict === 'reject').length;
    const done = approved + declined;
    const total = needsReview.length;
    const timed = needsReview.filter((event) => event.peak_us != null);
    const untimed = needsReview.filter((event) => event.peak_us == null);
    const finishedClips = timed.filter((event) => event.decision).length;
    const finishedRuns = untimed.filter((event) => event.decision).length;
    const blocked = ['FAIL', 'NOT TESTED'].includes(report.episode_status);
    const label = blocked ? '자동 검사에서 차단된 주행'
      : !total ? '연구자 검수 항목 없음'
      : done === total ? `연구자 검수 완료 · ${done}/${total}`
      : `연구자 검수 중 · ${done}/${total}`;
    const tone = blocked ? report.episode_status.toLowerCase().split(' ')[0]
      : done === total ? 'pass' : 'review';
    title.textContent = timed.length && finishedClips === timed.length && !blocked ? '클립 검수 결과' : '검토할 클립';
    const counts = el('div', '', 'review-progress-line');
    counts.setAttribute('role', 'status');
    counts.append(el('span', label, `pill ${tone}`));
    if (timed.length) counts.append(el('span', `클립 ${finishedClips}/${timed.length}`, 'subtle'));
    if (untimed.length) counts.append(el('span', `주행 전체 ${finishedRuns}/${untimed.length}`, 'subtle'));
    progress.append(counts);
    if (blocked) return;

    const prepared = [...byId.values()].filter((row) => row.eligible).length;
    const dataset = el('div', '', 'review-progress-line');
    dataset.setAttribute('role', 'status');
    const status = el('span', `데이터셋 포함 준비 완료 ${prepared}개`, 'subtle');
    dataset.append(status);
    progress.append(dataset);
    if (done !== total) return;

    run(async () => {
      let plan;
      try {
        plan = await api(`${prefix}/review-scope/preview`, {
          signal, body: { action: 'prepare', kind: 'episode', revision: bundle.revision, quality_hash: bundle.quality_hash },
        });
      } catch (error) {
        if (signal.aborted || !dataset.isConnected) return;
        dataset.append(button('데이터셋 관리에서 확인', () => go('versions', collection), 'link'));
        return;
      }
      if (signal.aborted || !dataset.isConnected) return;
      status.textContent = `데이터셋 포함 가능 ${plan.count}개 · 포함 준비 완료 ${prepared}개`;
      if (plan.count)
        dataset.append(button('데이터셋 관리', () => go('versions', collection), 'link'));
    });
  }
  function renderEvent() {
    const wholeRun = activeEvent != null && activeEvent.peak_us == null;
    if (wholeRun) runQueue.append(findingsHost, actionHost);
    else {
      target.append(findingsHost);
      viewport.append(actionHost);
    }
    findingsHost.replaceChildren(el('h2', wholeRun ? '선택한 주행 전체 근거' : '선택한 클립 근거'));
    const playable = clips();
    const index = playable.indexOf(activeEvent);
    previous.disabled = index <= 0;
    next.disabled = index >= playable.length - 1;
    playClip.disabled = !manifest || activeEvent?.start_us == null;
    for (const list of [eventList, runList]) {
      list.querySelectorAll('button').forEach((item) => item.setAttribute('aria-pressed', String(item.dataset.event === activeEvent?.id)));
    }
    if (!activeEvent) {
      findingsHost.append(el('p', '이벤트를 선택하면 영상 위치와 확인할 근거를 보여줍니다.', 'subtle'));
    } else {
      findingsHost.append(el('p', activeEvent.peak_us == null
        ? '발생 시각이 기록되지 않아 영상 위치는 그대로 유지됩니다.'
        : `문제 시점 ${clock(activeEvent.peak_us)} · 구간 ${clock(activeEvent.start_us)}–${clock(activeEvent.end_us)}`));
      for (const item of activeEvent.findings) {
        const block = el('article', '', 'finding');
        block.append(el('span', `자동 검사 기록 · ${t(item.status)}`, 'subtle'),
          el('strong', findingTitle(item)), el('p', item.instruction));
        for (const warning of item.value?.warnings?.min_speed_infractions ?? []) {
          const relativeSpeed = /Average speed is ([0-9.]+)%/.exec(warning);
          if (relativeSpeed) block.append(el('p', `평균 속도가 주변 교통의 ${relativeSpeed[1]}%였습니다.`));
        }
        const display = (value) => value == null ? '기록 없음'
          : typeof value === 'number' ? fmt(value, 3) : typeof value === 'object' ? '상세 근거 참조' : t(value);
        block.append(el('p', `측정값 ${display(item.value)} · 임계값 ${display(item.threshold)} · Actor ${item.actors.join(', ') || '기록 없음'}`, 'subtle'));
        if (item.reason) block.append(el('p', item.reason, 'subtle'));
        const proof = details(block, '측정 근거 상세', '');
        proof.append(el('pre', JSON.stringify({ measured: item.value, threshold: item.threshold, evidence: item.evidence }, null, 2)));
        findingsHost.append(block);
      }
    }
    renderActions(wholeRun);
  }
  function renderEventList() {
    function fill(list, items) {
      list.replaceChildren();
      for (const item of items) {
        const heading = [...new Set(item.findings.map(findingTitle))].join(' · ');
        const time = item.peak_us == null ? '' : `${clock(item.peak_us)} · `;
        const label = item.decision?.verdict === 'approve' ? '승인'
          : item.decision?.verdict === 'reject' ? '거절'
          : item.status === 'PASS' ? '참고' : t(item.status);
        const node = button(`${time}${heading} · ${label}`, () => selectEvent(item));
        node.dataset.event = item.id;
        list.append(node);
      }
    }
    const timed = clips(), untimed = runChecks();
    fill(eventList, timed);
    fill(runList, untimed);
    runQueue.hidden = !untimed.length;
    if (!timed.length) eventList.append(el('p', '시각이 기록된 검수 클립이 없습니다.', 'subtle'));
  }
  renderEventList();

  function renderActions(wholeRun) {
    const subject = wholeRun ? '주행 전체' : '클립';
    actionHost.replaceChildren(el('h2', reviewMode ? `${subject} 판정` : `${subject} 검수`));
    if (!reviewMode) {
      actionHost.append(button('검수 센터에서 열기', () =>
        go('review', collection, { view, event: activeEvent?.id, anchor_us: tick?.t })));
      return;
    }
    if (!activeEvent || activeEvent.status === 'PASS' || !activeEvent.scene_ids.length) {
      actionHost.append(el('p', '검토할 클립을 선택하세요. 자동 통과한 화면은 데이터셋 관리에서 확인할 수 있습니다.', 'subtle'));
      return;
    }
    const sceneIds = new Set(activeEvent.scene_ids);
    const canApprove = activeEvent.status === 'REVIEW' && ['PASS', 'REVIEW'].includes(report.episode_status)
      && report.scenes.some((row) => sceneIds.has(row.id) && !row.structural_exclusion && ['PASS', 'REVIEW'].includes(row.status));
    const previous = activeEvent.decision;
    let verdict = previous?.verdict ?? null;
    const controls = el('div', '', 'controls clip-verdicts');
    const reasons = el('div');
    const feedback = el('p', '', 'review-feedback');
    feedback.setAttribute('role', 'status');
    feedback.hidden = true;
    feedback.tabIndex = -1;
    const show = (message, tone = '') => {
      feedback.textContent = message;
      feedback.dataset.tone = tone;
      feedback.hidden = false;
    };
    if (activeEvent.peak_us == null) {
      actionHost.append(el('p', '판정은 이 근거가 연결된 주행 전체에 적용됩니다.', 'subtle'));
    }
    actionHost.append(el('p', `연결된 화면 ${sceneIds.size}개. 승인한 화면은 품질 조건을 충족하면 데이터셋 후보가 됩니다. 거절한 화면은 제외됩니다.`, 'subtle'));
    if (!canApprove) actionHost.append(el('p', '필수 품질 조건을 충족하지 않아 승인할 수 없습니다.', 'error'));
    const approve = button('승인', () => choose('approve'));
    const reject = button('거절', () => choose('reject'));
    approve.disabled = !canApprove;
    controls.append(approve, reject);
    actionHost.append(controls, reasons);
    let choice, comment;
    const save = button('사유 저장', async () => {
      if (saving || !verdict || !choice?.value) return;
      if (choice.value === 'other' && !comment.value.trim()) {
        show('기타를 선택했으면 구체적인 설명을 입력하세요.', 'error');
        comment.focus();
        return;
      }
      saving = true;
      save.disabled = true;
      approve.disabled = reject.disabled = true;
      show('판정을 저장하는 중입니다.');
      let saved;
      try {
        saved = await api(`${prefix}/review-scope/commit`, {
          signal,
          body: { revision: bundle.revision, quality_hash: bundle.quality_hash, event: activeEvent.id,
            action: `clip_${verdict}`, judgment: choice.value, comment: comment.value },
        });
      } catch (error) {
        if (signal.aborted) return;
        saving = false;
        save.disabled = false;
        approve.disabled = !canApprove;
        reject.disabled = false;
        show(`저장하지 못했습니다. ${error.message}`, 'error');
        return;
      }
      receipt = `${subject} ${saved.verdict === 'approve' ? '승인' : '거절'} 저장 완료 · 검수 기록 #${saved.revision}`;
      show(receipt, 'success');
      try {
        const [current] = await Promise.all([api(`${prefix}/review-events`, { signal }), refresh(signal)]);
        if (signal.aborted) return;
        if (current.quality_hash !== bundle.quality_hash) throw new Error();
        bundle.revision = current.revision;
        current.report.scenes.forEach((row) => byId.set(row.id, row));
        events = current.events;
        activeEvent = events.find((event) => event.id === activeEvent?.id) ?? null;
        saving = false;
        renderEventList();
        renderEvent();
        renderProgress();
        const confirmation = actionHost.querySelector('.review-feedback');
        confirmation?.focus({ preventScroll: true });
        confirmation?.scrollIntoView({ block: 'nearest' });
      } catch (error) {
        if (!signal.aborted) show(`${receipt}. 최신 목록은 새로고침으로 확인하세요.`, 'success');
      }
    }, 'primary');
    save.disabled = true;
    const actions = el('div', '', 'controls');
    const remaining = (wholeRun ? runChecks() : clips()).filter((item) => item.id !== activeEvent.id && !item.decision);
    const nextItem = remaining.find((item) => item.status === 'REVIEW') ?? remaining[0];
    actions.append(save);
    if (nextItem) actions.append(button(wholeRun ? '다음 주행 전체 항목' : '다음 미검수 클립', () => selectEvent(nextItem)));
    actionHost.append(actions, feedback);
    function choose(value, initial = false) {
      if (saving || (value === 'approve' && !canApprove)) return;
      verdict = value;
      approve.setAttribute('aria-pressed', String(value === 'approve'));
      reject.setAttribute('aria-pressed', String(value === 'reject'));
      reasons.replaceChildren();
      const positive = ['normal', 'pedestrian_yield', 'obstacle_avoidance', 'appropriate_stop', 'normal_restart', 'other'];
      const negative = ['abnormal_expert', 'sensor_simulator', 'poor_quality', 'other'];
      const relevant = judgmentKeys(activeEvent.findings);
      const keys = (value === 'approve' ? positive : negative)
        .filter((key) => value === 'reject' || relevant.includes(key) || key === previous?.judgment);
      choice = select([['', '사유를 선택하세요'], ...keys.map((key) => [key, judgments[key]])],
        initial ? previous?.judgment : '', '판정 사유');
      comment = el('textarea');
      comment.setAttribute('aria-label', '기타 사유');
      comment.maxLength = 1200;
      const extra = field('기타 사유', comment);
      extra.hidden = choice.value !== 'other';
      reasons.append(field('판정 사유', choice), extra);
      choice.addEventListener('change', () => {
        extra.hidden = choice.value !== 'other';
        save.disabled = !choice.value;
      });
      save.disabled = !choice.value;
      if (!initial) choice.focus();
    }
    if (verdict) choose(verdict, true);
    if (receipt) show(receipt, 'success');
    else if (previous) show(`저장된 판정 · ${previous.verdict === 'approve' ? '승인' : '거절'} · ${judgments[previous.judgment]}`, 'success');
  }
  renderEvent();
  renderProgress();

  async function checkMedia(generate = false) {
    const url = `${prefix}/media/${view}/${bundle.quality_hash}`;
    const response = await api(url, { body: generate ? {} : undefined, signal });
    signal.throwIfAborted();
    if (response.status === 'GENERATING') {
      status.textContent = 'CPU에서 영상을 준비하는 중입니다. 원본 프레임은 바로 확인할 수 있습니다.';
      setTimeout(() => { if (!signal.aborted) run(() => checkMedia()); }, 1300);
      return;
    }
    if (response.status !== 'READY') {
      generation.disabled = false;
      status.textContent = response.error ?? '준비된 영상이 없습니다. 영상을 생성하거나 원본 프레임을 여세요.';
      return;
    }
    const verified = response.manifest;
    if (verified.view !== view || verified.collection !== collection ||
        verified.source_hash !== report.source_hash || verified.quality_hash !== bundle.quality_hash)
      throw new Error('영상과 품질 보고서 연결이 바뀌었습니다.');
    timeline = await api(`${url}/timeline.json`, { signal });
    signal.throwIfAborted();
    manifest = verified;
    player.hidden = false;
    generation.hidden = true;
    status.textContent = `4 Hz 원본 관측 ${manifest.frames.length}개 · 차량·Actor 상태 20 Hz`;
    player.addEventListener('loadedmetadata', () => {
      const start = activeEvent?.peak_us ?? wanted.anchor_us;
      if (start != null) player.currentTime = videoTime(start);
    }, { once: true });
    player.src = `${url}/mosaic.mp4`;
    if (player.requestVideoFrameCallback) callback = player.requestVideoFrameCallback(syncFrame);
    animation = requestAnimationFrame(raf);
    playClip.disabled = activeEvent?.start_us == null;
  }
  run(() => api(`${prefix}/map`, { signal }).then((data) => { map = data; paint(); }));
  await checkMedia();
}
