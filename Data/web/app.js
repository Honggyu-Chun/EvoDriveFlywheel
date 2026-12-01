import { t, names, guides, measurements, motionMetrics, actionErrors, labels } from './ko.js';
import { judgmentField, renderResearch } from './research.js';

const state = {
  page: 'overview',
  revision: 0,
  collections: [],
  active: null,
  requested: null,
  purpose: null,
  screen: null,
  reviewDrafts: new Map(),
};
const target = document.querySelector('#content');
const login = document.querySelector('#login');
const int = new Intl.NumberFormat('ko-KR');
const cams = [
  ['pcam_l0', '좌전방'],
  ['pcam_f0', '정면'],
  ['pcam_r0', '우전방'],
  ['pcam_l1', '좌후방'],
  ['pcam_b0', '후면'],
  ['pcam_r1', '우후방'],
];
const modalities = [
  ['camera', '원본 색상 영상'],
  ['camera_depth', '깊이 영상'],
  ['camera_semantic', '의미 분할'],
  ['camera_instance', '객체별 분할'],
];
const colors = ['#087766', '#1c68be', '#a5529d', '#d38933', '#647586'];
const clock = (us) => `${(us / 1e6).toFixed(2)}초`;
const fmt = (n, decimals = 2) =>
  Number.isFinite(n) ? n.toLocaleString('ko-KR', { maximumFractionDigits: decimals }) : '—';
const values = (data) =>
  Array.isArray(data) ? (data.length ? data : ['Unknown']) : [data ?? 'Unknown'];

