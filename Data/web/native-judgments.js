const boundFields = ['run', 'attempt', 'manifest_sha256', 'event_id', 'event_revision', 'diagnosis_sha256', 'rule_set_version'];
const withoutFrame = ['insufficient_evidence', 'defer'];
const completionLabels = {
  current: '현재 독립 완료 근거',
  previous: '이전 독립 완료 근거',
  legacy_unrecorded: '독립 완료 출처 미기록',
};

export function nativeJudgments({api, get, guard, checkedLink, seek, reload}) {
  const form = get('review-form'), note = get('review-message'), evidence = get('review-frame');
  let generation = 0, current, saving = false, stale = false, retry;

  function clear() {
    generation++;
    current = retry = null;
    stale = saving = false;
    form.hidden = get('review-history').hidden = get('native-review-evidence').hidden = true;
    note.textContent = '';
    get('history').replaceChildren();
  }

  function update() {
    const judgment = get('judgment').value;
    get('candidate-causes').hidden = !['partial_revision', 'add_cause'].includes(judgment);
    get('reason-area').hidden = !['partial_revision', 'missed_event', 'insufficient_evidence'].includes(judgment);
    get('save-review').disabled = saving || stale || !current?.write_enabled || !judgment
      || (judgment === 'confirm' && !current.can_confirm)
      || (!withoutFrame.includes(judgment) && !evidence.value);
  }

  function render(context, diagnostic) {
    const ids = {run: diagnostic.evaluation_run_id, attempt: diagnostic.attempt_id, event_id: diagnostic.event_id,
      manifest_sha256: diagnostic.manifest_sha256, diagnosis_sha256: diagnostic.diagnosis_sha256,
      rule_set_version: diagnostic.document.rule_set_version};
    if (Object.keys(ids).some(key => context[key] !== ids[key]) || !context.write_enabled
        || !['native_diagnosis_technical', 'native_diagnosis_researcher'].includes(context.record_scope))
      throw new Error('검수 대상이나 저장 범위가 일치하지 않습니다.');
    const basis = context.independent_completion;
    if (context.record_scope === 'native_diagnosis_researcher' &&
        (!basis || !Number.isSafeInteger(basis.revision) || basis.revision < 1 || !/^[0-9a-f]{64}$/.test(basis.evidence_sha256)))
      throw new Error('독립 판독 완료 판본을 다시 불러오세요.');
    current = {...context, url: checkedLink(diagnostic.review_url)};
    form.reset();
    const options = Object.entries(context.judgments).map(([value, label]) => new Option(label, value));
    options.find(option => option.value === 'confirm').disabled = !context.can_confirm;
    get('judgment').replaceChildren(new Option('판단 선택', ''), ...options);
    evidence.replaceChildren(new Option('근거 미선택', ''), ...context.evidence_frames.map(row =>
      new Option(`Frame ${row.world_frame} · ${row.observation_id}`, String(row.world_frame))));
    get('cause-list').replaceChildren(...Object.entries(context.causes).map(([value, text]) => {
      const label = document.createElement('label'), input = document.createElement('input');
      input.type = 'checkbox';
      input.value = value;
      label.append(input, ` ${text}`);
      return label;
    }));
    const completion = basis ? ` · 독립 판독 완료 ${basis.revision}판` : '';
    get('native-review-provenance').textContent = `${context.event_id} · 자동 진단 규칙 ${context.rule_set_version} · ${context.history.length}판${completion}`;
    get('history').replaceChildren(...context.history.map(entry => {
      const li = document.createElement('li'), detail = document.createElement('pre');
      const frame = entry.evidence ? `Frame ${entry.evidence.world_frame} · ${entry.evidence.observation_id}` : '근거 미선택';
      li.append(`${entry.review_revision}판 · ${context.judgments[entry.judgment]} · ${entry.reviewer} · ${entry.reviewed_at_utc} · ${frame}`);
      const label = completionLabels[entry.independent_completion_status];
      if (label) {
        const reference = entry.independent_completion;
        li.append(reference ? ` · ${label} ${reference.revision}판` : ` · ${label}`);
      }
      detail.textContent = JSON.stringify({이전_판본: entry.previous_revision, 규칙: entry.rule_versions,
        근거: entry.reason, 설명: entry.note, 자동_진단과_차이: entry.diagnosis_comparison, 변경: entry.changes}, null, 2);
      li.append(detail);
      return li;
    }));
    form.hidden = get('review-history').hidden = get('native-review-evidence').hidden = false;
    update();
  }

  async function show(diagnostic) {
    if (!diagnostic?.review_url) return;
    const sequence = generation;
    try {
      const context = await api(checkedLink(diagnostic.review_url));
      if (sequence === generation) render(context, diagnostic);
    } catch (error) {
      if (sequence === generation) get('screen-message').textContent = error.message;
    }
  }

  get('judgment').onchange = update;
  evidence.onchange = guard(async () => {
    update();
    if (evidence.value) await seek(Number(evidence.value));
  }, 'review-message');
  get('reload-review').onclick = guard(() => reload(), 'review-message');
  form.onsubmit = async event => {
    event.preventDefault();
    if (get('save-review').disabled || !current) return;
    const context = current, sequence = generation;
    const judgment = get('judgment').value;
    const body = Object.fromEntries(boundFields.map(key => [key, context[key]]));
    if (context.independent_completion) body.independent_completion = context.independent_completion;
    Object.assign(body, {
      expected_revision: context.history.at(-1)?.review_revision ?? 0, judgment,
      evidence: context.evidence_frames.find(row => String(row.world_frame) === evidence.value) ?? null,
      candidate_causes: get('candidate-causes').hidden ? [] : [...get('cause-list').querySelectorAll('input:checked')].map(input => input.value),
      reason: get('reason-area').hidden ? '' : get('reason').value, note: get('note').value,
    });
    const fingerprint = JSON.stringify(body);
    if (retry?.fingerprint !== fingerprint) retry = {fingerprint, id: crypto.randomUUID().replaceAll('-', '')};
    saving = true;
    update();
    try {
      const result = await api(context.url, {...body, operation_id: retry.id});
      if (sequence !== generation) return;
      await reload();
      const kind = context.record_scope === 'native_diagnosis_technical' ? '기술 판단' : '검수 판단';
      if (current?.event_id === context.event_id) note.textContent = `${kind} ${result.entry.review_revision}판을 저장했습니다.`;
    } catch (error) {
      if (sequence === generation) {
        stale = error.status === 409;
        note.textContent = stale ? '판본 또는 근거가 변경됐습니다. 이력을 새로고침한 뒤 다시 검수하세요.' : error.message;
      }
    } finally {
      if (sequence === generation) {
        saving = false;
        update();
      }
    }
  };
  clear();
  return {clear, show};
}
