const filters = {
  source_kind: '자료 출처', run: 'Run', model: '모델', route: 'Route', town: 'Town', scenario: '시나리오',
  official_failure: '공식 실패', diagnostic_warning: '진단 경고', failure_type: '실패 유형', candidate_cause: '원인 후보',
  severity: '심각도', evidence_status: '근거 상태', review_status: '검수 상태',
};
const labels = {
  unconfirmed: '미확인', carla_evaluation: '실제 평가', cpu_contract_fixture: 'CPU 검증 자료',
  synthetic_producer_fixture: '합성 검수 자료', confirmed: '공식 실패 확인', fixture_recorded: '검증용 실패 기록',
  unlinked: '공식 실패 연결 미확인', present: '경고 있음', none: '지지 판정 경고 없음',
  risk_warning: '위험 경고', available: '근거 확보', complete: '근거 확보', partial: '근거 일부 확보',
  insufficient: '근거 부족', unreviewed: '미검수', reviewed: '저장된 검수 있음',
  COLLISION_VEHICLE: '차량 충돌', COLLISION_PEDESTRIAN: '보행자 충돌', COLLISION_STATIC: '장애물 충돌',
  VEHICLE_BLOCKED: '주행 정체', ROUTE_DEVIATION: '경로 이탈', ROUTE_TIMEOUT: '경로 시간 초과',
  TEST_MISSING_EVIDENCE: '검증용 근거 결측 사건',
  CONTROL_SUSPECTED: '제어 이상 의심', NAVIGATION_INTENT_SUSPECTED: '경로 의도 이상 의심',
  PERCEPTION_SUSPECTED: '인지 이상 의심', SPATIAL_PLANNING_SUSPECTED: '공간 경로 이상 의심',
  SPEED_PLANNING_SUSPECTED: '속도 계획 이상 의심', TEMPORAL_PLANNING_SUSPECTED: '시간별 경로 이상 의심',
  candidate: '후보', detected: '감지', ended: '종료', recovery_candidate: '회복 후보',
  ttc: 'TTC', clearance: '차체 간격', closing_speed: '접근 속도', ego_snapshot_speed: 'Ego 속도',
  actual_controller_target_speed: '실제 적용 목표 속도', applied_brake: '제동', prediction_age_us: '예측 경과',
  confirm: '동의', partial_revision: '일부 수정', add_cause: '추가 원인', defer: '판단 보류',
  insufficient_evidence: '근거 부족', false_positive: 'False Positive', missed_event: '미탐지 이벤트',
};
const reasons = {
  supported_diagnostic_candidates: '지지 판정을 받은 자동 진단 후보가 있습니다.',
  recorded_risk_warning: '같은 사건에 연결된 위험 신호가 기록됐습니다.',
  check_evaluator_event: '평가기 사건 기록과 시각을 확인하세요.',
  warning_event_relation_unconfirmed: '경고의 공식 사건 연결을 확인할 수 없습니다.',
  recorded_model_missing: '원본 모델명 없음', recorded_town_missing: '원본 Town 없음',
  scenario_binding_missing: '시나리오 연결 미확인', official_failure_not_corroborated: '공식 평가기 대조 근거 부족',
  diagnostic_evidence_missing_or_incomplete: '검증 진단이 없거나 근거 부족', warning_type_missing: '원본 경고 종류 없음',
  no_supported_cause_recorded: '지지 판정 후보 기록 없음', severity_not_recorded_or_conflicting: '원본 심각도 미기록 또는 불일치',
  occurrence_not_recorded: '발생 시각 미기록', event_start_not_recorded: '구간 시작 미기록', event_end_not_recorded: '구간 종료 미기록',
  review_store_unavailable: '연결된 검수 판본 저장소 없음', native_review_store_unavailable: '네이티브 검수 판본 연결 미제공',
  no_linked_clip: '이 사건의 연결 클립 없음', no_linked_diagnostic_evidence: '이 사건의 연결 진단 근거 없음',
  risk_lifecycle_inconsistent: '위험 신호의 상태 순서가 일치하지 않아 시점과 근거를 확인할 수 없습니다.',
  timeout_checkpoint_only: '평가기 체크포인트에 기록된 Route 결과입니다. 탐지, 시각, 프레임과 영상은 미확인입니다.',
  mode_has_no_media: '이 기록 모드에 영상 미요청', synthetic_evaluator_result_unavailable: '합성 자료의 공식 실행 결과 미제공',
};
const label = (value) => labels[value] ?? value ?? '미확인';
const reason = (value) => reasons[value] ?? value;

