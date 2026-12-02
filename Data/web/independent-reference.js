import { presentedVideoFrame } from './research.js';
import { reviewBurden } from './independent-reference-burden.js';

const get = (id) => document.getElementById(id);
const status = (message) => { get('status').textContent = message; };
const player = get('player');
const route = get('route');
const fields = ['start', 'evidence', 'end'];
const time = (us) => (us / 1e6).toFixed(3);
const mark = (row) => row ? time(row.route_time_us) + '초 / Frame ' + row.world_frame : '미지정';
const actions = { observe: '관찰 저장', withdraw: '관찰 철회', complete: '검수 완료', reopen: '검수 다시 열기' };
const cameras = { rgb_1: '전방 좌', rgb_2: '전방 정면', rgb_3: '전방 우', rgb_6: '후방 좌', rgb_5: '후방 정면', rgb_4: '후방 우' };
let attempt, types, version = 0, pending = false, editing = null, marks = {}, retry = null, displayed = null;

const burden = reviewBurden();
let openedUrl = null, buffering = false, internalPause = false, seekOrigin = null, lastSavedObservation = null;

function foregroundReview() {
  return Boolean(attempt?.write_enabled && openedUrl === route.value && !pending && !player.hidden &&
    document.visibilityState === 'visible' && document.hasFocus());
}
function syncBurden() {
  burden.active(foregroundReview() && player.readyState >= 2 && !player.seeking && !buffering);
}
function countInteraction(kind) {
  if (foregroundReview()) burden.record(kind);
}
function pauseForControl() {
  if (player.paused) return;
  internalPause = true;
  player.pause();
}
function seekFromControl(pts, kind) {
  countInteraction(kind);
  const seconds = pts / 1e6;
  if (Math.abs(player.currentTime - seconds) > 0.000001) {
    seekOrigin = 'control';
    player.currentTime = seconds;
    syncBurden();
  }
}

async function request(url, body) {
  const response = await fetch(url, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw Object.assign(new Error(error.error ?? '검수 요청을 처리할 수 없습니다.'), { code: response.status });
  }
  return response.json();
}

async function catalog() {
  try { return await request('/api/independent-reference'); }
  catch (error) {
    if (error.code !== 404) throw error;
    return request('/api/independent-reference-test');
  }
}

function showPosition() {
  const row = presentedVideoFrame(attempt?.media?.frames ?? [], player.currentTime) ?? displayed;
  get('frame-position').textContent = row ? mark(row) + ' · PTS ' + time(row.pts_us) + '초' +
    (row.missing_cameras.length ? ' · 미기록 화면 ' + row.missing_cameras.map((name) => cameras[name]).join(', ') : '') : '';
  return row;
}

function displayMarks() {
  get('marks').textContent = fields.map((field, i) => ['시작 ', '근거 ', '종료 '][i] + mark(marks[field])).join(' · ');
  get('save').disabled = pending || !fields.every((field) => marks[field]);
}

function fill(value, id = null) {
  get('observation').reset();
  editing = id;
  marks = value ? Object.fromEntries(fields.map((field) => [field, value[field]])) : {};
  get('entry-heading').textContent = id ? '관찰 수정' : '관찰 추가';
  if (value) {
    for (const [element, field] of Object.entries({ 'event-type': 'event_type', actor: 'actor', 'actor-id': 'actor_id',
      worth: 'worth_reviewing', official: 'official_failure', note: 'note' })) get(element).value = value[field] ?? '';
    get('deferred').checked = value.deferred;
  }
  displayMarks();
}

function listItem(container, content) {
  const li = document.createElement('li');
  li.textContent = content;
  container.append(li);
  return li;
}

function button(container, label, action) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.disabled = pending;
  button.addEventListener('click', action);
  container.append(button);
}