function el(tag, text = '', cls = '') {
  const node = document.createElement(tag);
  if (text !== '') node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function card(title, parent = target, help = '') {
  const node = el('section', '', 'card');
  if (title) node.append(el('h2', title));
  if (help) node.append(el('p', help, 'subtle'));
  parent.append(node);
  return node;
}
function run(action) {
  return Promise.resolve()
    .then(action)
    .catch((error) => {
      if (error.name !== 'AbortError') notice(error.message, true);
    });
}
function button(text, action, cls = '') {
  const node = el('button', text, cls);
  node.type = 'button';
  node.onclick = () => run(action);
  return node;
}
function select(options, current, label, change) {
  const node = el('select');
  node.setAttribute('aria-label', label);
  options.forEach(([key, text]) => {
    const opt = el('option', text);
    opt.value = key;
    node.append(opt);
  });
  if (current !== undefined) node.value = current;
  if (change) node.onchange = () => run(() => change(node.value));
  return node;
}
function field(label, node) {
  const wrap = el('label', '', 'field');
  wrap.append(el('span', label), node);
  return wrap;
}
function input(label, value = '', type = 'text') {
  const box = el('input');
  box.type = type;
  box.value = value;
  box.setAttribute('aria-label', label);
  return box;
}
function notice(message, error = false) {
  const banner = document.querySelector('#status');
  banner.textContent = message;
  banner.className = error ? 'error' : '';
  banner.hidden = !message;
}
async function api(path, { body, signal, raw = false } = {}) {
  const response = await fetch(path, {
    signal,
    method: body === undefined ? 'GET' : 'POST',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const json = await response.json().catch(() => ({}));
    if (response.status === 401 && path != '/api/login') showLogin();
    const translated = actionErrors.find(([pattern]) => pattern.test(json.error ?? ''));
    throw new Error(
      translated?.[1] ??
        (/[가-힣]/.test(json.error ?? '')
          ? json.error
          : response.status === 404
            ? '기록에서 요청한 항목을 찾을 수 없습니다.'
            : `요청을 처리하지 못했습니다. 오류 코드 ${response.status}`),
    );
  }
  return raw ? response : response.json();
}
function pill(status) {
  return el('span', t(status), `pill ${String(status).toLowerCase().split(' ')[0]}`);
}
function table(parent, heads, rows, compact = false) {
  const wrap = el('div', '', compact ? 'panel-scroll' : 'scroll');
  const node = el('table');
  const tr = node.createTHead().insertRow();
  if (compact) tr.classList.add('table-head');
  heads.forEach((head) => {
    const cell = el('th', head);
    cell.scope = 'col';
    tr.append(cell);
  });
  const tbody = node.createTBody();
  rows.forEach((row) => {
    const line = tbody.insertRow();
    row.forEach((value) => {
      const cell = line.insertCell();
      cell.append(value instanceof Node ? value : String(value ?? '—'));
    });
  });
  if (!rows.length) {
    const cell = tbody.insertRow().insertCell();
    cell.colSpan = heads.length;
    cell.textContent = '조건에 맞는 기록이 없습니다.';
  }
  wrap.append(node);
  parent.append(wrap);
  return node;
}
function kv(parent, rows) {
  const list = el('dl', '', 'kv');
  rows.forEach(([key, value]) => {
    if (value != null) list.append(el('dt', key), el('dd', String(value)));
  });
  parent.append(list);
}
function details(parent, title, paragraph) {
  const box = el('details');
  box.append(el('summary', title));
  if (paragraph) box.append(el('p', paragraph, 'subtle'));
  parent.append(box);
  return box;
}
function firstScene(report) {
  return report.scenes.find((row) => row.status === 'PASS') ?? report.scenes[0];
}
function routeName(spec) {
  return `${t(spec.route_path.split('/').at(-2))} · ${spec.town}`;
}
function collectionPicker(parent, id, change) {
  parent.append(
    field(
      '주행 기록',
      select(
        state.collections.map((col) => [
          col.collection_id,
          `${routeName(col.spec)} · ${col.spec.route_id} · 시드 ${col.spec.traffic_manager_seed}`,
        ]),
        id,
        '주행 기록',
        change,
      ),
    ),
  );
}
async function refresh(signal) {
  const data = await api('/api/collections', { signal });
  state.collections = data.collections;
  state.revision = data.revision;
  state.purpose = data.purpose;
  document.querySelector('#evaluation-link').hidden = !data.evaluation_catalog;
  if (!state.active || !state.collections.some((item) => item.collection_id === state.active))
    state.active = data.collections[0]?.collection_id;
  const badge = document.querySelector('#revision');
  badge.textContent = `${t(data.purpose)} · 검수 기록 ${int.format(data.revision)}`;
  badge.hidden = false;
}
function go(page, collection = state.active, requested = null) {
  state.screen?.abort();
  const screen = new AbortController();
  state.screen = screen;
  state.page = page;
  state.active = collection;
  state.requested = requested;
  for (const item of document.querySelectorAll('nav button')) {
    if (item.dataset.page === page) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
  }
  document.querySelector('#page-title').textContent = names[page];
  target.replaceChildren();
  target.hidden = false;
  const help = el('div', '', 'page-guide');
  help.append(el('strong', guides[page][0]));
  details(help, '이 화면 사용법', guides[page][1]);
  target.append(help);
  return renderers[page](screen.signal);
}
function sceneLink(row, collection, label = '장면 보기') {
  return button(label, () => go('scenes', collection, row), 'link');
}
function countBy(rows, pick) {
  const found = new Map();
  rows.forEach((row) =>
    new Set(values(pick(row))).forEach((key) => {
      if (!found.has(key)) found.set(key, []);
      found.get(key).push(row);
    }),
  );
  return [...found].sort((a, b) => b[1].length - a[1].length || t(a[0]).localeCompare(t(b[0]), 'ko'));
}
function collectionTable(parent, cols) {
  table(
    parent,
    ['시나리오 / 지도', '경로 · 시드', '자동 품질', '촬영 시점', '승인 후보', '연구 승인', ''],
    cols.map((col) => [
      button(routeName(col.spec), () => go('review', col.collection_id), 'link'),
      `${col.spec.route_id} · ${col.spec.traffic_manager_seed}`,
      pill(col.episode_status),
      int.format(col.anchors),
      int.format(col.candidates ?? 0),
      int.format(col.eligible),
      button('재생', () => go('scenes', col.collection_id)),
    ]),
    true,
  );
}
function overview() {
  const path = card('대시보드에서 하는 일');
  const steps = el('div', '', 'workflow');
  for (const [title, page, copy] of [
    ['클립 검수', 'review', '검토할 영상을 보고 승인 또는 거절과 사유를 저장합니다.'],
    ['데이터셋 발행', 'versions', '포함할 화면을 준비하고 학습·검증 역할을 정해 버전을 확정합니다.'],
    ['학습 실행', null, '발행된 버전과 해시를 지정해 학습 서버에서 별도로 시작합니다.'],
  ]) {
    const step = el('section');
    step.append(page ? button(title, () => go(page), 'link') : el('strong', title), el('p', copy));
    steps.append(step);
  }
  path.append(steps, el('p', '검수나 발행만으로는 학습이 시작되지 않습니다.', 'subtle'));
  const links = el('div', '', 'controls');
  links.append(
    button('주행 탐색 · 영상과 지도', () => go('scenes')),
    button('데이터 분포 · 통계', () => go('distribution')),
    button('개발자 정보 · 검사 근거와 이력', () => go('developer')),
  );
  path.append(links);
  const cols = state.collections;
  const sum = (key) => cols.reduce((n, row) => n + (row[key] ?? 0), 0);
  const metrics = el('div', '', 'metrics');
  target.append(metrics);
  for (const [name, value, hint] of [
    ['등록 주행', sum('episode_count') || cols.length, '공식 경로 실행 건수'],
    ['고유 촬영 시점', sum('anchors'), '카메라가 저장된 순간'],
    [
      '전체 화면',
      sum('views') || cols.reduce((n, c) => n + Object.values(c.counts).reduce((a, b) => a + b, 0), 0),
      '같은 시점의 두 카메라 유형 포함',
    ],
    ['정답 생성 성공', sum('valid_labels'), '실제 TFv6 입력과 정답 검사'],
    ['승인 후보', sum('candidates'), '주행·화면 필수 검사 충족'],
    ['데이터셋 포함 준비 완료', sum('eligible'), '데이터셋 관리에서 포함 후보로 확정한 화면'],
  ]) {
    const panel = card('', metrics);
    panel.classList.add('metric');
    panel.append(el('span', name), el('strong', int.format(value)), el('small', hint));
  }
  const grid = el('div', '', 'cols');
  target.append(grid);
  const status = card('주행 품질', grid, '상태를 누르면 해당 주행 목록을 엽니다.');
  table(
    status,
    ['자동 판정', '주행 수'],
    ['PASS', 'REVIEW', 'FAIL', 'NOT TESTED'].map((key) => [
      button(t(key), () => go('collections', state.active, { status: key }), 'link'),
      cols.filter((col) => col.episode_status === key).length,
    ]),
  );
  const next = card('검수 시작', grid, '검토가 필요한 주행의 근거를 보고 장면을 열어 판단합니다.');
  const queue = cols.filter((c) => c.episode_status !== 'PASS');
  kv(next, [
    ['검토·실패·증거 부족', `${queue.length}건`],
    ['원본 크기', `${fmt(sum('source_bytes') / 1e9)} GB`],
    [
      '공식 시뮬레이션 시간',
      `${fmt(
        cols.reduce(
          (n, c) =>
            n +
            (c.episode_checks.find((r) => r.rule_id === 'expert.official')?.observed
              .simulation_seconds ?? 0),
          0,
        ),
        1,
      )}초`,
    ],
  ]);
  if (queue.length)
    next.append(button('첫 검토 주행 열기', () => go('review', queue[0].collection_id), 'primary'));
  collectionTable(card('등록된 주행'), cols);
}
function collections() {
  const panel = card('주행 검색', target, '지도, 공식 시나리오, 경로 ID 또는 시드로 찾을 수 있습니다.');
  const controls = el('div', '', 'controls');
  panel.append(controls);
  const query = input('주행 검색', '', 'search');
  query.placeholder = '예: Town12 또는 보행자';
  const status = select(
    [['', '모든 자동 판정'], ...['PASS', 'REVIEW', 'FAIL', 'NOT TESTED'].map((key) => [key, t(key)])],
    state.requested?.status ?? '',
    '자동 판정',
    draw,
  );
  controls.append(query, status);
  const tableHost = el('div');
  panel.append(tableHost);
  function draw() {
    tableHost.replaceChildren();
    collectionTable(
      tableHost,
      state.collections.filter(
        (col) =>
          (!status.value || col.episode_status === status.value) &&
          `${routeName(col.spec)} ${col.spec.route_path} ${col.spec.route_id} ${col.spec.traffic_manager_seed}`
            .toLowerCase()
            .includes(query.value.toLowerCase()),
      ),
    );
  }
  query.oninput = draw;
  draw();
}
function chart(parent, series, axes, equal = true, markers = []) {
  const lines = series.filter((line) => line.points?.length);
  if (!lines.length) {
    parent.append(el('p', '이 조건에서 기록된 좌표가 없습니다.', 'loading'));
    return;
  }
  const node = el('canvas');
  node.width = 780;
  node.height = 285;
  node.setAttribute('role', 'img');
  node.setAttribute('aria-label', axes.join(' / '));
  parent.append(node);
  const ctx = node.getContext('2d');
  ctx.fillStyle = '#f8fafb';
  ctx.fillRect(0, 0, 780, 285);
  let xmin = Infinity,
    xmax = -Infinity,
    ymin = Infinity,
    ymax = -Infinity;
  for (const line of [...lines, { points: markers.map((p) => p.point) }])
    for (const [x, y] of line.points) {
      xmin = Math.min(xmin, x);
      xmax = Math.max(xmax, x);
      ymin = Math.min(ymin, y);
      ymax = Math.max(ymax, y);
    }
  if (xmax - xmin < 2) {
    xmin -= 1;
    xmax += 1;
  }
  if (ymax - ymin < 2) {
    ymin -= 1;
    ymax += 1;
  }
  const sx = equal ? Math.min(688 / (xmax - xmin), 207 / (ymax - ymin)) : 688 / (xmax - xmin),
    sy = equal ? sx : 207 / (ymax - ymin);
  const ox = 46 + (688 - (xmax - xmin) * sx) / 2,
    oy = 237 - (207 - (ymax - ymin) * sy) / 2;
  const X = (x) => ox + (x - xmin) * sx,
    Y = (y) => oy - (y - ymin) * sy;
  ctx.font = '11px "Noto Sans CJK KR",sans-serif';
  ctx.fillStyle = '#455865';
  ctx.strokeStyle = '#cbd8df';
  ctx.beginPath();
  ctx.moveTo(42, 242);
  ctx.lineTo(751, 242);
  ctx.moveTo(42, 242);
  ctx.lineTo(42, 19);
  ctx.stroke();
  for (let i = 0; i < 5; i++) {
    const x = xmin + ((xmax - xmin) * i) / 4,
      y = ymin + ((ymax - ymin) * i) / 4;
    ctx.fillText(fmt(x, 1), X(x) - 9, 258);
    ctx.fillText(fmt(y, 1), 4, Y(y) + 3);
  }
  ctx.fillText(axes[0], 635, 275);
  ctx.fillText(axes[1], 47, 16);
  lines.forEach((line, i) => {
    ctx.strokeStyle = line.color ?? colors[i % colors.length];
    ctx.lineWidth = line.width ?? 2;
    ctx.beginPath();
    line.points.forEach(([x, y], j) => (j ? ctx.lineTo(X(x), Y(y)) : ctx.moveTo(X(x), Y(y))));
    ctx.stroke();
  });
  markers.forEach(({ point, color }) => {
    ctx.fillStyle = color ?? '#a23e50';
    ctx.beginPath();
    ctx.arc(X(point[0]), Y(point[1]), 4, 0, Math.PI * 2);
    ctx.fill();
  });
  const names = [...new Set(lines.filter((x) => x.name).map((x) => x.name))];
  if (names.length) {
    const legend = el('div', '', 'legend');
    names.forEach((name, i) => legend.append(el('span', name, `trace-${i}`)));
    parent.append(legend);
  }
}
async function updateReview(bundle, body) {
  await api(`/api/collection/${bundle.report.collection_id}/review`, {
    body: { revision: bundle.revision, quality_hash: bundle.quality_hash, ...body },
  });
  notice('검수 결과를 저장했습니다.');
  await refresh();
}
function warningText(value) {
  const raw = String(value ?? '');
  const speed = raw.match(/Average speed is ([\d.]+)%/);
  if (speed) return `주변 교통의 평균 속도에 대한 상대 속도 ${speed[1]}%`;
  if (labels[raw]) return t(raw);
  if (/Future two-second window/i.test(raw)) return '미래 2초 정답 구간이 기록 종료 시각을 넘습니다.';
  if (/official loader or sensor contract/i.test(raw))
    return '공식 모델 입력 또는 센서 정합 조건을 충족하지 못했습니다.';
  if (/calibrated camera pose mismatch/i.test(raw)) return '이 영상의 카메라 자세가 보정값과 다릅니다.';
  if (/not aligned with simulator frame/i.test(raw))
    return '기록된 센서 프레임과 시뮬레이터 프레임이 다릅니다.';
  if (/No exact available anchor/i.test(raw))
    return '선택한 카메라 유형에는 같은 시각의 영상이 없습니다.';
  if (/Unexpected shape or dtype/i.test(raw)) return '영상의 해상도 또는 데이터 형식이 규격과 다릅니다.';
  return /[가-힣]/.test(raw) ? raw : '';
}
function episodeEvidence(parent, report, rule) {
  const elRule = el('div', '', 'rule');
  parent.append(elRule);
  const header = el('div', '', 'close-row');
  header.append(el('h3', t(rule.rule_id, '자동 검사')), pill(rule.status));
  elRule.append(header);
  const actual = rule.observed;
  if (rule.rule_id === 'expert.official' && actual && typeof actual === 'object') {
    kv(elRule, [
      ['공식 결과', t(actual.official_status)],
      ['완주율', `${fmt(actual.scores?.score_route)}%`],
      ['주행 점수', fmt(actual.scores?.score_composed)],
      ['시뮬레이션 시간', `${fmt(actual.simulation_seconds)}초`],
    ]);
    const topics = {
      min_speed_infractions: '낮은 상대 속도',
      collisions_vehicle: '차량 충돌',
      collisions_layout: '시설물 충돌',
      collisions_pedestrian: '보행자 충돌',
      red_light: '적색 신호 위반',
      stop_infraction: '정지 표지 위반',
      vehicle_blocked: '차량 진행 불가',
      route_timeout: '경로 시간 초과',
      route_dev: '경로 이탈',
    };
    Object.entries({ ...actual.warnings, ...actual.hard_failures }).forEach(([key, items]) => {
      if (!items.length) return;
      const list = el('ul');
      items.forEach((item) =>
        list.append(
          el('li', warningText(item) || '공식 주행 로그에서 발생 세부 내용을 확인할 수 있습니다.'),
        ),
      );
      elRule.append(el('strong', topics[key] ?? '공식 위반 기록'), list);
    });
  } else if (rule.rule_id === 'scenario.observed') {
    kv(elRule, [
      [
        '설정한 상황',
        values(actual?.configured_scenarios ?? actual?.configured)
          .map((x) => t(x))
          .join(' · '),
      ],
      ['실제 관측 증거', actual?.events?.length ? `${actual.events.length}건` : '관측 없음'],
    ]);
    const events = (actual?.events ?? []).filter((e) => Number.isFinite(e.time_us));
    if (events.length)
      table(
        elRule,
        ['시각', '단계', '관련 객체', ''],
        events.map((e) => [
          clock(e.time_us),
          t(e.state ?? e.name),
          e.actor_ids?.join(', '),
          sceneLink({ anchor_us: e.time_us }, report.collection_id, '이 시각으로'),
        ]),
        true,
      );
  } else if (rule.rule_id === 'integrity.normal' && actual && typeof actual === 'object') {
    kv(elRule, [
      ['디코딩한 영상', fmt(actual.decoded_images, 0)],
      ['검사한 객체 정답', fmt(actual.checked_boxes, 0)],
      ['지도에 연결된 신호 차선', fmt(actual.traffic_light_lanes_matched, 0)],
      ['객체 분할 대조', fmt(actual.instance_actor_comparisons, 0)],
    ]);
  }
  const findings = actual?.intervals ?? [];
  if (findings.length)
    table(
      elRule,
      ['측정 항목', '시각', '관측값', '검토 기준', '관련 객체', ''],
      findings.map((w) => {
        const [name, unit] = motionMetrics[w.metric] ?? ['주행 이상', ''];
        return [
          name,
          clock(w.time_us),
          `${fmt(w.value)} ${unit}`,
          `${fmt(w.threshold)} ${unit}`,
          w.actor_id,
          sceneLink({ anchor_us: w.time_us }, report.collection_id, '영상 확인'),
        ];
      }),
      true,
    );
  if (rule.rule_id === 'expert.motion') {
    const peaks = details(
      elRule,
      '원시 측정값의 최솟값과 최댓값',
      '0.05초 속도 미분과 CARLA가 기록한 가속도를 대조합니다. 이 값은 연구용 검토 기준과 별도로 표시합니다.',
    );
    table(
      peaks,
      ['측정 항목', '시각', '원시값', '당시 제동', ''],
      Object.entries(actual.raw_extrema ?? {}).map(([key, item]) => [
        key.includes('jerk') ? '가속도 변화율' : '종방향 가속도',
        clock(item.time_us),
        `${fmt(item.value)} ${key.includes('jerk') ? 'm/s³' : 'm/s²'}`,
        item.brake == null ? '기록 없음' : item.brake ? '제동' : '제동 없음',
        sceneLink({ anchor_us: item.time_us }, report.collection_id, '영상 확인'),
      ]),
      true,
    );
  }
  const reason = warningText(rule.reason ?? actual?.reason ?? actual);
  if (reason) elRule.append(el('p', reason, 'subtle'));
  if (rule.evidence) kv(elRule, [['근거 위치', rule.evidence]]);
}
async function developer(signal) {
  if (!state.active) return;
  const bundle = await api(`/api/collection/${state.active}`, { signal });
  signal.throwIfAborted();
  const { report, audit } = bundle;
  const board = card('검수할 주행', target);
  collectionPicker(board, report.collection_id, (id) => go('developer', id));
  const grid = el('div', '', 'cols');
  target.append(grid);
  board.append(button('수집 목록', () => go('collections', report.collection_id)),
    button('검수 센터', () => go('review', report.collection_id)));
  const findings = card('자동 검사와 근거', grid, '영상으로 이동해 실제 장면과 판정 근거를 대조하세요.');
  report.episode_checks.forEach((rule) => episodeEvidence(findings, report, rule));
  const side = el('div');
  grid.append(side);
  const editor = card(
    '연구자 판단',
    side,
    '주행 단위 승인은 필수 조건이 충족된 화면을 연구용으로 선택할 수 있게 합니다.',
  );
  editor.append(pill(report.episode_status));
  const reason = judgmentField(researchContext, editor);
  const actions = el('div', '', 'controls');
  editor.append(actions);
  actions.append(button('승인 검토', () => go('review', report.collection_id), 'primary'));
  for (const [title, action, cls] of [
    ['주행 전체 제외', 'exclude', 'danger'],
    ['주행 판단 해제', 'clear', ''],
  ]) {
    actions.append(button(title, async () => {
      await updateReview(bundle, {
        kind: 'episode', target: report.episode_id, action, reason: reason.value(),
      });
      if (!signal.aborted) await go('developer', report.collection_id);
    }, cls));
  }
  actions.append(button('장면 재생', () => go('scenes', report.collection_id, firstScene(report))));
  actions.append(
    button('자동 재검사', async () => {
      await api(`/api/collection/${report.collection_id}/validate`, { body: {} });
      notice('자동 검사 중입니다.');
      const poll = async () => {
        if (signal.aborted) return;
        const result = await api(`/api/collection/${report.collection_id}/validate`, { signal });
        if (result.status === 'RUNNING') setTimeout(() => run(poll), 1200);
        else {
          notice(
            result.status === 'FINISHED' ? '자동 검사를 마쳤습니다.' : '자동 검사를 마치지 못했습니다.',
            result.status !== 'FINISHED',
          );
          await refresh(signal);
          await go('developer', report.collection_id);
        }
      };
      await poll();
    }),
  );
  const trail = card('검수 이력', side, '복원은 이전 판단을 새 기록으로 다시 적용합니다.');
  const auditTarget = (row) => {
    const scene = report.scenes.find((item) => item.id === row.target);
    if (scene) return `${t(row.kind)} · ${clock(scene.anchor_us)} · ${t(scene.view)}`;
    if (row.kind === 'anchor') return `${t(row.kind)} · ${clock(Number(row.target))}`;
    if (row.kind === 'interval')
      return `${t(row.kind)} · ${row.target
        .split('-')
        .map((time) => clock(Number(time)))
        .join(' ~ ')}`;
    return t(row.kind);
  };
  table(
    trail,
    ['기록', '작업', '적용 범위', '사유', '검수자', ''],
    audit.map((row) => [
      row.revision,
      t(row.action),
      auditTarget(row),
      row.reason,
      row.reviewer,
      row.kind === 'event' ? '' : button(
        '복원',
        async () => {
          await api(`/api/collection/${report.collection_id}/restore`, {
            body: {
              revision: bundle.revision,
              quality_hash: bundle.quality_hash,
              audit_revision: row.revision,
            },
          });
          await refresh();
          await go('developer', report.collection_id);
          notice('선택한 판단을 복원했습니다.');
        },
        'link',
      ),
    ]),
    true,
  );
}
function nearest(rows, timestamp) {
  if (!rows.length) return null;
  return rows.reduce(
    (best, row) =>
      Math.abs(row.anchor_us - timestamp) < Math.abs(best.anchor_us - timestamp) ? row : best,
    rows[0],
  );
}
function identityFor(bundle, row) {
  return Object.freeze({
    collection_id: bundle.report.collection_id,
    episode_id: bundle.report.episode_id,
    log: row.log,
    anchor_us: row.anchor_us,
    view: row.view,
    scene_id: row.id,
  });
}
function identityMatches(actual, expected) {
  return Object.keys(expected).every((key) => actual[key] === expected[key]);
}
async function frameFigure(path, title, identity, signal) {
  const figure = el('figure');
  const resp = await api(path, { signal, raw: true });
  if (resp.headers.get('X-Evo-Scene-ID') !== identity.scene_id)
    throw new Error('서버에서 다른 장면의 영상을 반환했습니다.');
  const blob = await resp.blob();
  signal.throwIfAborted();
  const image = el('img');
  image.alt = title;
  const uri = URL.createObjectURL(blob);
  image.src = uri;
  try {
    await image.decode();
    signal.throwIfAborted();
  } finally {
    URL.revokeObjectURL(uri);
  }
  figure.append(image, el('figcaption', title));
  return figure;
}
function sceneFacts(parent, row, data) {
  const headline = el('div', '', 'close-row');
  headline.append(el('h3', '같은 시점의 관측 및 정답'), pill(row.status));
  parent.append(headline);
  const p = row.taxonomy.physical ?? {};
  kv(parent, [
    ['실제 속도', `${fmt(p.speed_mps)} m/s`],
    [
      '전문가 목표 속도',
      data.desired_speed_mps == null ? '기록 없음' : `${fmt(data.desired_speed_mps)} m/s`,
    ],
    ['제동 명령', data.brake == null ? '기록 없음' : data.brake ? '제동' : '제동 없음'],
    ['횡방향 행동', t(row.reviewed_tags?.lateral || row.taxonomy.surrounding?.lateral)],
    ['종방향 행동', t(row.taxonomy.surrounding?.longitudinal)],
  ]);
}
function sceneChecks(host, row) {
  const cells = row.checks.map((rule) => {
    const messages = Array.isArray(rule.observed)
      ? rule.observed
          .map((item) =>
            typeof item === 'string'
              ? warningText(item)
              : t(item.code ?? motionMetrics[item.metric]?.[0], '관측 확인 필요'),
          )
          .filter(Boolean)
      : [];
    const summary =
      warningText(rule.reason) ||
      messages.join(' · ') ||
      (rule.status === 'PASS' ? '해당 조건을 충족했습니다.' : '상세 기록을 확인하세요.');
    const evidence = el('div');
    evidence.append(el('p', summary));
    if (rule.status !== 'PASS' && (rule.reason || rule.observed)) {
      details(evidence, '검사 원본 기록').append(
        el(
          'pre',
          JSON.stringify({ observed: rule.observed, reason: rule.reason }, null, 2),
          'id-caption mono',
        ),
      );
    }
    return [t(rule.rule_id), pill(rule.status), evidence];
  });
  table(host, ['검사 항목', '판정', '판정 근거'], cells);
}
async function frames(signal) {
  const request = state.requested;
  if (!state.active) return;
  const bundle = await api(`/api/collection/${state.active}`, { signal });
  signal.throwIfAborted();
  const { report } = bundle;
  const all = report.scenes;
  const bar = card('원본 프레임 선택');
  bar.append(button('영상 검수로 돌아가기', () => go('review', report.collection_id, current ?? request)));
  collectionPicker(bar, report.collection_id, (id) => go('frames', id));
  if (!all.length) {
    bar.append(el('p', '표시할 촬영 시점이 없습니다.', 'subtle'));
    return;
  }
  if (
    request?.id &&
    !all.some(
      (row) => row.id === request.id && row.anchor_us === request.anchor_us && row.view === request.view,
    )
  ) {
    bar.append(
      el(
        'p',
        '요청한 장면이 현재 품질 보고서에 없습니다. 주행 목록이나 발행 기록에서 다른 장면을 선택하세요.',
        'loading',
      ),
    );
    return;
  }
  const available = [...new Set(all.map((row) => row.view))];
  let cameraView = available.includes(request?.view) ? request.view : available[0];
  let sourceRows = [];
  let current = null;
  let frameAbort = null;
  let timer = null;
  let playing = false;
  let shown = null;
  let sequence = 0;
  const controls = el('div', '', 'controls');
  bar.append(controls);
  const view = select(
    available.map((key) => [key, t(key)]),
    cameraView,
    '카메라 유형',
    (value) => {
      playing = false;
      cameraView = value;
      rebuild(current?.anchor_us);
      return paint();
    },
  );
  const anchor = select([], undefined, '촬영 시점', (index) => seek(sourceRows[Number(index)]));
  const speed = select(
    [
      ['0.5', '0.5배'],
      ['1', '1배'],
      ['2', '2배'],
    ],
    '1',
    '재생 배속',
  );
  const mode = select(modalities, 'camera', '영상 유형', () => paint());
  const prev = button('이전', () => move(-1));
  const next = button('다음', () => move(1));
  const replay = button(
    '재생',
    () => {
      playing = !playing;
      replay.textContent = playing ? '일시 정지' : '재생';
      if (playing) {
        if (current === sourceRows.at(-1)) {
          current = sourceRows[0];
          return paint();
        }
        return paint();
      }
      clearTimeout(timer);
      toggleEditing();
    },
    'primary',
  );
  controls.append(view, prev, replay, next, anchor, speed, mode);
  const slider = input('촬영 시점 범위', '0', 'range');
  slider.min = '0';
  slider.step = '1';
  bar.append(slider);
  const timing = el('p', '', 'status-detail num');
  bar.append(timing);
  const grid = el('div', '', 'scene-grid');
  target.append(grid);
  const picture = card('주변 카메라 6대', grid, '각 사진의 촬영 시각과 화면 유형은 위 선택과 같습니다.');
  const gallery = el('div', '', 'gallery');
  picture.append(gallery);
  const imageLabels = details(picture, '공식 모델 입력 및 영상 정답');
  const labelHost = el('div', '', 'label-grid');
  imageLabels.append(labelHost);
  const right = el('div');
  grid.append(right);
  const motion = card(
    '차량 움직임과 전문가 경로',
    right,
    '같은 차량 기준의 전방·우측 좌표에 실제 궤적과 정답을 겹쳐 표시합니다.',
  );
  const facts = el('div');
  motion.append(facts);
  const paths = el('div');
  motion.append(paths);
  const objects = details(motion, '객체 위치와 신호등 정답');
  const gtHost = el('div');
  objects.append(gtHost);
  const bottom = el('div', '', 'cols');
  target.append(bottom);
  const timeline = card(
    '주행 타임라인',
    bottom,
    '이벤트나 품질 경고를 눌러 가장 가까운 촬영 시점으로 이동합니다.',
  );
  const eventRows = [
    ...report.episode_checks.flatMap((rule) => rule.observed?.events ?? rule.observed?.intervals ?? []),
    ...(report.behavior_events ?? []).map((event) => ({ ...event, time_us: event.start_us })),
  ]
    .filter((e) => Number.isFinite(e.time_us))
    .sort((a, b) => a.time_us - b.time_us);
  table(
    timeline,
    ['시각', '기록', '관련 객체'],
    eventRows.map((e) => [
      button(clock(e.time_us), () => seek(nearest(sourceRows, e.time_us)), 'link'),
      e.metric ? (motionMetrics[e.metric]?.[0] ?? '주행 이상') : t(e.state ?? e.label),
      e.actor_ids?.join(', ') ?? e.actor_id,
    ]),
    true,
  );
  const editor = card(
    '현재 화면 검수',
    right,
    '영상과 정답이 준비되고 재생이 멈췄을 때 검수할 수 있습니다.',
  );
  const editHost = el('div');
  editor.append(editHost);
  const checks = card('자동 검사와 분류', bottom);
  const checksHost = el('div');
  checks.append(checksHost);
  signal.addEventListener(
    'abort',
    () => {
      clearTimeout(timer);
      frameAbort?.abort();
    },
    { once: true },
  );
  slider.oninput = () => run(() => seek(sourceRows[Number(slider.value)]));
  imageLabels.ontoggle = () => {
    if (imageLabels.open && shown)
      run(() => loadLabels(shown.identity, shown.path, shown.signal, shown.labels));
  };
  function rebuild(timestamp) {
    sourceRows = all.filter((row) => row.view === cameraView).sort((a, b) => a.anchor_us - b.anchor_us);
    anchor.replaceChildren(
      ...sourceRows.map((row, i) => {
        const option = el('option', `${clock(row.anchor_us)} · ${t(row.status)}`);
        option.value = String(i);
        return option;
      }),
    );
    slider.max = String(sourceRows.length - 1);
    current =
      timestamp == null
        ? (sourceRows.find((row) => row.status === 'PASS') ?? sourceRows[0])
        : nearest(sourceRows, timestamp);
  }
  function toggleEditing() {
    const form = editHost.querySelector('fieldset');
    if (form) form.disabled = playing || !shown || shown.identity.scene_id !== current?.id;
    replay.textContent = playing ? '일시 정지' : '재생';
  }
  function seek(row) {
    if (!row) return;
    playing = false;
    current = row;
    return paint();
  }
  function move(amount) {
    const i = sourceRows.indexOf(current) + amount;
    return seek(sourceRows[Math.max(0, Math.min(i, sourceRows.length - 1))]);
  }
  async function loadLabels(identity, path, frameSignal, enabled) {
    labelHost.replaceChildren();
    if (!enabled) {
      labelHost.append(el('p', '이 시점에는 공식 모델 정답이 없습니다.', 'subtle'));
      return;
    }
    const jobs = [
      ['stitch', '모델 입력용 연결 영상'],
      ['semantic', '의미 분할 정답'],
      ['depth', '깊이 정답'],
      ['bev', '위에서 본 정답'],
    ];
    const labels = await Promise.allSettled(
      jobs.map(([kind, title]) => frameFigure(`${path}/labels/${kind}`, title, identity, frameSignal)),
    );
    if (!frameSignal.aborted)
      labelHost.replaceChildren(
        ...labels.map((result, i) =>
          result.status === 'fulfilled'
            ? result.value
            : el('p', `${jobs[i][1]}을 불러오지 못했습니다.`, 'subtle'),
        ),
      );
  }
  function schedule(ticket, row) {
    if (!playing || ticket !== sequence || signal.aborted) return;
    const following = sourceRows[sourceRows.indexOf(row) + 1];
    if (!following) {
      playing = false;
      toggleEditing();
      return;
    }
    timer = setTimeout(
      () => {
        if (!playing || ticket !== sequence) return;
        current = following;
        run(paint);
      },
      Math.max(45, (following.anchor_us - row.anchor_us) / 1000 / Number(speed.value)),
    );
  }
  async function paint() {
    if (!current || signal.aborted) return;
    clearTimeout(timer);
    frameAbort?.abort();
    frameAbort = new AbortController();
    const frameSignal = frameAbort.signal;
    const ticket = ++sequence,
      row = current,
      identity = identityFor(bundle, row);
    const path = `/api/scene/${identity.collection_id}/${identity.anchor_us}/${identity.view}`;
    const index = sourceRows.indexOf(row);
    shown = null;
    anchor.value = String(index);
    slider.value = String(index);
    prev.disabled = index === 0;
    next.disabled = index === sourceRows.length - 1;
    timing.textContent = `${clock(row.anchor_us)} · ${t(row.view)} · ${int.format(index + 1)} / ${int.format(sourceRows.length)} · ${t(row.status)}`;
    gallery.replaceChildren(el('p', '현재 장면의 카메라를 불러오는 중입니다.', 'loading'));
    facts.replaceChildren();
    paths.replaceChildren(el('p', '현재 시점의 차량 위치와 정답을 불러오는 중입니다.', 'loading'));
    gtHost.replaceChildren();
    labelHost.replaceChildren();
    checksHost.replaceChildren();
    editHost.replaceChildren(el('p', '장면 일치를 확인하는 중입니다.', 'loading'));
    editor.dataset.sceneId = '';
    toggleEditing();
    try {
      const [data, photos] = await Promise.all([
        api(path, { signal: frameSignal }),
        Promise.allSettled(
          cams.map(([camera, title]) =>
            frameFigure(`${path}/image/${mode.value}/${camera}`, title, identity, frameSignal),
          ),
        ),
      ]);
      if (ticket !== sequence || frameSignal.aborted || signal.aborted) return;
      if (!identityMatches(data, identity) || data.quality_hash !== bundle.quality_hash) {
        playing = false;
        toggleEditing();
        throw new Error(
          '화면을 여는 동안 품질 판정 또는 장면 식별자가 바뀌었습니다. 주행을 다시 선택해 주세요.',
        );
      }
      const imagesOK = photos.every((result) => result.status === 'fulfilled');
      gallery.replaceChildren(
        ...photos.map((result, i) =>
          result.status === 'fulfilled'
            ? result.value
            : el('p', `${cams[i][1]} 기록을 열 수 없습니다.`, 'loading'),
        ),
      );
      gallery.dataset.sceneId = identity.scene_id;
      facts.replaceChildren();
      sceneFacts(facts, row, data);
      facts.dataset.sceneId = identity.scene_id;
      paths.replaceChildren();
      const clip = (points) => points?.filter(([x, y]) => x >= -8 && x <= 45 && Math.abs(y) <= 21);
      const boxes = data.native.object_boxes.filter((box) => clip(box.corners_ego_xy_m).length === 4);
      chart(
        paths,
        [
          {
            name: '실제 미래 주행',
            points: data.ego_future ?? row.taxonomy.future?.trajectory_forward_right_m,
          },
          { name: '공간 경로 정답', points: data.spatial_route },
          { name: '시간별 위치 정답', points: data.temporal_waypoints },
          { name: '공식 원래 경로', points: clip(data.expert_original), color: '#d38933' },
          { name: '전문가 수정 경로', points: clip(data.expert_modified), color: '#647586' },
          ...boxes.map((box) => ({
            name: '객체 정답',
            color: '#8c9faa',
            width: 1,
            points: [...box.corners_ego_xy_m, box.corners_ego_xy_m[0]],
          })),
        ],
        ['전방 거리 (m)', '우측 거리 (m)'],
        true,
        (clip(data.navigation) ?? []).map((point) => ({ point })),
      );
      table(
        gtHost,
        ['객체 번호', '종류'],
        data.native.object_boxes.map((box) => [box.track, t(box.class)]),
        true,
      );
      if (data.native.traffic_lights.length)
        table(
          gtHost,
          ['차선 번호', '신호'],
          data.native.traffic_lights.map((light) => [light.lane, t(light.status)]),
          true,
        );
      checksHost.replaceChildren();
      sceneChecks(checksHost, row);
      shown = { identity, path, signal: frameSignal, labels: data.labels_available };
      editor.dataset.sceneId = imagesOK ? identity.scene_id : '';
      editHost.replaceChildren();
      if (imagesOK)
        sceneEditor(
          editHost,
          bundle,
          row,
          identity,
          () => !playing && shown?.identity === identity && current.id === identity.scene_id,
          () => {
            if (!signal.aborted) return go('frames', report.collection_id, row);
          },
        );
      else editHost.append(el('p', '영상 일치를 모두 확인하기 전에는 편집할 수 없습니다.', 'loading'));
      if (imageLabels.open) await loadLabels(identity, path, frameSignal, shown.labels);
      if (ticket !== sequence || signal.aborted) return;
      toggleEditing();
      schedule(ticket, row);
    } catch (error) {
      if (frameSignal.aborted || signal.aborted || ticket !== sequence) return;
      playing = false;
      toggleEditing();
      editHost.replaceChildren(el('p', error.message, 'loading'));
    }
  }
  rebuild(request?.anchor_us);
  await paint();
}
function sceneEditor(host, bundle, row, identity, active, reload) {
  host.append(
    el(
      'p',
      row.eligible ? '연구 승인에 포함된 화면입니다.' : t(row.exclusion, '연구자 판단 대기'),
      'subtle',
    ),
  );
  const id = el('details');
  id.append(el('summary', '현재 장면 식별자'));
  id.append(el('p', identity.scene_id, 'id-caption mono'));
  host.append(id);
  const form = el('fieldset');
  form.className = 'edit-fields';
  host.append(form);
  const draftKey = `${bundle.quality_hash}/${identity.scene_id}`;
  const pending = state.reviewDrafts.get(draftKey);
  const reason = judgmentField(researchContext, form, [], pending?.reason);
  const controls = el('div', '', 'controls');
  form.append(controls);
  const send = async (kind, action, target, payload) => {
    if (!active()) throw new Error('재생을 멈추고 현재 화면이 표시된 후 편집하세요.');
    if (action === 'approve') {
      await api(`/api/collection/${bundle.report.collection_id}/review-scope/commit`, {
        body: {
          kind, action, scene: identity.scene_id, revision: bundle.revision, quality_hash: bundle.quality_hash,
          judgment: reason.choice.value, comment: reason.comment.value,
        },
      });
      await refresh();
    } else {
      await updateReview(bundle, { kind, action, target, reason: reason.value(), payload, scene: identity });
    }
    state.reviewDrafts.delete(draftKey);
    await reload();
  };
  for (const [title, kind, action, item, cls] of [
    ['화면 승인', 'scene', 'approve', row.id, 'primary'],
    ['화면 제외', 'scene', 'exclude', row.id, 'danger'],
    ['화면 판단 해제', 'scene', 'clear', row.id, ''],
    ['이 시점 전체 제외', 'anchor', 'exclude', String(row.anchor_us), 'danger'],
    ['시점 제외 해제', 'anchor', 'clear', String(row.anchor_us), ''],
  ]) {
    const btn = button(title, () => send(kind, action, item), cls);
    btn.disabled =
      action === 'approve' &&
      (!['PASS', 'REVIEW'].includes(row.status) ||
        !['PASS', 'REVIEW'].includes(bundle.report.episode_status));
    controls.append(btn);
  }
  const interval = details(
    form,
    '시간 구간 제외',
    '시간을 초 단위로 입력합니다. 범위 안에 있는 모든 유형의 화면에 적용됩니다.',
  );
  const intervalControls = el('div', '', 'controls');
  interval.append(intervalControls);
  const start = input('시작 시각 (초)', pending?.start ?? String(row.anchor_us / 1e6), 'number'),
    stop = input('끝 시각 (초)', pending?.stop ?? String(row.anchor_us / 1e6), 'number');
  for (const x of [start, stop]) {
    x.min = '0';
    x.step = '0.001';
  }
  intervalControls.append(field('시작 (초)', start), field('끝 (초)', stop));
  for (const [title, action] of [
    ['구간 제외', 'exclude'],
    ['구간 제외 해제', 'clear'],
  ])
    intervalControls.append(
      button(title, () => {
        if (!start.value || !stop.value) throw new Error('시작과 끝 시각을 입력하세요.');
        const a = Math.round(Number(start.value) * 1e6),
          b = Math.round(Number(stop.value) * 1e6);
        return send('interval', action, `${a}-${b}`, { start_us: a, end_us: b });
      }),
    );
  const tags = details(
    form,
    '수동 태그 수정',
    '사람이 확인한 분류를 기록합니다. 자동 분류는 감사 근거로 보존됩니다.',
  );
  const maneuvers = [
    'Straight',
    'Curve Following',
    'Left Turn',
    'Right Turn',
    'Lane Change Left',
    'Lane Change Right',
    'Lane Return',
    'Stationary',
    'Reverse',
    'Unknown / Ambiguous',
  ];
  const lateral = select(
    [['', '자동 분류 사용'], ...maneuvers.map((k) => [k, t(k)])],
    pending?.lateral ?? row.reviewed_tags?.lateral ?? '',
    '수동 횡방향 분류',
  );
  const selected = values(row.reviewed_tags?.interaction).filter((key) => key !== 'Unknown');
  const interaction = input('상호작용 태그', pending?.interaction ?? selected.join(', '));
  const custom = input('사용자 태그', pending?.custom ?? (row.reviewed_tags?.custom ?? []).join(', '));
  tags.append(
    field('횡방향 분류', lateral),
    field('상호작용 태그 (쉼표로 구분)', interaction),
    field('사용자 태그 (쉼표로 구분)', custom),
    button('태그 저장', () =>
      send('tags', 'annotate', row.id, {
        lateral: lateral.value,
        interaction: interaction.value
          .split(',')
          .map((x) => x.trim())
          .filter(Boolean),
        custom: custom.value
          .split(',')
          .map((x) => x.trim())
          .filter(Boolean),
      }),
    ),
  );
  form.addEventListener('input', () => {
    state.reviewDrafts.delete(draftKey);
    state.reviewDrafts.set(draftKey, {
      reason: reason.draft(),
      start: start.value,
      stop: stop.value,
      lateral: lateral.value,
      interaction: interaction.value,
      custom: custom.value,
    });
    if (state.reviewDrafts.size > 50) state.reviewDrafts.delete(state.reviewDrafts.keys().next().value);
  });
}
const groups = {
  scenario: ['설정된 시나리오', (row) => row.scenario],
  family: ['관측 상황 범주', (row) => row.taxonomy.scenario_family],
  lateral: ['횡방향 행동', (row) => row.reviewed_tags?.lateral || row.taxonomy.surrounding?.lateral],
  longitudinal: ['종방향 행동', (row) => row.taxonomy.surrounding?.longitudinal],
  event: ['복합 행동', (row) => row.events?.map((e) => e.label)],
  interaction: [
    '상호작용',
    (row) =>
      row.reviewed_tags?.interaction?.length
        ? row.reviewed_tags.interaction
        : row.taxonomy.interaction?.map((item) => item.label),
  ],
  town: ['지도', (row) => row.town],
  weather: [
    '날씨',
    (row) =>
      row.taxonomy.environment?.weather?.precipitation > 0
        ? 'Rain'
        : row.taxonomy.environment?.weather
          ? 'Dry'
          : null,
  ],
  lighting: ['조명', (row) => row.taxonomy.environment?.lighting],
  environment: ['도로 환경', (row) => row.taxonomy.environment?.road_geometry],
  quality: ['자동 품질', (row) => row.status],
  approval: [
    '연구자 판단',
    (row) => (row.eligible ? '승인' : row.manual_exclusion ? '제외' : '판단 대기'),
  ],
  view: ['카메라 유형', (row) => row.view],
};
const populations = [
  ['all', '전체 등록 화면'],
  ['PASS', '자동 통과'],
  ['REVIEW', '자동 검토 필요'],
  ['FAIL', '자동 실패'],
  ['NOT TESTED', '증거 부족'],
  ['sample', '공식 정답 생성 성공'],
  ['candidate', '승인 후보'],
  ['approved', '연구 승인'],
  ['excluded', '연구 제외'],
  ['version_train', '발행 버전의 학습 화면'],
  ['version_validation', '발행 버전의 검증 화면'],
];
function matchingPopulation(row, key, versionIds) {
  if (key.startsWith('version_')) return versionIds.has(row.id);
  return (
    key === 'all' ||
    key === row.status ||
    (key === 'sample' && row.labels_available) ||
    (key === 'candidate' && row.candidate) ||
    (key === 'approved' && row.eligible) ||
    (key === 'excluded' && row.manual_exclusion)
  );
}
function measureRows(rows, unit) {
  if (unit === 'episode') return new Set(rows.map((row) => row.episode_id)).size;
  if (unit === 'event')
    return new Set(
      rows.flatMap((row) =>
        (row.events ?? []).map((e) => `${row.episode_id}:${e.label}:${e.start_us}:${e.end_us}`),
      ),
    ).size;
  if (unit === 'anchor' || unit === 'seconds') {
    const anchors = new Map(rows.map((row) => [`${row.episode_id}:${row.anchor_us}`, row]));
    return unit === 'anchor'
      ? anchors.size
      : [...anchors.values()]
          .filter((row) => row.candidate)
          .reduce((n, row) => n + 1 / (row.camera_hz || 4), 0);
  }
  return rows.length;
}
function seedSample(rows, limit) {
  const score = (text) =>
    [...text].reduce((hash, char) => Math.imul(hash ^ char.charCodeAt(0), 16777619) >>> 0, 2166136261);
  return [...rows]
    .sort((a, b) => score(`51/${a.id}`) - score(`51/${b.id}`) || a.id.localeCompare(b.id))
    .slice(0, limit);
}
function bars(parent, rows, pick, unit, onSelect) {
  const groups = countBy(rows, pick)
    .map(([key, list]) => [key, list, measureRows(list, unit)])
    .sort((a, b) => b[2] - a[2]);
  if (!groups.length) {
    parent.append(el('p', '선택 조건에 맞는 자료가 없습니다.', 'loading'));
    return;
  }
  const wrap = el('div', '', 'bars');
  parent.append(wrap);
  const total = measureRows(rows, unit);
  const max = Math.max(1, ...groups.map((row) => row[2]));
  groups.forEach(([key, list, count]) => {
    const bar = button('', () => onSelect(list, t(key)), 'bar-row');
    const progress = el('progress');
    progress.max = max;
    progress.value = count;
    progress.setAttribute('aria-label', `${t(key)} ${fmt(count)}`);
    bar.append(
      el('span', t(key)),
      progress,
      el('span', `${fmt(count)} · ${fmt(total ? (count / total) * 100 : 0, 1)}%`),
    );
    wrap.append(bar);
  });
}
function heatmap(parent, rows, keys, unit, drill) {
  const x = groups[keys[0]][1],
    y = groups[keys[1]][1];
  const bins = new Map();
  for (const row of rows)
    for (const v of new Set(values(y(row))))
      for (const h of new Set(values(x(row)))) {
        const key = JSON.stringify([v, h]);
        if (!bins.has(key)) bins.set(key, []);
        bins.get(key).push(row);
      }
  const columns = countBy(rows, x).map(([key]) => key),
    lines = countBy(rows, y).map(([key]) => key);
  const largest = Math.max(1, ...[...bins.values()].map((items) => measureRows(items, unit)));
  const grid = table(
    parent,
    [`${groups[keys[1]][0]} / ${groups[keys[0]][0]}`, ...columns.map((k) => t(k))],
    lines.map((v) => [
      t(v),
      ...columns.map((h) => {
        const items = bins.get(JSON.stringify([v, h])) ?? [];
        const n = measureRows(items, unit);
        const cell = button(
          fmt(n),
          () => drill(items, `${t(v)} / ${t(h)}`),
          `cell heat${Math.ceil((n / largest) * 5)}`,
        );
        cell.disabled = !items.length;
        cell.title = `${t(v)} / ${t(h)} · ${fmt(n)}`;
        return cell;
      }),
    ]),
  );
  grid.classList.add('heat');
}
function histogram(parent, rows, metric, drill) {
  const [name, unit] = measurements[metric];
  const measured = rows
    .map((row) => [row.taxonomy.physical?.[metric], row])
    .filter(([value]) => Number.isFinite(value));
  parent.append(
    el(
      'p',
      `정상적으로 계산된 값 ${int.format(measured.length)}개 · 결측 ${int.format(rows.length - measured.length)}개`,
      'subtle',
    ),
  );
  if (!measured.length) return;
  const sorted = measured.map(([value]) => value).sort((a, b) => a - b);
  const lo = sorted[0],
    hi = sorted.at(-1);
  kv(parent, [
    [
      '최소 / 중앙 / 최대',
      `${fmt(lo)} / ${fmt(sorted[Math.floor(sorted.length / 2)])} / ${fmt(hi)} ${unit}`,
    ],
  ]);
  const n = lo === hi ? 1 : Math.min(12, Math.max(2, Math.ceil(Math.sqrt(sorted.length))));
  const span = (hi - lo) / n || 1;
  const bins = Array.from({ length: n }, () => []);
  for (const [value, row] of measured) bins[Math.min(n - 1, Math.floor((value - lo) / span))].push(row);
  const max = Math.max(1, ...bins.map((items) => items.length));
  const listing = el('div', '', 'bars');
  parent.append(listing);
  bins.forEach((bin, index) => {
    const from = lo + index * span,
      to = lo === hi ? hi : Math.min(lo + (index + 1) * span, hi);
    const title = `${fmt(from, 3)} ~ ${fmt(to, 3)} ${unit}`;
    const entry = button('', () => drill(bin, `${name} ${title}`), 'bar-row');
    const meter = el('progress');
    meter.max = max;
    meter.value = bin.length;
    entry.append(el('span', title), meter, el('span', `${bin.length}개`));
    entry.disabled = !bin.length;
    listing.append(entry);
  });
}
async function distribution(signal) {
  const [payload, versions] = await Promise.all([
    api('/api/distribution', { signal }),
    api('/api/versions', { signal }),
  ]);
  signal.throwIfAborted();
  const rows = payload.scenes;
  const controls = card(
    '탐색 조건',
    target,
    '범주의 막대나 수치 범위를 누르면 아래 실제 장면 목록을 엽니다.',
  );
  const settings = el('div', '', 'compact-grid');
  controls.append(settings);
  const grouping = select(
    Object.entries(groups).map(([k, [name]]) => [k, name]),
    'lateral',
    '막대 분류 기준',
  );
  const population = select(populations, 'all', '포함 범위');
  const unit = select(
    [
      ['view', '화면 수'],
      ['anchor', '고유 촬영 시점 수'],
      ['episode', '주행 수'],
      ['seconds', '승인 후보 촬영 시간 (초)'],
      ['event', '복합 행동 수'],
    ],
    'view',
    '집계 단위',
  );
  const town = select(
    [['', '전체 지도'], ...[...new Set(rows.map((row) => row.town))].sort().map((name) => [name, name])],
    '',
    '지도 필터',
  );
  const wx = select(
    [
      ['', '전체 날씨'],
      ['Rain', '강수'],
      ['Dry', '무강수'],
    ],
    '',
    '날씨 필터',
  );
  const scenario = select(
    [['', '전체 시나리오'], ...countBy(rows, groups.scenario[1]).map(([key]) => [key, t(key)])],
    '',
    '시나리오 필터',
  );
  const maneuver = select(
    [['', '전체 주행 행동'], ...countBy(rows, groups.lateral[1]).map(([key]) => [key, t(key)])],
    '',
    '행동 필터',
  );
  const version = select(
    versions.versions
      .filter((row) => row.available !== false)
      .map((row) => [`${row.purpose}/${row.version}`, `${row.version} · ${t(row.purpose)}`]),
    undefined,
    '발행 버전',
  );
  const versionField = field('발행 버전', version);
  versionField.hidden = true;
  settings.append(
    field('막대 분류', grouping),
    field('포함 범위', population),
    field('집계 단위', unit),
    field('지도', town),
    field('날씨', wx),
    field('시나리오', scenario),
    field('행동', maneuver),
    versionField,
  );
  const layout = el('div', '', 'cols');
  target.append(layout);
  const category = card('범주별 분포', layout),
    heat = card('교차 분포', layout);
  const barHost = el('div'),
    heatHost = el('div');
  category.append(barHost);
  const crossings = [
    ['scenario,lateral', '시나리오 × 횡방향 행동'],
    ['scenario,longitudinal', '시나리오 × 종방향 행동'],
    ['scenario,weather', '시나리오 × 날씨'],
    ['lateral,environment', '행동 × 도로 환경'],
    ['lateral,interaction', '행동 × 상호작용'],
    ['scenario,quality', '시나리오 × 품질'],
    ['lateral,approval', '행동 × 승인'],
  ];
  const cross = select(crossings, crossings[0][0], '교차 분포 분류');
  heat.append(cross, heatHost);
  const layout2 = el('div', '', 'cols');
  target.append(layout2);
  const physical = card('물리량 히스토그램', layout2),
    trend = card(
      '실제 미래 궤적',
      layout2,
      '차량 위치를 원점으로 맞춰 미래 2초의 실제 움직임을 겹쳐 봅니다.',
    );
  const metric = select(
    Object.entries(measurements).map(([k, [name, unit]]) => [k, `${name} (${unit})`]),
    'speed_mps',
    '물리량',
  );
  const histHost = el('div'),
    trace = el('div');
  physical.append(metric, histHost);
  trend.append(trace);
  const matches = card('조건에 맞는 실제 장면');
  const list = el('div'),
    pager = el('div', '', 'page-actions');
  matches.append(list, pager);
  const mapPanel = card(
    '공식 지도 위의 실제 주행',
    target,
    '하나의 주행을 선택하면 같은 지도 좌표에 차선, 주행 궤적과 주요 시점이 표시됩니다.',
  );
  const mapHost = el('div');
  let activeMapRequest = 0;
  const mapSelect = select(
    [
      ['', '주행을 선택하세요'],
      ...state.collections.map((item) => [
        item.collection_id,
        `${routeName(item.spec)} · ${item.spec.route_id}`,
      ]),
    ],
    '',
    '지도 주행',
    async (id) => {
      const serial = ++activeMapRequest;
      mapHost.replaceChildren();
      if (!id) return;
      mapHost.append(el('p', '공식 지도를 불러오는 중입니다.', 'loading'));
      const data = await api(`/api/collection/${id}/map`, { signal });
      if (signal.aborted || serial !== activeMapRequest) return;
      mapHost.replaceChildren();
      chart(
        mapHost,
        [
          ...data.lanes.map((l) => ({ points: l.points, color: l.color ?? '#bacad0', width: 1 })),
          { name: '차량 궤적', points: data.track, color: '#087766', width: 2 },
        ],
        ['지도 X (m)', '지도 Y (m)'],
        true,
        data.markers ?? [],
      );
      kv(mapHost, [
        ['지도', data.town],
        ['차선 및 교차로 선분', data.lanes.length],
        ['표시한 주요 시점', data.markers?.length],
      ]);
      const marked = details(
        mapHost,
        '지도에 표시한 시각과 관련 장면',
        '시각을 누르면 해당 지점과 가장 가까운 카메라 장면이 열립니다.',
      );
      table(
        marked,
        ['시각', '근거', '관련 객체'],
        (data.markers ?? []).map((item) => [
          sceneLink({ anchor_us: item.time_us, view: item.view }, id, clock(item.time_us)),
          item.metric ? motionMetrics[item.metric]?.[0] : t(item.status),
          item.actor_ids?.join(', '),
        ]),
        true,
      );
    },
  );
  mapPanel.append(mapSelect, mapHost);
  let current = [],
    candidates = [],
    currentLabel = '',
    page = 0,
    revision = 0;
  function drill(next, label) {
    current = next;
    currentLabel = label;
    page = 0;
    drawScenes();
  }
  function drawScenes() {
    list.replaceChildren();
    pager.replaceChildren();
    const start = page * 25;
    list.append(el('p', `${currentLabel} · 화면 ${int.format(current.length)}개`, 'subtle'));
    table(
      list,
      ['시나리오', '지도', '촬영 시각', '카메라 유형', '자동 품질', '연구 판단', ''],
      current
        .slice(start, start + 25)
        .map((row) => [
          t(row.scenario),
          row.town,
          clock(row.anchor_us),
          t(row.view),
          pill(row.status),
          row.eligible ? '승인' : t(row.exclusion, '판단 대기'),
          sceneLink(row, row.collection_id),
        ]),
      true,
    );
    const back = button('이전 목록', () => {
        page--;
        drawScenes();
      }),
      next = button('다음 목록', () => {
        page++;
        drawScenes();
      });
    back.disabled = page === 0;
    next.disabled = start + 25 >= current.length;
    pager.append(
      button('필터 결과 전체', () => drill(candidates, '필터 결과')),
      back,
      el('span', `${page + 1} / ${Math.max(1, Math.ceil(current.length / 25))}`, 'num'),
      next,
    );
    trace.replaceChildren();
    const unique = [
      ...new Map(
        current
          .filter((row) => row.taxonomy.future?.trajectory_forward_right_m?.length)
          .map((row) => [`${row.episode_id}:${row.anchor_us}`, row]),
      ).values(),
    ];
    const sampled = seedSample(unique, 48);
    trace.append(
      el('p', `고유 시점 ${unique.length}개 중 ${sampled.length}개 표시 · 선택 시드 51`, 'subtle'),
    );
    chart(
      trace,
      sampled.map((row) => ({
        points: row.taxonomy.future.trajectory_forward_right_m,
        color: '#087766',
        width: 1,
      })),
      ['전방 거리 (m)', '우측 거리 (m)'],
    );
  }
  async function redraw() {
    const ticket = ++revision;
    versionField.hidden = !population.value.startsWith('version_');
    let versionIds = new Set(),
      frozenRows = [];
    if (!versionField.hidden && version.value) {
      const lists = await api(`/api/version/${version.value}/scenes`, { signal });
      frozenRows = lists[population.value.slice(8)];
      versionIds = new Set(frozenRows.map((row) => row.id));
    }
    if (ticket !== revision || signal.aborted) return;
    const selectedRows = versionField.hidden
      ? rows
      : frozenRows.map((row) => {
          const saved = row.snapshot;
          return {
            ...row,
            collection_id: row.collection,
            town: saved?.town,
            scenario: saved?.scenario,
            camera_hz: saved?.camera_hz,
            eligible: true,
            candidate: !!saved?.scene_quality,
            status: saved?.scene_quality,
            events: saved?.events,
            reviewed_tags: { lateral: saved?.lateral, interaction: saved?.interaction },
            taxonomy: {
              scenario_family: saved?.scenario_family,
              physical: saved?.physical,
              future: { trajectory_forward_right_m: saved?.future },
              surrounding: { lateral: saved?.lateral, longitudinal: saved?.longitudinal },
              environment: {
                weather: saved?.weather,
                lighting: saved?.lighting,
                road_geometry: saved?.environment,
              },
              interaction: [],
            },
          };
        });
    const matching = selectedRows.filter(
      (row) =>
        (!town.value || row.town === town.value) &&
        (!wx.value || groups.weather[1](row) === wx.value) &&
        (!scenario.value || row.scenario === scenario.value) &&
        (!maneuver.value || groups.lateral[1](row) === maneuver.value),
    );
    candidates = matching.filter((row) => matchingPopulation(row, population.value, versionIds));
    barHost.replaceChildren();
    heatHost.replaceChildren();
    histHost.replaceChildren();
    bars(barHost, candidates, groups[grouping.value][1], unit.value, drill);
    if (!versionField.hidden && frozenRows.some((row) => !row.snapshot?.physical))
      barHost.append(
        el('p', '이전 버전에서 저장하지 않은 항목은 분류 미확인 또는 결측으로 집계합니다.', 'subtle'),
      );
    kv(barHost, [
      ['전체 수집 화면', matching.length],
      ['승인 후보', matching.filter((row) => row.candidate).length],
      ['연구 승인', matching.filter((row) => row.eligible).length],
    ]);
    heatmap(heatHost, candidates, cross.value.split(','), unit.value, drill);
    histogram(histHost, candidates, metric.value, drill);
    drill(candidates, '필터 결과');
  }
  for (const control of [
    grouping,
    population,
    unit,
    town,
    wx,
    scenario,
    maneuver,
    version,
    cross,
    metric,
  ])
    control.onchange = () => run(redraw);
  await redraw();
}
async function versions(signal) {
  const data = await api('/api/versions', { signal });
  signal.throwIfAborted();
  const grid = el('div', '', 'cols');
  target.append(grid);
  const builder = card(
    `${t(state.purpose)} 데이터셋 발행`,
    grid,
    '포함할 화면을 준비한 뒤 학습 또는 검증 역할을 선택하고 버전을 발행하세요. 발행해도 학습은 시작되지 않습니다.',
  );
  const prepareResult = el('div', '', 'dataset-preparation');
  const choices = new Map();
  async function prepareCollection(collection, name, countCell) {
    const base = `/api/collection/${collection}`;
    const current = await api(`${base}/review-events`, { signal });
    const body = { action: 'prepare', kind: 'episode', revision: current.revision,
      quality_hash: current.quality_hash, judgment: 'normal' };
    const plan = await api(`${base}/review-scope/preview`, { body, signal });
    signal.throwIfAborted();
    const blocked = Object.entries(plan.blocked).map(([reason, count]) => `${reason} ${count}개`).join(' · ');
    const counts = el('p', `${name} · 포함 가능 ${plan.count}개 / ${plan.scope_count}개`);
    prepareResult.replaceChildren(counts);
    if (blocked) prepareResult.append(el('p', blocked, 'subtle'));
    if (plan.count) {
      const confirm = button('이 화면들을 포함 후보로 확정', async () => {
        confirm.disabled = true;
        try {
          await api(`${base}/review-scope/commit`, { body, signal });
          await refresh(signal);
          countCell.textContent = state.collections.find((col) => col.collection_id === collection)?.eligible ?? 0;
          prepareResult.replaceChildren(el('p', `${name} · 포함 후보 ${countCell.textContent}개를 준비했습니다. 역할을 고르고 버전을 발행할 수 있습니다.`));
        } catch (error) {
          prepareResult.append(el('p', error.message, 'error'));
          confirm.disabled = false;
        }
      }, 'primary');
      prepareResult.append(confirm);
    }
  }

  table(
    builder,
    ['수집 주행', '포함할 화면', '화면 준비', '버전 내 역할'],
    state.collections.map((col) => {
      const choice = select(
        [
          ['', '포함하지 않음'],
          ['train', '학습'],
          ['validation', '검증'],
        ],
        '',
        `${routeName(col.spec)} ${col.spec.route_id} 역할`,
      );
      choices.set(col.collection_id, choice);
      const label = routeName(col.spec);
      const count = el('span', String(col.eligible));
      const prepare = button('포함 후보 확인', () => prepareCollection(col.collection_id, label, count));
      prepare.disabled = !['PASS', 'REVIEW'].includes(col.episode_status);
      return [label, count, prepare, choice];
    }),
    true,
  );
  builder.append(prepareResult);
  const purposeReason = select([
    ['', '발행 목적을 선택하세요'], ['연구자 검수 완료', '연구자 검수 완료'],
    ['기술 검증', '기술 검증'], ['기타', '기타'],
  ], '', '발행 목적');
  builder.append(field('발행 목적', purposeReason));
  const issueDetails = details(builder, '추가 설명', '');
  const issueText = input('발행 추가 설명');
  issueDetails.append(issueText);
  purposeReason.addEventListener('change', () => { if (purposeReason.value === '기타') issueDetails.open = true; });
  const advanced = details(
    builder,
    '특정 화면만 선택',
    '필요할 때만 화면 식별자를 한 줄씩 입력하세요. 빈 칸은 해당 역할에 승인된 모든 화면을 사용합니다.',
  );
  const exact = el('textarea');
  exact.setAttribute('aria-label', '화면 식별자 목록');
  advanced.append(exact);
  const preview = el('div');
  function draft() {
    return {
      revision: state.revision,
      reason: [purposeReason.value, issueText.value.trim()].filter(Boolean).join(' / '),
      splits: Object.fromEntries(
        [...choices].filter(([, node]) => node.value).map(([id, node]) => [id, node.value]),
      ),
      scenes: exact.value.trim() ? exact.value.trim().split(/\s+/) : undefined,
    };
  }
  function signature(body) {
    return JSON.stringify({ revision: body.revision, splits: body.splits, scenes: body.scenes });
  }
  let approvedPreview = null,
    selectionHash = null;
  const publish = button(
    '버전 발행',
    async () => {
      const body = draft();
      if (signature(body) !== approvedPreview) throw new Error('선택을 미리본 후 발행하세요.');
      if (!purposeReason.value || (purposeReason.value === '기타' && !issueText.value.trim()))
        throw new Error('발행 목적과 필요한 추가 설명을 입력하세요.');
      publish.disabled = true;
      try {
        const saved = await api('/api/versions', { body: { ...body, selection_sha256: selectionHash } });
        notice(
          `${saved.version} 발행 완료 · 포함된 화면 ${saved.included}개${saved.current_pending ? ' · 현재 버전 선택을 다시 시도하세요.' : ''}`,
        );
        if (!signal.aborted) await go('versions');
      } catch (error) {
        publish.disabled = false;
        throw error;
      }
    },
    'primary',
  );
  publish.disabled = true;
  for (const node of [...choices.values(), exact])
    node.addEventListener('input', () => {
      publish.disabled = true;
      approvedPreview = null;
      preview.replaceChildren();
    });
  const controls = el('div', '', 'controls');
  builder.append(controls, preview);
  controls.append(
    button('선택 미리보기', async () => {
      const body = draft();
      const result = await api('/api/versions/preview', { body, signal });
      if (signature(draft()) !== signature(body) || signal.aborted) return;
      approvedPreview = signature(body);
      selectionHash = result.selection_sha256;
      publish.disabled = false;
      preview.replaceChildren(
        el('p', `포함 ${result.included.length}개 · 제외 ${result.excluded.length}개`, 'status-detail'),
      );
      table(
        preview,
        ['역할', '포함 화면'],
        ['train', 'validation'].map((split) => [
          t(split),
          result.included.filter((row) => row.split === split).length,
        ]),
      );
      table(
        preview,
        ['제외 이유', '화면 수'],
        countBy(result.excluded, (row) => row.reason).map(([key, list]) => [t(key), list.length]),
        true,
      );
    }),
    publish,
  );
  const history = card(
    '발행 내역',
    grid,
    '버전을 선택해 고정 목록과 실제 학습 실행에 사용할 해시를 확인하세요.',
  );
  if (data.issues?.length) {
    const warnings = details(history, '발행 저장 상태 확인');
    warnings.open = true;
    table(
      warnings,
      ['대상', '확인 내용'],
      data.issues.map((issue) => [issue.version ?? '현재 버전', t(issue.kind)]),
      true,
    );
  }
  const detail = el('div');
  const usable = data.versions.filter((row) => row.available !== false);
  table(
    history,
    ['버전 / 용도', '선택 상태', ''],
    data.versions.map((row) => [
      button(
        `${row.version} · ${t(row.purpose)}`,
        async () => {
          const manifest = await api(`/api/version/${row.purpose}/${row.version}`, { signal });
          signal.throwIfAborted();
          detail.replaceChildren();
          const digest = el('code', row.sha256);
          detail.append(el('h3', `${row.version} 고정 목록`));
          kv(detail, [
            ['포함 화면', manifest.summary.included],
            ['제외 화면', manifest.summary.excluded],
            ['검수 기록', manifest.review_revision],
            ['발행 사유', manifest.reason],
          ]);
          detail.append(el('p', '목록 SHA-256', 'muted'), digest);
          if (row.purpose === 'research' && row.training_ready !== false)
            details(detail, '학습 서버에서 실행할 명령').append(
              el('p', `Data/submit.sh ${row.version} ${row.sha256}`, 'mono'),
            );
        },
        'link',
      ),
      row.available === false
        ? '무결성 점검 필요'
        : row.training_ready === false
          ? '새 품질 기준으로 재검토'
          : row.purpose === 'research' && data.current?.version === row.version
            ? '현재 사용'
            : row.purpose === 'verification'
              ? '기술 검증'
              : '발행됨',
      row.available !== false &&
      row.training_ready !== false &&
      row.purpose === 'research' &&
      (row.version !== data.current?.version ||
        data.issues?.some((issue) => issue.kind === 'current_pending' && issue.version === row.version))
        ? button('현재 버전 선택', async () => {
            await api('/api/versions/current', { body: { version: row.version, sha256: row.sha256 } });
            if (!signal.aborted) await go('versions');
          })
        : '',
    ]),
    true,
  );
  history.append(detail);
  if (usable.length > 1) {
    const comparison = card(
      '발행 버전 비교',
      target,
      '각 버전의 고정 장면 목록을 비교합니다. 과거 버전은 발행 당시 기록만 사용합니다.',
    );
    const options = usable.map((row) => [
      `${row.purpose}/${row.version}`,
      `${row.version} · ${t(row.purpose)}`,
    ]);
    const before = select(options, options[1][0], '비교 기준 버전'),
      after = select(options, options[0][0], '비교 대상 버전');
    const result = el('div');
    const list = el('div', '', 'controls');
    comparison.append(list, result);
    list.append(
      before,
      after,
      button('차이 보기', async () => {
        const [a, b] = await Promise.all(
          [before.value, after.value].map((key) => api(`/api/version/${key}/scenes`, { signal })),
        );
        if (signal.aborted) return;
        result.replaceChildren();
        table(
          result,
          ['역할', '기준 화면', '대상 화면', '추가', '제거'],
          ['train', 'validation'].map((split) => [
            t(split),
            a[split].length,
            b[split].length,
            b[split].filter((row) => !a[split].some((old) => old.id === row.id)).length,
            a[split].filter((row) => !b[split].some((now) => now.id === row.id)).length,
          ]),
        );
        const left = [...a.train, ...a.validation],
          right = [...b.train, ...b.validation];
        for (const [key, name] of [
          ['scenario', '시나리오'],
          ['lateral', '횡방향 행동'],
          ['environment', '환경'],
          ['interaction', '상호작용'],
        ]) {
          const entriesA = countBy(
            left.filter((row) => row.snapshot),
            (row) => row.snapshot[key],
          );
          const entriesB = countBy(
            right.filter((row) => row.snapshot),
            (row) => row.snapshot[key],
          );
          if (!entriesA.length && !entriesB.length) continue;
          result.append(el('h3', name));
          const ma = new Map(entriesA),
            mb = new Map(entriesB);
          table(
            result,
            ['발행 당시 분류', '기준 화면', '대상 화면'],
            [...new Set([...ma.keys(), ...mb.keys()])].map((value) => [
              t(value),
              ma.get(value)?.length ?? '—',
              mb.get(value)?.length ?? '—',
            ]),
          );
        }
        if (!left.some((r) => r.snapshot) || !right.some((r) => r.snapshot))
          result.append(el('p', '일부 과거 버전에는 발행 당시의 분류 기록이 없습니다.', 'subtle'));
      }),
    );
  }
}
const researchContext = {
  api, button, card, clock, details, el, field, fmt, go, input, notice, pill,
  refresh, run, select, state, table, target,
};
const renderers = {
  overview, collections, distribution, developer, frames, versions,
  review: (signal) => renderResearch(researchContext, signal, true),
  scenes: (signal) => renderResearch(researchContext, signal, false),
};
function showLogin() {
  state.screen?.abort();
  state.purpose = null;
  document.querySelector('#evaluation-link').hidden = true;
  target.hidden = true;
  target.replaceChildren();
  login.hidden = false;
  state.reviewDrafts.clear();
  document.querySelector('#logout').hidden = true;
  document.querySelector('#revision').hidden = true;
  document.querySelector('#connection').textContent = '로그아웃 상태';
}
async function openWorkspace() {
  await refresh();
  login.hidden = true;
  document.querySelector('#logout').hidden = false;
  document.querySelector('#connection').textContent = `로그인됨 · ${t(state.purpose)}`;
  notice('');
  await go('overview');
}
for (const item of document.querySelectorAll('nav button'))
  item.onclick = () => {
    if (state.purpose) run(() => go(item.dataset.page));
  };
login.onsubmit = (event) => {
  event.preventDefault();
  const pw = document.querySelector('#password'),
    submit = login.querySelector('button');
  submit.disabled = true;
  run(async () => {
    try {
      await api('/api/login', {
        body: { username: document.querySelector('#username').value, password: pw.value },
      });
      await openWorkspace();
    } finally {
      pw.value = '';
      submit.disabled = false;
    }
  });
};
document.querySelector('#logout').onclick = () =>
  run(async () => {
    await api('/api/logout', { body: {} });
    showLogin();
    notice('로그아웃했습니다.');
  });
openWorkspace().catch((error) => {
  if (error.message !== '로그인한 뒤 이용할 수 있습니다.') notice(error.message, true);
});