function node(tag, text) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  return item;
}

function renderCard(row, formatTime) {
  const card = node('article'), header = node('header'), details = node('dl');
  card.className = 'failure-group';
  if (row.event_id != null) card.dataset.event = row.event_id;
  card.dataset.source = row.source_kind;
  if (row.actor_id != null) card.dataset.actor = row.actor_id;
  header.append(node('h3', `${label(row.failure_type)} · Route ${row.route_id}`),
    node('p', `${label(row.source_kind)} · Actor ${label(row.actor_id)} · ${row.event_id ?? 'Route 단위 기록'}`));
  card.append(header);
  const when = (clock, missing) => clock ? `${formatTime(clock.simulation_time_us)} · Frame ${clock.world_frame}` : reason(missing) ?? '미기록';
  const field = (name, value) => details.append(node('dt', name), node('dd', value));
  const status = (value, missing) => [label(value), reason(missing)].filter(Boolean).join(' · ');
  const missing = row.missing_reasons;
  field('Run·Attempt', `${row.evaluation_run_id} · ${row.attempt_id}`);
  field('모델·Town', [status(row.model, missing.model), status(row.town, missing.town)].join(' / '));
  field('시나리오', status(row.scenario, missing.scenario) + (row.scenario_basis === 'planned_route_xml' ? ' · XML 예정'
    : row.scenario_basis === 'linked_exposure_journal' ? ' · 연결된 노출 저널' : ''));
  field('발생 / 최초 관측', `${when(row.occurred, missing.occurred)} / ${when(row.first_seen)}`);
  if (row.route_timeout) {
    field('평가기 원문', row.route_timeout.message);
    field('Level A 탐지', when(row.route_timeout.detection, '미확인'));
  }
  field('구간 시작 / 종료', `${when(row.start, missing.start)} / ${when(row.end, missing.end)}`);
  field('공식 실패·결과', [status(row.official_failure, missing.official_failure), status(row.official_result.status,
    row.official_result.reason), row.official_result.driving_score == null ? null : `점수 ${row.official_result.driving_score}`,
    row.official_result.route_completion == null ? null : `완주율 ${row.official_result.route_completion}%`].filter(Boolean).join(' / '));
  field('검수 이유', reason(row.review_reason));
  field('진단 경고·심각도', [status(row.diagnostic_warning, missing.diagnostic_warning), status(row.severity, missing.severity)].join(' / '));
  field('자동 후보', row.candidate_causes.map(label).join(' · ') || reason(missing.candidate_cause));
  field('근거 / 검수', [status(row.evidence.status, row.evidence.reason),
    status(row.review.status, row.review.reason) + (row.review.revision == null ? '' : ` · ${row.review.revision}판 · ${label(row.review.judgment)}`)].join(' / '));
  if (row.evidence.media_windows.length) field('보존 영상 구간 · 주행 시계',
    row.evidence.media_windows.map(window => `${formatTime(window.start_route_time_us)}–${formatTime(window.end_route_time_us)}`).join(' · '));
  const metrics = row.metrics.map(metric => [label(metric.name), metric.value, metric.unit,
    metric.clock ? `(${formatTime(metric.clock.simulation_time_us)})` : null].filter(part => part != null).join(' '));
  field('주요 물리량', metrics.join(' · ') || '검증된 수치 미기록');
  card.append(details);
  if (row.replay_url) {
    const exact = node('a', row.anchor ? `Frame ${row.anchor.world_frame} 검수 열기` : '사건 상세 열기');
    const url = new URL(row.replay_url, location.origin);
    if (url.origin !== location.origin || url.pathname !== '/evaluation-review' || url.searchParams.get('sha') !== row.manifest_sha256
        || url.searchParams.get('event') !== row.event_id) throw new Error('검수 링크의 사건 또는 봉인이 일치하지 않습니다.');
    exact.href = url.href;
    card.append(exact);
  }
  if (row.official_checkpoint_url) {
    const url = new URL(row.official_checkpoint_url, location.origin);
    const path = `/api/pilot/${[row.evaluation_run_id, row.attempt_id, row.manifest_sha256].map(encodeURIComponent).join('/')}/artifacts/official/checkpoint_endpoint.json`;
    if (url.origin !== location.origin || url.pathname !== path) throw new Error('평가기 원본 링크의 봉인이 일치하지 않습니다.');
    const link = node('a', '평가기 체크포인트 원본');
    link.href = url.href;
    card.append(link);
  }
  if (row.warning_rows.length || row.findings.length || row.original_event_key) {
    const sources = node('details'), list = node('ul');
    sources.append(node('summary', `원본 연결 · 신호 ${row.warning_rows.length}건 · 규칙 ${row.findings.length}개`));
    if (row.original_event_key) list.append(node('li', `${row.original_event_key} · Event revision ${row.event_revision}`));
    for (const signal of row.warning_rows) list.append(node('li', [
      signal.warning_id ?? signal.event_id, signal.phase == null ? null : label(signal.phase),
      `Actor ${label(signal.actor_id)}`, `인덱스 행 ${signal.journal_index_row}`, signal.clock ? when(signal.clock) : null, reason(signal.reason),
    ].filter(Boolean).join(' · ')));
    for (const rule of row.findings) list.append(node('li', [rule.diagnostic_id, rule.rule_id, label(rule.evidence_status)].filter(Boolean).join(' · ')));
    sources.append(list);
    card.append(sources);
  }
  return card;
}