function renderState() {
  const { state, write_enabled: writable } = attempt;
  const items = Object.entries(state.observations);
  const complete = state.completion;
  get('v1-export').hidden = !state.revision || attempt.v1_export.serializable;
  get('v1-export').textContent = attempt.technical ? '기술 검증 기록은 SIM v1으로 내보내지 않습니다.' :
    '시도 전에 고정된 비교 정책이 없어 현재 독립 관찰 기록은 SIM v1 집계 대상에서 보류됩니다.';
  get('revision').textContent = complete ?
    (complete.result === 'no_observations' ? '검수 완료 · 관찰 사건 없음' : '검수 완료 · 관찰 ' + items.length + '건') + ' · 판본 ' + state.revision :
    '검수 진행 전 또는 진행 중 · 관찰 ' + items.length + '건 · 판본 ' + state.revision;
  get('observations').replaceChildren();
  for (const [id, row] of items) {
    const justSaved = id === lastSavedObservation;
    const li = listItem(get('observations'), (justSaved ? '방금 저장한 관찰 · ' : '') +
      types[row.event_type] + ' · ' + mark(row.start) + ' ~ ' + mark(row.end) + (row.deferred ? ' · 판단 보류' : ''));
    if (justSaved) li.dataset.justSaved = 'true';
    const actor = document.createElement('p');
    const actorDetails = [row.actor, row.actor_id == null ? null : 'ID ' + row.actor_id].filter(Boolean);
    actor.textContent = '관련 Actor · ' + (actorDetails.join(' · ') || '미확인');
    const memo = document.createElement('p');
    memo.textContent = '관찰 근거 메모 · ' + (row.note || '미기록');
    memo.style.whiteSpace = 'pre-wrap';
    li.append(actor, memo);
    button(li, '근거 위치', () => seekFromControl(row.evidence.pts_us, 'seek'));
    if (writable && !complete) {
      button(li, '수정', () => { retry = null; fill(row, id); });
      button(li, '철회', () => {
        burden.active(false);
        const confirmed = window.confirm('이 관찰을 현재 목록에서 철회할까요? 변경 이력은 남습니다.');
        syncBurden();
        if (confirmed) save({ action: 'withdraw', observation_id: id });
      });
    }
  }
  get('history').replaceChildren();
  for (const entry of state.history) {
    const li = listItem(get('history'), '판본 ' + entry.revision + ' · ' + actions[entry.action] + ' · ' +
      new Date(entry.reviewed_at_utc).toLocaleString('ko-KR'));
    const details = document.createElement('details');
    const label = document.createElement('summary');
    label.textContent = '변경 내용';
    const raw = document.createElement('pre');
    raw.textContent = JSON.stringify(entry.changes, null, 2);
    details.append(label, raw);
    li.append(details);
  }
  get('review-burden-note').hidden = !writable;
  get('observation').hidden = !writable || !!complete;
  get('completion').hidden = !writable || !!complete;
  get('reopen').hidden = !writable || !complete;
  get('complete').textContent = items.length ? '검수 완료' : '검수 완료, 관찰 사건 없음';
  get('observation-fields').disabled = pending;
  get('complete').disabled = pending || !get('coverage-confirm').checked;
  get('reopen').disabled = pending;
  displayMarks();
}

async function open() {
  const current = ++version;
  const url = route.value;
  burden.reset();
  retry = null;
  openedUrl = null;
  attempt = null;
  lastSavedObservation = null;
  displayed = null;
  seekOrigin = null;
  buffering = false;
  pauseForControl();
  player.hidden = true;
  player.removeAttribute('src');
  player.load();
  get('frame-picker').hidden = true;
  get('observations').replaceChildren();
  get('history').replaceChildren();
  get('coverage').replaceChildren();
  get('revision').textContent = '';
  get('media-state').textContent = '주행 불러오는 중';
  get('frame-position').textContent = '';
  for (const id of ['observation', 'completion', 'reopen', 'review-burden-note']) get(id).hidden = true;
  const item = await request(url);
  if (current !== version) return;
  openedUrl = url;
  attempt = item;
  get('coverage-confirm').checked = false;
  fill();
  const media = item.media;
  get('media-state').textContent = media ?
    (media.state === 'complete' ? '전체 영상' : '부분 영상 · 목록의 가시 구간만 검수할 수 있습니다.') +
      (media.state === 'preserved_partial' ? ' 원본 촬영 프레임에서 만든 재생본입니다.' : '') :
    '검수 가능한 전체 주행 영상이 없습니다.';
  if (media) {
    for (const span of media.coverage) listItem(get('coverage'), mark(span.start) + ' ~ ' + mark(span.end));
    player.src = media.url;
    player.hidden = false;
    get('frame').replaceChildren(...media.frames.map((row) => new Option(mark(row), String(row.pts_us))));
    get('frame-picker').hidden = false;
  }
  renderState();
  syncBurden();
}

