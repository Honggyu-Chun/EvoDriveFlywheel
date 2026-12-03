const ruleNames = {
  'perception.visible_actor_class': '가시 객체 분류',
  'spatial.static_footprint_intersection': '공간 경로와 정적 장애물',
  'temporal.dynamic_footprint_forecast': '시간별 계획과 동적 객체',
  'speed.target_during_required_hold': '정지 의무 구간의 목표 속도',
  'control.brake_throttle_interlock': '제동 중 가속 명령',
  'navigation.applied_route_branch': '실제 적용 경로의 분기',
  'observation.applied_plan_camera_clock': '적용 계획의 카메라 시각',
};
const causes = {
  NAVIGATION_INTENT_SUSPECTED: '경로 분기 의도 이상 의심', PERCEPTION_SUSPECTED: '객체 인지 이상 의심',
  SPATIAL_PLANNING_SUSPECTED: '공간 경로 계획 이상 의심', SPEED_PLANNING_SUSPECTED: '속도 계획 이상 의심',
  TEMPORAL_PLANNING_SUSPECTED: '시간별 계획 이상 의심', CONTROL_SUSPECTED: '제어 이상 의심',
  OBSERVATION_OR_SYSTEM_ERROR: '관측 또는 시스템 이상',
};
const verdicts = {
  SUPPORTED: '근거가 후보를 지지함', NOT_SUPPORTED: '이 규칙에서 지지되지 않음',
  INSUFFICIENT_EVIDENCE: '근거 부족', NOT_APPLICABLE: '적용 범위 밖',
};
const levels = {DIRECT_OBSERVATION: '직접 관측', RULE_SUPPORTED: '규칙에 따른 지지', AMBIGUOUS: '상충하는 근거', UNKNOWN: '확인 불가'};
const reasons = {
  official_native_event_corroboration_missing: '이 규칙을 적용할 공식 실패 근거가 확인되지 않았습니다.',
  positive_applied_target_during_verified_hold: '정지 의무가 확인된 시점의 실제 적용 목표 속도가 0보다 큽니다.',
  zero_applied_target_consistent_with_verified_yield_or_signal: '실제 적용 목표 속도 0 m/s가 확인된 양보·신호 정지 조건에 부합합니다.',
  verified_yield_or_detour_excludes_turn_check: '확인된 양보·우회 조건에서는 분기 규칙을 적용하지 않습니다.',
  active_pedestrian_yield: '보행자에게 양보 중',
  ACTIVE_PEDESTRIAN_YIELD: '보행자에게 양보 중',
  CONTROLLING_RED: '진행을 제어하는 적색 신호',
  HOLD: '정지 유지',
  conflicting_frame_bound_evidence: '같은 프레임에서 분류 일치와 불일치 근거가 함께 기록됐습니다.',
  visible_actor_closed_loop_class_mismatch: '가시 객체의 실제 사용 보조 분류와 정답 클래스가 다릅니다.',
  visible_actor_class_matches: '가시 객체의 보조 분류가 정답 클래스와 일치합니다.',
  matched_visibility_gt_and_closed_loop_auxiliary_output_required: '같은 시각의 가시성·정답·실제 보조 출력을 함께 확인할 수 없습니다.',
  oriented_footprints_overlap: '회전 방향을 반영한 차체 영역이 정적 장애물과 겹칩니다.',
  applied_spatial_branch_conflicts_with_required_maneuver: '실제 적용 경로가 요구된 진행 분기와 다릅니다.',
  actual_pre_event_risk_onset_not_established: '실제 위험 시작 시점 미확인',
  no_command_linked_pre_event_response_series: '제어와 연결된 사건 이전 차량 응답 시계열 없음',
  no_time_aligned_weather_record: '동일 시각의 날씨 기록 없음',
  event_does_not_establish_matching_active_scenario_family: '사건 기록만으로 실제 활성 시나리오 종류를 확인할 수 없습니다.',
};
const stages = {
  external_situation: '외부 상황', learner_observation: '관측', applied_prediction_generated: '적용 예측 생성',
  controller_judgment_and_application: '제어 적용', actual_vehicle_response: '실제 차량 응답',
  risk_formation: '위험 형성', official_occurrence: '사건 발생',
};
const quantities = {
  ego_snapshot_speed: 'Ego Snapshot 속도', actual_controller_target_speed: '실제 적용 목표 속도',
  applied_prediction_raw_target_speed: '적용 예측의 후처리 전 목표 속도', applied_steer: '실제 적용 조향',
  applied_throttle: '실제 적용 Throttle', applied_brake: '실제 적용 Brake',
  static_overlap_plan_indices: '장애물과 겹친 계획 표본 인덱스', hold_target: '정지 목표 속도',
};
const signals = {
  ego_snapshot_speed: 'ego_speed', actual_controller_target_speed: 'target_speed', applied_steer: 'steering',
  applied_throttle: 'throttle', applied_brake: 'brake',
};
const reason = (value) => reasons[value] ?? value;
const valueLabel = (value) => value == null ? '미기록' : typeof value === 'object' ? JSON.stringify(value) : String(value);

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (className) item.className = className;
  return item;
}

