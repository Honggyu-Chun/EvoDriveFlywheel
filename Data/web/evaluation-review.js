import { presentedVideoFrame } from './research.js';
import { openNativeReview } from './native-evaluation-review.js';
import { openEvaluationOverview } from './evaluation-overview.js';
import { openFailureQueue } from './failure-queue.js';
import { openActualStatistics } from './evaluation-statistics.js';

const get = (id) => document.getElementById(id);
const player = get('player');
const params = new URLSearchParams(location.search);
const scope = ['run', 'attempt', 'sha'].map((key) => params.get(key));
const source = params.get('source');
const native = source === 'native';
const base = scope.every(Boolean) ? `/api/${native ? 'pilot' : 'evaluation'}/${scope.map(encodeURIComponent).join('/')}` : null;
let catalogOffset = 0;
let overview, events = [], videoFrames = [], active = -1, context, selectedFrame;
let frameVersion = 0, eventVersion = 0, pendingPts, clipStop, frameRequest, contested = false, saving = false;
let presentFrames = false;

async function api(path, payload) {
  const response = await fetch(path, payload === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  const error = new Error(data.error ?? `요청 실패 (${response.status})`);
  error.status = response.status;
  throw error;
}

function guard(action, message = 'screen-message') {
  return (...args) => Promise.resolve().then(() => action(...args)).catch((error) => {
    get(message).textContent = error.message;
  });
}

function formatTime(us) {
  return us == null ? '기록 없음' : `${(us / 1e6).toFixed(3)}초`;
}

function button(label, action) {
  const item = document.createElement('button');
  item.type = 'button';
  item.textContent = label;
  item.onclick = guard(action);
  return item;
}

function draw(canvas, series, cursor = null, view = {}) {
  const ctx = canvas.getContext('2d');
  const { width, height } = canvas;
  ctx.clearRect(0, 0, width, height);
  const points = series.flatMap((line) => line.points.filter(Boolean));
  if (!points.length && !view.domain) return;
  const xs = points.map(([x]) => x), ys = points.map(([, y]) => y);
  const [lowX, highX] = view.domain ?? [Math.min(...xs), Math.max(...xs)];
  const lowY = Math.min(...ys), highY = Math.max(...ys);
  const xRange = Math.max(highX - lowX, .1), yRange = Math.max(highY - lowY, .1);
  const left = view.labelY && points.length ? 78 : 14;
  const xAt = (x) => left + (x - lowX) / xRange * (width - left - 14);
  const yAt = (y) => height - 14 - (y - lowY) / yRange * (height - 28);
  if (view.labelY && points.length) {
    ctx.fillStyle = '#253544';
    ctx.font = '13px sans-serif';
    for (const value of new Set([lowY, highY])) ctx.fillText(view.labelY(value), 3, yAt(value) + 4, left - 8);
  }
  for (const line of series) {
    ctx.strokeStyle = ctx.fillStyle = line.color;
    ctx.lineWidth = 2;
    ctx.setLineDash(line.dash ?? []);
    ctx.beginPath();
    let connected = false;
    for (const point of line.points) {
      if (!point) { connected = false; continue; }
      const [x, y] = point;
      if (connected) ctx.lineTo(xAt(x), yAt(y));
      else ctx.moveTo(xAt(x), yAt(y));
      connected = true;
    }
    ctx.stroke();
    for (const [x, y] of line.points.filter(Boolean)) ctx.fillRect(xAt(x) - 2, yAt(y) - 2, 4, 4);
  }
  for (const { x, color, lane } of view.markers ?? []) {
    if (x < lowX || x > highX) continue;
    ctx.fillStyle = color;
    ctx.fillRect(xAt(x) - 2, 2 + lane * 5, 4, 4);
  }
  if (cursor != null && cursor >= lowX && cursor <= highX) {
    ctx.strokeStyle = '#253544';
    ctx.setLineDash([3, 4]);
    ctx.beginPath(); ctx.moveTo(xAt(cursor), 0); ctx.lineTo(xAt(cursor), height); ctx.stroke();
  }
}

function renderPlots() {
  const plan = selectedFrame?.applied_prediction_references[0]?.planning;
  draw(get('ego-plot'), [{color:'#326bd0', points: overview.ego_trajectory.map((row) => row.xy)}]);
  draw(get('plan-plot'), [
    {color:'#bb670d', points: get('show-route').checked ? plan?.route_xy_m ?? [] : []},
    {color:'#793cac', dash:[5,4], points: get('show-waypoints').checked ? plan?.waypoints_xy_m ?? [] : []},
  ]);
  draw(get('control-plot'), [['steer','#326bd0'], ['throttle','#188257'], ['brake','#af283f']].map(([key,color]) => ({
    color, points: overview.applied_control_series.map((r) => r[key] == null ? null : [r.world_frame,r[key]]),
  })), selectedFrame?.observation.world_frame);
}

function updateForm() {
  const choice = get('judgment').value;
  get('candidate-causes').hidden = !['partial_revision', 'add_cause'].includes(choice);
  get('reason-area').hidden = !['partial_revision','missed_event','insufficient_evidence'].includes(choice);
  const needsFrame = !['defer','insufficient_evidence'].includes(choice);
  get('save-review').disabled = saving || contested || !context?.write_enabled || !choice
    || (needsFrame && (!exactEvidence() || selectedFrame?.observation.observation_id == null));
}

function exactEvidence() {
  const evidence = selectedFrame?.evidence_identity;
  return evidence && context?.evidence_world_frames.includes(evidence.world_frame) ? evidence : null;
}

async function loadFrame(worldFrame) {
  if (frameRequest === worldFrame) return;
  const version = ++frameVersion;
  frameRequest = worldFrame;
  selectedFrame = null;
  updateForm();
  get('frame-select').value = String(worldFrame);
  get('frame-state').textContent = `World Frame ${worldFrame} 불러오는 중`;
  try {
    const frame = await api(`${base}/frames/${worldFrame}`);
    if (version !== frameVersion) return;
    if (frame.observation.world_frame !== worldFrame || frame.manifest_sha256 !== scope[2]) throw new Error('프레임 출처가 일치하지 않습니다.');
    selectedFrame = frame;
    const obs = frame.observation;
    get('frame-state').textContent = `World Frame ${worldFrame} · ${formatTime(obs.simulation_time_us)} · ${obs.observation_id ?? '관측 누락'}`;
    const used = frame.applied_prediction_references.map((row) => row.prediction_id).join(', ') || '기록 없음';
    const generated = frame.predictions.map((row) => row.prediction_id).join(', ') || '기록 없음';
    get('prediction-state').textContent = `실제 적용 예측 ${used} / 이 시점에 생성된 예측 ${generated}`;
    const applied = frame.controls.find((row) => row.record_kind === 'applied');
    get('metrics').textContent = applied ? `Steering ${applied.applied.steer ?? '미기록'} · Throttle ${applied.applied.throttle ?? '미기록'} · Brake ${applied.applied.brake ?? '미기록'} · 목표 속도 ${applied.reference?.target_speed_mps ?? '미기록'} m/s · 예측 경과 ${formatTime(applied.prediction_age_us)}` : '이 프레임의 적용 제어 기록이 없습니다.';
    get('frame-source').textContent = JSON.stringify(frame, null, 2);
    renderPlots();
  } catch (error) {
    if (version === frameVersion) { frameRequest = null; throw error; }
  } finally {
    updateForm();
  }
}

async function seekFrame(worldFrame) {
  const destination = videoFrames.find((row) => row.world_frame === worldFrame);
  clipStop = null;
  player.pause();
  if (destination) {
    presentFrames = true;
    const time = destination.pts_us / 1e6;
    if (player.readyState) player.currentTime = time;
    else pendingPts = time;
    get('video-state').textContent = `영상 위치 ${formatTime(destination.pts_us)}`;
  } else get('video-state').textContent = '이 프레임의 영상 매핑이 없습니다. 원본 기록을 표시합니다.';
  await loadFrame(worldFrame);
}

function applyReviewContext(next) {
  context = next;
  contested = false;
  get('review-state').textContent = `${next.review_state === 'UNREVIEWED' ? '미검수' : `검수 기록 ${next.history.length}판`} · ${next.evidence_state === 'insufficient' ? '증거 부족' : next.evidence_state === 'partial' ? '일부 근거 확보' : '근거 확보'}`;
  const original = next.automatic_diagnosis;
  get('diagnosis').textContent = original ? `${original.rule_id} · 규칙 ${original.rule_version} · ${original.automatic_diagnosis.explanation}` : '기록된 자동 진단이 없습니다.';
  const diagnosis = original?.automatic_diagnosis;
  get('diagnostic-candidates').textContent = diagnosis?.candidate_causes.length
    ? `자동 원인 후보 · ${diagnosis.candidate_causes.map((cause) => next.causes[cause] ?? cause).join(', ')}` : '';
  const observed = Object.entries(diagnosis?.observed_metrics ?? {}).map(([label, value]) => `${label} ${value}`).join(' · ');
  get('diagnostic-metrics').textContent = [observed, diagnosis?.contradictory_evidence].filter(Boolean).join(' / ');
  get('event-source').textContent = JSON.stringify({ event: next.event, automatic_diagnosis: original, manifest_sha256: scope[2] }, null, 2);
  get('evidence-frames').replaceChildren(...next.evidence_world_frames.map((frame) => button(`근거 Frame ${frame}`, () => seekFrame(frame))));
  get('judgment').replaceChildren(new Option('판단 선택', ''), ...Object.entries(next.judgments).map(([key,label]) => new Option(label,key)));
  get('cause-list').replaceChildren(...Object.entries(next.causes).map(([key, text]) => {
    const label = document.createElement('label');
    const choice = document.createElement('input');
    choice.type = 'checkbox'; choice.value = key;
    label.append(choice, ` ${text}`);
    return label;
  }));
  get('history').replaceChildren(...next.history.map((item) => {
    const li = document.createElement('li');
    const detail = document.createElement('pre');
    li.append(`${item.review_revision}판 · ${next.judgments[item.judgment]} · ${item.reviewer} · ${item.reviewed_at_utc}`);
    detail.textContent = JSON.stringify(item.changes, null, 2);
    li.append(detail);
    return li;
  }));
  get('review-form').reset();
  updateForm();
}

const reviewPath = () => `${base}/review?event_id=${encodeURIComponent(events[active].event_id)}`;

async function selectEvent(index, seek = true) {
  if (!events[index] || saving) return;
  const version = ++eventVersion;
  active = index;
  context = null;
  if (seek) {
    presentFrames = false;
    player.pause();
    pendingPts = clipStop = null;
    frameVersion++;
    frameRequest = selectedFrame = null;
    get('frame-select').selectedIndex = -1;
    for (const id of ['frame-state','prediction-state','frame-source','metrics']) get(id).textContent = '';
    renderPlots();
  }
  updateForm();
  get('review-message').textContent = '';
  [...get('events').children].forEach((element,i) => element.setAttribute('aria-current', String(i === active)));
  get('previous-event').disabled = active === 0;
  get('next-event').disabled = active === events.length - 1;
  const event = events[index];
  const next = await api(reviewPath());
  if (version !== eventVersion) return;
  get('event-time').textContent = `${event.event_type} · 발생 ${formatTime(event.occurred_simulation_time_us)} · 최초 관측 ${formatTime(event.first_seen_simulation_time_us)}`;
  applyReviewContext(next);
  const occurrence = event.occurred_world_frame;
  get('seek-event').disabled = !overview.timeline.some((row) => row.world_frame === occurrence) || event.occurred_simulation_time_us == null;
  get('play-clip').disabled = !videoFrames.some((row) => next.evidence_world_frames.includes(row.world_frame));
  if (seek && !get('seek-event').disabled) await seekFrame(occurrence);
  else if (seek) get('video-state').textContent = '발생 시각 미기록 · 확인할 근거 프레임을 선택하세요.';
}

async function openCatalog(offset = 0) {
  const page = await api(`/api/evaluation-catalog?source=verification&offset=${offset}`);
  catalogOffset = page.offset;
  get('catalog-items').replaceChildren(...page.attempts.map((attempt) => {
    const label = { cpu_contract_fixture: 'CPU 검증 자료', synthetic_producer_fixture: '합성 검수 자료' }[attempt.source_kind]
      ?? '실제 평가';
    const item = document.createElement('li'), link = document.createElement('a'), url = new URL(attempt.url, location.origin);
    if (url.origin !== location.origin || url.pathname !== '/evaluation-review') throw new Error('평가 링크의 출처가 일치하지 않습니다.');
    link.href = url.href;
    link.textContent = `Route ${attempt.route_id} · ${label}${attempt.execution_state === 'infrastructure_error' ? ' · 인프라 오류' : ''}`;
    item.append(link);
    return item;
  }));
  get('catalog-navigation').hidden = page.total <= page.limit;
  get('catalog-prev').disabled = page.offset === 0;
  get('catalog-next').disabled = page.offset + page.limit >= page.total;
  get('catalog-position').textContent = `${page.offset + 1}–${page.offset + page.attempts.length} / ${page.total}`;
  get('catalog-prev').onclick = guard(() => openCatalog(Math.max(0, catalogOffset - page.limit)));
  get('catalog-next').onclick = guard(() => openCatalog(catalogOffset + page.limit));
  get('login').hidden = true;
  get('verification-catalog').hidden = !page.total;
  get('catalog').hidden = false;
}

async function openWorkspace() {
  if (source != null && !['native', 'synthetic'].includes(source)) throw new Error('알 수 없는 평가 출처입니다.');
  if (!base) {
    if (scope.some(Boolean) || source != null) throw new Error('평가 Run, Attempt, Manifest가 지정된 링크를 열어 주세요.');
    if (params.get('view') === 'statistics') {
      await openActualStatistics(api, get('evaluation-statistics'));
      get('catalog-link').hidden = false;
      get('login').hidden = true;
      get('screen-message').textContent = '';
      return;
    }
    if (params.get('view') === 'failures') {
      await openFailureQueue({api, get, button, guard, formatTime});
      get('catalog-link').hidden = false;
      get('login').hidden = true;
      get('screen-message').textContent = '';
      return;
    }
    await Promise.all([openCatalog(), openEvaluationOverview({api, get, button})]);
    get('screen-message').textContent = '';
    return;
  }
  get('catalog-link').hidden = false;
  const focus = params.has('event') ? await api(`/api/failure-queue/replay?${params}`) : null;
  if (focus && (focus.manifest_sha256 !== scope[2] || focus.event_id !== params.get('event')))
    throw new Error('검수 대기열의 사건 또는 봉인이 일치하지 않습니다.');
  if (native) {
    await openNativeReview({ base, scope, api, get, guard, button, formatTime, draw, focus });
    get('screen-message').textContent = '';
    get('login').hidden = true;
    get('workspace').hidden = false;
    return;
  }
  overview = await api(base);
  get('screen-message').textContent = '';
  get('login').hidden = true;
  get('workspace').hidden = false;
  get('fixture-notice').hidden = overview.source_kind !== 'synthetic_producer_fixture';
  get('run-summary').textContent = `Route ${overview.route_id} · ${overview.model_id ?? '모델 미기록'} · ${overview.evaluation_set_id ?? '평가 세트 미기록'} · 공식 점수 미제공`;
  events = [...new Map(overview.official_events.map((event) => [event.event_id,event])).values()];
  get('events').replaceChildren(...events.map((event,index) => button(`${formatTime(event.occurred_simulation_time_us)} · ${event.event_type}`, () => selectEvent(index))));
  get('frame-select').replaceChildren(...overview.timeline.map((row) => new Option(`Frame ${row.world_frame} · ${formatTime(row.simulation_time_us)}`, row.world_frame)));
  if (overview.media.status === 'AVAILABLE') {
    videoFrames = (await api(overview.media['video_timeline.json'])).frames;
    player.src = overview.media['fixture.mp4'];
    const links = [['영상 원본','fixture.mp4'], ['PTS 매핑','video_timeline.json'], ['자동 진단 원본','automatic_diagnosis.json']];
    get('artifacts').replaceChildren(...links.map(([label,key]) => {
      const item = document.createElement('a'); item.textContent = label; item.href = overview.media[key]; return item;
    }));
  } else get('video-state').textContent = '영상이나 PTS가 제공되지 않았습니다.';
  if (focus) {
    const index = events.findIndex(event => event.event_id === focus.event_id);
    if (index < 0) throw new Error('검수 사건을 찾을 수 없습니다.');
    await selectEvent(index, false);
    if (focus.anchor) {
      if (!overview.timeline.some(row => row.world_frame === focus.anchor.world_frame
          && row.simulation_time_us === focus.anchor.simulation_time_us && row.route_time_us === focus.anchor.route_time_us))
        throw new Error('검수 대기열의 프레임 시각이 일치하지 않습니다.');
      await seekFrame(focus.anchor.world_frame);
    }
  } else if (events.length) await selectEvent(0);
  else get('review-state').textContent = '기록된 이벤트가 없습니다.';
}

get('login').onsubmit = (event) => {
  event.preventDefault();
  return guard(async () => {
    await api('/api/login', {username:get('username').value,password:get('password').value});
    get('password').value = '';
    await openWorkspace();
  })();
};
if (base && !native) {
  get('review-form').onsubmit = guard(async (event) => {
    event.preventDefault();
    if (saving || contested || !context?.write_enabled) return;
    const eventId = context.event.event_id;
    const choice = get('judgment').value;
    const payload = {event_id:eventId, event_revision:context.event.revision, manifest_sha256:scope[2],
      expected_revision:context.history.at(-1)?.review_revision ?? 0, judgment:choice, evidence:exactEvidence(),
      candidate_causes:get('candidate-causes').hidden ? [] : [...get('cause-list').querySelectorAll(':checked')].map((el) => el.value),
      reason:get('reason-area').hidden ? '' : get('reason').value, note:get('note').value};
    saving = true;
    updateForm();
    try {
      const result = await api(`${base}/review`, payload);
      applyReviewContext(await api(reviewPath()));
      get('review-message').textContent = `합성 테스트 검수 ${result.review_revision}판을 저장했습니다.`;
    } catch (error) {
      if (error.status === 409) contested = true;
      throw error;
    } finally {
      saving = false;
      updateForm();
    }
  }, 'review-message');
  get('judgment').onchange = updateForm;
  get('reload-review').onclick = guard(() => selectEvent(active, false));
  get('frame-select').onchange = guard(() => seekFrame(Number(get('frame-select').value)));
  get('previous-event').onclick = guard(() => selectEvent(active - 1));
  get('next-event').onclick = guard(() => selectEvent(active + 1));
  get('seek-event').onclick = guard(() => seekFrame(context.event.occurred_world_frame));
  get('speed').onchange = () => { player.playbackRate = Number(get('speed').value); };
  get('show-route').onchange = renderPlots;
  get('show-waypoints').onchange = renderPlots;
  get('play-clip').onclick = guard(async () => {
    const span = videoFrames.filter((frame) => context.evidence_world_frames.includes(frame.world_frame));
    if (!span.length) return;
    await seekFrame(span[0].world_frame);
    clipStop = videoFrames.find((frame) => frame.pts_us > span.at(-1).pts_us)?.pts_us / 1e6 || player.duration;
    await player.play();
  });
  player.addEventListener('loadedmetadata', () => { if (pendingPts != null) { player.currentTime = pendingPts; pendingPts = null; } });
  player.addEventListener('play', () => { if (context) presentFrames = true; });
  player.addEventListener('seeking', () => { if (context) presentFrames = true; });
  player.addEventListener('error', () => { get('video-state').textContent = '영상 재생 오류. 원본 프레임 기록을 확인하세요.'; });
  if (player.requestVideoFrameCallback) {
    const observe = (_time, metadata) => {
      const shown = presentedVideoFrame(videoFrames, metadata.mediaTime);
      if (shown && presentFrames && !player.seeking) {
        get('video-state').textContent = `표시 PTS ${formatTime(shown.pts_us)} · World Frame ${shown.world_frame}`;
        guard(() => loadFrame(shown.world_frame))();
      }
      if (clipStop != null && player.currentTime >= clipStop) { player.pause(); clipStop = null; }
      player.requestVideoFrameCallback(observe);
    };
    player.requestVideoFrameCallback(observe);
  }
}
openWorkspace().catch((error) => {
  if (error.status === 401) get('login').hidden = false;
  else get('screen-message').textContent = error.message;
});