export async function openFailureQueue({api, get, button, guard, formatTime}) {
  const form = get('failure-filters'), status = get('failure-queue-status'), fields = get('failure-filter-fields');
  const navigation = get('failure-page'), groups = get('failure-groups');
  let revision = 0;
  fields.replaceChildren();
  const inputs = Object.entries(filters).map(([key, title]) => {
    const field = node('label', title), select = node('select');
    select.name = key;
    field.append(select);
    fields.append(field);
    return select;
  });
  async function load(offset = 0, clear = false) {
    const version = ++revision;
    const selected = new URLSearchParams();
    for (const input of inputs) if (!clear && input.value) selected.set(input.name, input.value);
    selected.set('offset', offset);
    status.textContent = '검수 항목을 불러오는 중';
    const page = await api(`/api/failure-queue?${selected}`);
    if (version !== revision) return;
    for (const input of inputs) {
      const value = selected.get(input.name);
      input.replaceChildren(new Option('전체', ''), ...Object.entries(page.facets[input.name]).map(([key,count]) =>
        new Option(`${label(key)} (${count})`, key)));
      if (value && ![...input.options].some(item => item.value === value)) input.add(new Option(label(value), value));
      input.value = value ?? '';
    }
    groups.replaceChildren(...page.groups.map(row => renderCard(row, formatTime)));
    status.textContent = page.total ? `${page.total}개 검수 구간` : '조건에 맞는 검수 구간이 없습니다.';
    const coverage = get('failure-queue-coverage');
    coverage.replaceChildren(document.createTextNode('CPU·합성 자료에는 검증 출처가 표시됩니다.'));
    if (page.infrastructure_attempts) {
      const overview = node('a', `평가 목록에서 초기화·실행 오류 ${page.infrastructure_attempts}건 보기`);
      overview.href = '/evaluation-review';
      coverage.append(document.createTextNode(' '), overview);
    }
    navigation.replaceChildren();
    navigation.hidden = page.total <= page.limit;
    if (!navigation.hidden) {
      const prev = button('이전', () => load(Math.max(0, page.offset - page.limit)));
      const next = button('다음', () => load(page.offset + page.limit));
      prev.disabled = page.offset === 0;
      next.disabled = page.offset + page.limit >= page.total;
      navigation.append(prev, node('span', `${page.offset + 1}–${page.offset + page.groups.length} / ${page.total}`), next);
    }
    get('failure-queue').hidden = false;
  }
  form.onsubmit = event => {
    event.preventDefault();
    guard(() => load())();
  };
  form.onreset = event => {
    event.preventDefault();
    guard(() => load(0, true))();
  };
  await load();
}
