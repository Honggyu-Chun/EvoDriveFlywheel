const absent = '미기록';
const noRunRecord = '미기록 · 봉인 Run에 해당 항목 없음';
const show = (value) => value ?? absent;
const format = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 2 });
const dateTime = new Intl.DateTimeFormat('ko-KR', {
  timeZone: 'Asia/Seoul', dateStyle: 'medium', timeStyle: 'medium', hour12: false,
});
const sets = { set_a: 'Set A · 회귀 평가', dev10: 'Dev10' };
const roles = {
  first: '첫 시도', later: '후속 시도 · 목적 미기록', unreceived: 'Attempt 미수신 · 실행 미확인',
  first_unconfirmed: '첫 시도 미확인', outside_plan: '계획 외 Attempt', plan_unconfirmed: '계획 미확인',
};
const states = {
  completed: '주행 종료', driving_failed: '주행 실패', infrastructure_error: '인프라 오류',
  interrupted: '실행 중단', sensor_error: '센서 오류', model_execution_error: '모델 실행 오류',
  present: '기록 있음', complete: '수집 완료', partial: '일부 수집', missing_error: '오류로 미생성',
  not_requested: '수집 미요청', unavailable: '확인 불가',
};
const reasons = {
  no_valid_official_values: '유효 공식 값 없음',
  not_dev10: '이 배치에는 검증된 성공률 기준이 없습니다.',
  dev10_registry_unconfirmed: '동결 Dev10 계획 출처를 확인할 수 없습니다.',
  dev10_plan_is_subset: '등록 Dev10 10개 중 일부만 계획했습니다.',
  dev10_first_results_incomplete: '등록 Dev10 10개의 유효한 최초 결과가 필요합니다.',
  dev10_success_basis_unverified: 'Dev10 성공 기준과 최초 연구 평가 근거가 확인되지 않았습니다.',
  capture_manifest_missing: '계측 원본이 생성되지 않았습니다.',
  missing_or_ambiguous_official_checkpoint: '유효한 공식 평가 원본을 확인할 수 없습니다.',
  official_result_unconfirmed: '공식 결과 근거 미확인',
  attempt_seal_conflict: '동일 Attempt의 봉인이 충돌합니다.',
  exposure_source_unavailable: '노출 원본 없음',
  no_exposure_records: '관측된 시나리오 행 없음',
};

function node(tag, content, className) {
  const element = document.createElement(tag);
  if (content != null) element.textContent = content;
  if (className) element.className = className;
  return element;
}

function datetime(raw) {
  if (typeof raw !== 'string' || !/(?:Z|[+-]\d\d:\d\d)$/.test(raw)) return absent;
  const value = new Date(raw);
  return isNaN(value) ? absent : `${dateTime.format(value)} KST`;
}

function checked(url, pattern) {
  const address = new URL(url, location.origin);
  if (address.origin !== location.origin || !pattern.test(address.pathname)) throw new Error('평가 링크의 출처가 일치하지 않습니다.');
  return address;
}

function fieldList(fields) {
  const result = node('dl');
  for (const [label, value] of fields) result.append(node('dt', label), node('dd', show(value)));
  return result;
}

function mean(metric, unit) {
  const value = metric.value == null ? '미산출' : `${format.format(metric.value)}${unit}`;
  return `${value} · 공식 값 ${metric.denominator} / 예정 ${show(metric.planned)}`;
}

function actualExposure(item) {
  const box = node('div');
  if (item == null || item.observed_scenarios == null) {
    box.textContent = `미확인 · ${reasons[item?.reason] ?? show(item?.reason)}`;
    return box;
  }
  if (item.observed_scenarios === 0) {
    box.textContent = '관측 시나리오 0건 · 노출 미확인';
    return box;
  }
  box.append(node('p', `관측 ${item.observed_scenarios} · 노출 확인 ${item.confirmed_exposed} · 미노출 확인 ${item.confirmed_unexposed}`));
  for (const scenario of item.scenarios) {
    const exposed = scenario.exposed == null ? '노출 미확인' : scenario.exposed ? '노출 확인' : '미노출 확인';
    const outcome = { success: '시나리오 성공', failure: '시나리오 실패' }[scenario.outcome];
    box.append(node('p', [scenario.scenario_type ?? scenario.scenario_id, scenario.activation_seen ? '활성 관측' : null, exposed, outcome].filter(Boolean).join(' · ')));
  }
  if (item.remaining_scenarios) box.append(node('p', `외 ${item.remaining_scenarios}건`));
  return box;
}