async function refreshObservationRevision(url, current, observationId) {
  const latest = await request(url);
  if (current !== version) return false;
  if (latest.manifest_sha256 !== attempt.manifest_sha256 || latest.media?.sha256 !== attempt.media.sha256 ||
      !latest.write_enabled || latest.state.completion || latest.state.revision <= attempt.state.revision) return false;
  if (observationId && JSON.stringify(latest.state.observations[observationId]) !==
      JSON.stringify(attempt.state.observations[observationId])) return false;
  attempt.state = latest.state;
  lastSavedObservation = null;
  attempt.v1_export = latest.v1_export;
  return true;
}

async function save(operation) {
  if (pending || !attempt?.write_enabled || openedUrl !== route.value) return;
  const url = openedUrl;
  const current = version;
  const input = { ...operation, expected_revision: attempt.state.revision, media_sha256: attempt.media.sha256,
    manifest_sha256: attempt.manifest_sha256 };
  const signature = JSON.stringify({ url, input });
  if (retry?.signature !== signature) {
    const measuredHere = foregroundReview();
    const segment = burden.take();
    const body = { ...input, operation_id: crypto.randomUUID().replaceAll('-', '') };
    if (measuredHere && segment) body.review_burden = segment;
    retry = { signature, body };
  }
  const submission = retry.body;
  let revealSaved = false;
  pending = true;
  status(actions[operation.action] + ' 중…');
  syncBurden();
  route.disabled = true;
  renderState();
  try {
    const result = await request(url, submission);
    if (current !== version) return;
    attempt.state = result.state;
    attempt.v1_export = result.v1_export;
    retry = null;
    if (operation.action === 'observe') {
      const entry = result.state.history.find((row) => row.operation_id === submission.operation_id);
      const saved = entry?.observation_id && result.state.observations[entry.observation_id];
      if (!saved || JSON.stringify(saved) !== JSON.stringify(entry.observation)) {
        lastSavedObservation = null;
        status('저장 요청은 처리됐지만 현재 관찰 목록과 일치하지 않습니다. 작성 중인 입력은 유지했습니다.');
        return;
      }
      lastSavedObservation = entry.observation_id;
      revealSaved = true;
      status('관찰을 저장했습니다. 내 관찰 기록에서 방금 저장한 메모와 Actor를 확인할 수 있습니다.');
    } else {
      status('저장했습니다.');
    }
    fill();
    get('coverage-confirm').checked = false;
  } catch (error) {
    if (current !== version) return;
    if (operation.action === 'observe') {
      const refreshed = error.code === 409 &&
        await refreshObservationRevision(url, current, operation.observation_id).catch(() => false);
      if (current !== version) return;
      const next = error.code !== 409 ? '' : refreshed ? ' 최신 판본을 확인한 뒤 다시 저장하세요.' :
        ' 최신 기록을 새 탭에서 확인하세요.';
      status(error.message + ' 작성 중인 입력은 유지했습니다.' + next);
    } else {
      if (error.code === 409) await open().catch((reload) => status(reload.message));
      status(error.message);
    }
  } finally {
    pending = false;
    route.disabled = false;
    if (attempt) renderState();
    if (revealSaved) get('observations').querySelector('[data-just-saved]')?.scrollIntoView({ block: 'nearest' });
    syncBurden();
  }
}

async function start() {
  try {
    const catalogData = await catalog();
    types = catalogData.types;
    get('event-type').replaceChildren(...Object.entries(types).map(([key, label]) => new Option(label, key)));
    if (catalogData.technical) {
      get('scope').hidden = false;
      get('scope').textContent = '기술 검증용 · 이 기록은 연구자 참조와 분리됩니다.';
    }
    route.replaceChildren(...catalogData.attempts.map(({ route, url }) => new Option('Route ' + route, url)));
    get('login').hidden = true;
    get('workspace').hidden = false;
    if (route.value) await open();
    else status('접수된 검수 주행이 없습니다.');
  } catch (error) {
    if (error.code === 401) get('login').hidden = false;
    else status(error.message);
  }
}