export function nativeDiagnostics({base, summary, api, get, button, checkedLink, formatTime, seek, seekRevision}) {
  const content = get('native-diagnosis-content'), status = get('native-diagnosis-status');
  let revision = 0, jumpSequence = 0;

  function matches(item, eventId) {
    return item.manifest_sha256 === summary.manifest_sha256 && item.route_id === summary.route_id
      && item.evaluation_batch_id === summary.evaluation_batch_id && item.evaluation_run_id === summary.evaluation_run_id
      && item.attempt_id === summary.attempt_id && item.event_id === eventId;
  }

  function render(report, version) {
    const {document: doc, anchors, sources, event_id: eventId, diagnosis_sha256: digest} = report;
    function link(text, url) {
      const item = node('a', text);
      item.href = checkedLink(url);
      return item;
    }

    function sourceActions(source, quantity) {
      const row = node('span', null, 'native-evidence-actions');
      if (!source) return row;
      const anchor = anchors[source.world_frame];
      if (anchor) {
        const jump = button(`Frame ${anchor.world_frame} · ${formatTime(anchor.simulation_time_us)}`, async () => {
          if (revision !== version) return;
          const clicked = ++jumpSequence, before = seekRevision();
          const verified = await api(checkedLink(anchor.url));
          if (revision !== version || clicked !== jumpSequence || before !== seekRevision()) return;
          if (!matches(verified, eventId) || verified.diagnosis_sha256 !== digest || verified.world_frame !== anchor.world_frame
                || verified.simulation_time_us !== anchor.simulation_time_us || verified.route_time_us !== anchor.route_time_us) {
            throw new Error('진단 근거의 프레임 또는 출처가 일치하지 않습니다.');
          }
          checkedLink(verified.frame_url);
          if (signals[quantity]) {
            const select = get('series-signal');
            select.value = signals[quantity];
            select.dispatchEvent(new Event('change'));
          }
          await seek(verified.world_frame);
        });
        jump.dataset.evidenceFrame = String(anchor.world_frame);
        row.append(jump);
      }
      if (source.file) {
        const parts = source.file.split('/');
        const sourceUrl = source.file_scope === 'project' ? sources.case : `${base}/artifacts/${parts.map(encodeURIComponent).join('/')}`;
        const artifact = link(source.file_scope === 'project' ? `합성 입력 ${source.json_pointer}` : parts.at(-1), sourceUrl);
        artifact.title = `${source.file} · SHA-256 ${source.file_sha256}`;
        row.append(artifact);
      }
      const ids = [source.actor_id == null ? null : `Actor ${source.actor_id}`, source.prediction_id, source.control_id].filter(Boolean);
      if (ids.length) row.append(node('span', ids.join(' · ')));
      return row;
    }

    const observed = doc.observed_failure;
    const chronology = doc.diagnostic_evidence;
    const isFixture = doc.source_kind === 'cpu_contract_fixture';
    const reported = node('div');
    reported.append(node('h4', '관측된 사건'), node('p', [
      ({COLLISION_VEHICLE: '차량 충돌', MIN_SPEED_INFRACTION: '최소 속도 공식 집계'})[observed.native_type]
        ?? observed.native_type ?? observed.category,
      observed.native_actor_id == null ? null : `Actor ${observed.native_actor_id}`,
      observed.official_corroborated
        ? (isFixture ? 'CPU 봉인 안의 평가기 기록과 일치' : '같은 봉인의 공식 평가기 기록과 일치')
        : (isFixture ? '평가기 대조 미확인' : '진단 규칙에 필요한 공식 실패 근거 미확인'),
      !isFixture && observed.category == null ? '실패 분류 미확인' : null,
    ].filter(Boolean).join(' · ')));
    const occurrence = chronology.stages.find((entry) => entry.stage === 'official_occurrence')?.observation;
    for (const [label, clock] of [['발생', occurrence], ['최초 관측', chronology.official_first_seen]]) {
      reported.append(node('span', `${label} `), sourceActions(clock));
    }
    reported.append(sourceActions(observed.native_event), sourceActions(observed.official_evaluator));
    content.append(reported, node('h4', '가능 원인'), node('p',
      doc.root_cause_candidates.map((cause) => causes[cause] ?? cause).join(' · ') || '지지 판정을 받은 원인 후보 없음'));
    for (const context of doc.context.required_behavior_samples ?? []) {
      content.append(node('p', [reason(context.basis), reason(context.decision)].filter(Boolean).join(' · ')), sourceActions(context.source));
    }

    function artifacts(label, items) {
      const section = node('div');
      section.append(node('p', label));
      for (const item of items) section.append(sourceActions(item));
      if (!items.length) section.append(node('p', '기록 없음'));
      return section;
    }
    for (const finding of doc.diagnostics) {
      const rule = node('details', null, 'native-diagnostic-rule');
      const evidenceStatus = finding.evidence_status;
      rule.dataset.rule = finding.rule_id;
      rule.dataset.verdict = evidenceStatus;
      rule.open = finding.confidence_or_evidence_level === 'AMBIGUOUS';
      rule.append(node('summary', `${ruleNames[finding.rule_id] ?? finding.rule_id} · ${verdicts[evidenceStatus]}`),
        node('p', [
          causes[finding.candidate_cause],
          levels[finding.confidence_or_evidence_level],
          finding.applicable == null ? '적용 조건 미확인' : finding.applicable ? '적용 가능' : '적용 범위 밖',
          `규칙 ${finding.rule_version}`,
        ].filter(Boolean).join(' · ')),
        node('p', reason(finding.explanation.reason)));
      const span = finding.relevant_time_range;
      if (span.start || span.end) {
        rule.append(node('span', '근거 시작 '), sourceActions(span.start), node('span', '근거 종료 '), sourceActions(span.end));
      }
      const metrics = node('ul');
      for (const metric of finding.observed_metrics) {
        const item = node('li', [quantities[metric.quantity] ?? metric.quantity, valueLabel(metric.value), metric.unit,
          metric.coordinate_frame].filter(Boolean).join(' · '));
        for (const source of metric.sources) item.append(sourceActions(source, metric.quantity));
        metrics.append(item);
      }
      rule.append(node('h4', '측정값'), metrics.childElementCount ? metrics : node('p', '확인된 측정값 없음'));
      if (finding.thresholds.length) {
        const thresholds = node('ul');
        for (const threshold of finding.thresholds) thresholds.append(node('li', [
          quantities[threshold.parameter] ?? threshold.parameter, valueLabel(threshold.value), threshold.unit, threshold.basis,
        ].filter(Boolean).join(' · ')));
        rule.append(node('h4', '판정 기준'), thresholds);
      }
      rule.append(artifacts('지지 근거', finding.supporting_artifacts), node('p', '반대 근거'));
      for (const contrary of finding.contradictory_evidence) {
        rule.append(node('p', reason(contrary.observation)));
        for (const source of contrary.sources) rule.append(sourceActions(source));
      }
      if (!finding.contradictory_evidence.length) rule.append(node('p', '기록 없음'));
      const missing = finding.explanation.unavailable_or_outside_rule;
      if (missing?.length) {
        const list = node('ul');
        for (const note of missing) list.append(node('li', reason(note)));
        rule.append(node('h4', '미확인·적용 한계'), list);
      }
      content.append(rule);
    }

    const timeline = node('details'), items = node('ol');
    timeline.append(node('summary', '근거가 기록된 순서와 미확인 항목'));
    for (const stage of chronology.stages) {
      const item = node('li', [stages[stage.stage] ?? stage.stage, reason(stage.reason)].filter(Boolean).join(' · '));
      for (const source of [stage.observation].flat().filter(Boolean)) item.append(sourceActions(source));
      items.append(item);
    }
    for (const missing of Object.values(doc.context.context_missing_reasons ?? {})) items.append(node('li', reason(missing)));
    timeline.append(items);
    const originals = node('p', null, 'native-evidence-actions');
    originals.append(link(isFixture ? '원본 진단 JSON' : '진단 결과 JSON', sources.diagnosis));
    if (sources.case) originals.append(link('합성 입력 JSON', sources.case));
    const provenance = node('details');
    provenance.append(node('summary', '원본 식별 정보'), node('p', `Event ${eventId} · 규칙 세트 ${doc.rule_set_version}`),
      node('p', `입력 봉인 SHA-256 ${summary.manifest_sha256}`), node('p', `진단 SHA-256 ${digest}`), originals);
    content.append(timeline, provenance);
  }

  return async function load(eventId) {
    const version = ++revision;
    get('native-diagnosis').hidden = eventId == null;
    content.replaceChildren();
    if (eventId == null) return;
    status.textContent = '진단 근거 확인 중';
    const url = new URL(`${base}/diagnosis`, location.origin);
    url.searchParams.set('event', eventId);
    try {
      const report = await api(url.href);
      if (version !== revision) return;
      if (!matches(report, eventId)) throw new Error('진단의 Event 또는 봉인이 일치하지 않습니다.');
      if (report.state === 'available') {
        if (report.document.source_kind !== summary.source_kind) throw new Error('진단과 평가 자료의 출처가 일치하지 않습니다.');
        status.textContent = report.document.source_kind === 'cpu_contract_fixture'
          ? 'CPU 검증 진단 · 합성 근거 포함 · 공식 평가·연구 통계 제외'
          : 'CARLA 원본 기반 규칙 결과';
        render(report, version);
        return report;
      } else {
        status.textContent = '이 사건에 연결된 검증 진단이 없습니다.';
      }
    } catch (error) {
      if (version === revision) status.textContent = `진단 근거를 표시할 수 없습니다. ${error.message}`;
    }
  };
}