function rowFor(entry) {
  const { attempt, plan, attempt_kind: kind } = entry;
  const row = node('tr'), route = node('th', `Route ${plan.route_id}`), planned = node('td'), status = node('td');
  route.scope = 'row';
  planned.textContent = [plan.town, plan.scenario].filter(Boolean).join(' · ') || absent;
  if (plan.xml_sha256) planned.title = `원본 XML SHA-256 ${plan.xml_sha256}`;
  status.append(node('p', roles[kind] ?? show(kind)));
  const official = node('td'), evidence = node('td'), detail = node('td');
  if (attempt) {
    status.append(node('p', states[attempt.state] ?? show(attempt.state)));
    if (attempt.started_at) status.append(node('p', datetime(attempt.started_at)));
    const error = attempt.reported_failure;
    if (error) status.append(node('p', [error.reason, error.timeout_seconds == null ? null : `${error.timeout_seconds}초`].filter(Boolean).join(' · ')));
    if (attempt.official_status) {
      official.append(node('p', attempt.official_status), node('p', `점수 ${show(attempt.driving_score)} · 완주율 ${attempt.route_completion == null ? absent : `${attempt.route_completion}%`}`));
    } else {
      official.textContent = `미산출 · ${reasons[attempt.official_reason] ?? show(attempt.official_reason)}`;
    }
    evidence.append(node('p', `계측 ${states[attempt.telemetry_state] ?? show(attempt.telemetry_state)} · 영상 ${states[attempt.evidence_state] ?? show(attempt.evidence_state)}`),
      node('p', attempt.official_event_rows == null ? '공식 이벤트 근거 미확인' : `공식 이벤트 원본 ${attempt.official_event_rows}행`),
      actualExposure(attempt.exposure));
    if (attempt.url) {
      const link = node('a', `Route ${plan.route_id} 상세`);
      link.href = checked(attempt.url, /^\/evaluation-review$/).href;
      detail.append(link);
    }
  }
  row.append(route, planned, status, official, evidence, detail);
  return row;
}

function paging(container, page, button, load, count) {
  container.hidden = page.total <= page.limit;
  container.replaceChildren();
  if (container.hidden) return;
  const previous = button('이전', () => load(Math.max(0, page.offset - page.limit)));
  const next = button('다음', () => load(page.offset + page.limit));
  previous.disabled = page.offset === 0;
  next.disabled = page.offset + page.limit >= page.total;
  container.append(previous, node('span', `${page.offset + 1}–${page.offset + count} / ${page.total}`), next);
}