get('login').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    await request('/api/login', { username: get('username').value, password: get('password').value });
    get('password').value = '';
    status('');
    await start();
  } catch (error) { status(error.message); }
});
get('logout').addEventListener('click', async () => {
  try { await request('/api/logout', {}); location.reload(); }
  catch (error) { status(error.message); }
});
route.addEventListener('change', () => { status(''); open().catch((error) => status(error.message)); });
document.addEventListener('visibilitychange', syncBurden);
window.addEventListener('focus', syncBurden);
window.addEventListener('blur', () => burden.active(false));
window.addEventListener('pagehide', () => burden.active(false));
window.addEventListener('pageshow', syncBurden);
player.addEventListener('timeupdate', showPosition);
for (const event of ['loadeddata', 'canplay', 'playing', 'pause']) {
  player.addEventListener(event, () => {
    buffering = false;
    syncBurden();
  });
}
player.addEventListener('waiting', () => {
  buffering = true;
  syncBurden();
});
player.addEventListener('play', () => countInteraction('play'));
player.addEventListener('pause', () => {
  if (!internalPause && !player.ended) countInteraction('pause');
  internalPause = false;
});
player.addEventListener('seeking', () => {
  displayed = null;
  seekOrigin ??= foregroundReview() ? 'native' : 'unmeasured';
  syncBurden();
});
player.addEventListener('seeked', () => {
  if (seekOrigin === 'native') countInteraction('seek');
  seekOrigin = null;
  buffering = player.readyState < 2;
  showPosition();
  syncBurden();
});
get('frame').addEventListener('change', () => {
  pauseForControl();
  seekFromControl(Number(get('frame').value), 'frame_select');
});
if (player.requestVideoFrameCallback) {
  function presented(_, metadata) {
    displayed = presentedVideoFrame(attempt?.media?.frames ?? [], metadata.mediaTime);
    if (displayed) get('frame').value = String(displayed.pts_us);
    showPosition();
    player.requestVideoFrameCallback(presented);
  }
  player.requestVideoFrameCallback(presented);
}
for (const field of fields) get('mark-' + field).addEventListener('click', () => {
  if (player.readyState < 2 || player.seeking) return status('영상의 프레임이 열리면 다시 지정하세요.');
  pauseForControl();
  const row = showPosition();
  if (row) {
    marks[field] = row;
    countInteraction('mark');
  }
  displayMarks();
});
get('clear').addEventListener('click', () => { retry = null; fill(); });
get('observation').addEventListener('submit', (event) => {
  event.preventDefault();
  if (!fields.every((field) => marks[field])) return;
  save({ action: 'observe', observation_id: editing, observation: {
    ...Object.fromEntries(fields.map((field) => [field, {
      pts_us: marks[field].pts_us, world_frame: marks[field].world_frame, observation_id: marks[field].observation_id,
    }])),
    event_type: get('event-type').value, actor: get('actor').value || null, actor_id: get('actor-id').valueAsNumber || null,
    worth_reviewing: get('worth').value, official_failure: get('official').value,
    deferred: get('deferred').checked, note: get('note').value,
  } });
});
const completionHelp = document.createElement('p');
completionHelp.id = 'completion-help';
completionHelp.textContent = '보이는 구간을 모두 확인한 뒤 확인란을 선택하면 완료 버튼이 활성화되며, 저장한 관찰이 0건이면 ‘관찰 사건 없음’으로 기록됩니다.';
get('completion').prepend(completionHelp);
get('coverage-confirm').setAttribute('aria-describedby', completionHelp.id);
get('complete').setAttribute('aria-describedby', completionHelp.id);
get('coverage-confirm').addEventListener('change', () => { get('complete').disabled = pending || !get('coverage-confirm').checked; });
get('complete').addEventListener('click', () => save({ action: 'complete', confirmed_coverage: get('coverage-confirm').checked,
  result: Object.keys(attempt.state.observations).length ? 'with_observations' : 'no_observations' }));
get('reopen').addEventListener('click', () => save({ action: 'reopen' }));
start();