function batchCard(batch, {api, button}) {
  const counts = batch.counts, official = batch.official;
  const card = node('article', null, 'evaluation-batch');
  const heading = node('h3', show(sets[batch.evaluation_set] ?? batch.evaluation_set));
  const scope = node('p', `Batch ${batch.evaluation_batch_id}`);
  scope.title = `Run 원본 SHA-256 ${batch.plan_sha256}`;
  card.append(heading, scope);
  if (batch.plan_variant_count > 1) card.append(node('p', `이 Batch ID의 원본 계획 ${batch.plan_variant_count}개 · 현재 계획 ${batch.plan_sha256.slice(0, 12)}`));
  if (batch.plan_reason) card.append(node('p', '봉인 Run에서 예정 Route 순서를 확인할 수 없습니다.'));
  const routeCounts = counts.planned == null ? '계획 분모 미확인' : [
    `예정 ${counts.planned}`, `시도 ${counts.attempted}`, `유효 ${counts.valid}`, `오류 ${counts.errors}`,
    `미수신·실행 미확인 ${counts.unreceived}`, `최초 결과 미확인 ${counts.missing_first + counts.first_unconfirmed}`,
    `증거 부족 ${counts.evidence_incomplete}`,
  ].join(' · ');
  const totals = node('p', routeCounts);
  totals.dataset.planCounts = '';
  card.append(totals, node('p', `수신 Attempt ${counts.received_attempts}건 · 후속 ${counts.later_attempts}건 · 유효·오류·평균은 확인된 첫 시도 기준`));
  if (batch.statistics_url) {
    const link = node('a', 'Dev10 기술통계와 LEAD 대체 검색');
    link.href = checked(batch.statistics_url, /^\/evaluation-review$/).href;
    card.append(link);
  }
  if (official.benchmark_routes != null) card.append(node('p', `등록 Dev10 분모 ${official.benchmark_routes}개`));
  const model = batch.model;
  const trigger = batch.trigger_policy_version ?? (batch.trigger_source_sha256
    ? `버전 미기록 · Trigger 소스 SHA-256 ${batch.trigger_source_sha256}`
    : '버전 미기록 · 봉인 Run에 Trigger 출처 없음');
  card.append(fieldList([
    ['모델', [model.name ?? model.model_id, model.seed == null ? null : `모델 Seed ${model.seed}`].filter(Boolean).join(' · ') || absent],
    ['Checkpoint SHA-256', model.checkpoint_sha256 ?? noRunRecord], ['Traffic Seed', batch.traffic_seed ?? noRunRecord],
    ['실행 시작', batch.started_at == null ? noRunRecord : datetime(batch.started_at)], ['기록 모드', batch.profile?.mode],
    ['평가 프로토콜', [batch.protocol_schema, batch.protocol_manifest_sha256].filter(Boolean).join(' · ') || absent],
    ['평가 정책 버전', batch.evaluation_policy_version ?? noRunRecord], ['Trigger 정책', trigger],
    ['Driving Score 평균', mean(official.driving_score, '')], ['Route Completion 평균', mean(official.route_completion, '%')],
    ['공식 Success Rate', `미산출 · ${reasons[official.reason] ?? absent}`],
  ]));
  const details = node('details'), navigation = node('div', null, 'evaluation-actions');
  const table = node('table'), header = node('tr'), body = node('tbody'), wrapper = node('div', null, 'evaluation-batch-table');
  const message = node('p');
  for (const label of ['Route', 'XML 예정 시나리오', '실행 상태', '공식 평가 결과', '증거 및 시나리오 관측·노출', '검수']) {
    const cell = node('th', label);
    cell.scope = 'col';
    header.append(cell);
  }
  table.createTHead().append(header);
  table.append(body);
  wrapper.append(table);
  details.append(node('summary', '예정 Route와 시도 보기'), message, wrapper, navigation);
  let loaded = false;
  async function load(offset) {
    const url = checked(batch.routes_url, /^\/api\/evaluation-catalog\/overview\/[^/]+\/[a-f0-9]{64}$/);
    url.searchParams.set('offset', offset);
    message.textContent = 'Route 불러오는 중';
    try {
      const page = await api(url.href);
      if (page.evaluation_batch_id !== batch.evaluation_batch_id || page.plan_sha256 !== batch.plan_sha256) {
        throw new Error('평가 배치의 계획이 일치하지 않습니다.');
      }
      body.replaceChildren(...page.entries.map(rowFor));
      paging(navigation, page, button, load, page.entries.length);
      message.textContent = page.total ? '' : '수신된 계획과 시도가 없습니다.';
      loaded = true;
    } catch (error) {
      message.textContent = error.message;
    }
  }
  details.addEventListener('toggle', () => {
    if (details.open && !loaded) load(0);
  });
  card.append(details);
  return card;
}

export async function openEvaluationOverview({api, get, button}, offset = 0) {
  const page = await api(`/api/evaluation-catalog/overview?offset=${offset}`);
  get('evaluation-batches').replaceChildren(...(page.batches.length ? page.batches.map((batch) => batchCard(batch, {api, button}))
    : [node('p', '수신된 실제 평가 배치가 없습니다.')]));
  paging(get('evaluation-batch-navigation'), page, button, (next) => openEvaluationOverview({api, get, button}, next), page.batches.length);
}
