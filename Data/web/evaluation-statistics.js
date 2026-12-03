const names = { SUCCESS: '성공', FAILURE: '실패', EXECUTION_ERROR: '실행 오류',
  COLLISION_VEHICLE: '차량 충돌', YIELD_TO_EMERGENCY_VEHICLE: '긴급차 양보 위반',
  exact_type: '정확 유형', same_official_ability: '같은 평가 능력', road_geometry_only: '도로 구조만 유사',
  ego_maneuver_context: 'Ego 기동 유형', moving_actor_context: '이동 Actor 맥락', actor_maneuver_context: 'Actor 기동 유형' };
const unknown = { valid_ego_exposure: '유효 Ego 노출·시나리오 실패율', lead_training_eligible: 'LEAD 학습 적격',
  independent_reference_performance: '독립 검수 기준 탐지 성능' };
const format = new Intl.NumberFormat('ko-KR', { maximumFractionDigits: 2 });
function text(tag, value) {
  const result = document.createElement(tag);
  result.textContent = value;
  return result;
}
function table(headers, rows) {
  const view = document.createElement('table');
  const row = view.createTHead().insertRow();
  for (const name of headers) {
    const header = text('th', name);
    header.scope = 'col';
    row.append(header);
  }
  const body = view.createTBody();
  for (const values of rows) {
    const item = body.insertRow();
    for (const value of values) {
      const cell = item.insertCell();
      if (value instanceof HTMLElement) cell.append(value);
      else cell.textContent = value ?? 'NA';
    }
  }
  const wrap = document.createElement('div');
  wrap.className = 'evaluation-batch-table';
  wrap.append(view);
  return wrap;
}

const comparisonLabels = { event_reference_time_us: '공통 사건 시각', distance_range_m: '공통 거리 범위 (m)',
  speed_range_mps: '공통 속도 범위 (m/s)', scene_id: 'Scene', encounter_id: 'Encounter',
  official_train_split: '공식 학습 Split', dev10_nonoverlap: 'Dev10·홀드아웃 중복 여부' };

function leadReference(item) {
  const view = document.createElement('details');
  const reference = item.reference;
  view.className = 'lead-reference';
  view.append(text('summary', reference?.log_id ?? '참조 Log 없음'), text('p', item.support));
  if (reference) {
    view.append(text('p', reference.town + ' · 동일 논리 Log의 두 View'));
    const sources = document.createElement('ul');
    for (const sensor of reference.views) {
      const inspected = sensor.metadata_status === 'verified_archived_observations';
      const row = text('li', sensor.view + (inspected ? ' · 보관 메타데이터 및 관측 확인' : ' · 공식 목록 확인'));
      row.append(text('p', sensor.path));
      if (inspected) {
        row.append(text('p', '확인 파일 · ' + sensor.files.map((file) => file.stream + '.arrow').join(', ')),
          text('p', '관측 시각 · ' + sensor.observations.map((sample) => format.format(sample.observation_time_us) + ' µs').join(', ') +
            ' · ' + sensor.observations[0].clock));
      }
      sources.append(row);
    }
    view.append(sources);
  }
  const limits = document.createElement('ul');
  for (const [key, label] of Object.entries(comparisonLabels)) {
    limits.append(text('li', label + ' · NA · ' + item.comparison.missing_reasons[key]));
  }
  view.append(limits);
  return view;
}

export async function openActualStatistics(api, box) {
  const data = await api('/api/evaluation-statistics');
  const counts = data.route_counts;
  box.replaceChildren(text('h2', '최초 Dev10 기술통계'),
    text('p', '최초 시도 ' + data.route_total + '건 · 유효 ' + (counts.SUCCESS + counts.FAILURE) + '건 · 성공 ' + counts.SUCCESS +
      '건 · 실패 ' + counts.FAILURE + '건 · 실행 오류 ' + counts.EXECUTION_ERROR + '건'),
    text('p', Object.entries(data.failure_counts).map(([kind, count]) => names[kind] + ' ' + count + '건').join(' · ')));
  const bins = data.ego_speed_bin_edges_mps.map((edge, index, edges) =>
    index < edges.length - 1 ? edge + ' 이상 ~ ' + edges[index + 1] + ' 미만' : edge + ' 이상');
  box.append(text('h3', 'Route별 Ego 중위 속도 분포'),
    text('p', '같은 시각의 CARLA 월드 속도만 사용했습니다. 유효 Route마다 중위 속도 한 값을 집계하고 실행 오류는 제외합니다.'),
    table(['판정', 'Route 수', '평균 (m/s)', '중위 값 (m/s)', 'IQR (m/s)', ...bins],
      Object.entries(data.route_median_speed).map(([key, values]) =>
        [names[key], values.n, format.format(values.mean), format.format(values.median), format.format(values.iqr), ...values.hist])),
    text('h3', '예정 시나리오 × 실제 Weather ID × 공식 Route 결과'),
    table(['예정 시나리오', 'Weather ID', '성공', '실패', '실행 오류', '시나리오 실패율'],
      data.scenario_weather.map((row) => [row.scenario, row.weather_id, row.SUCCESS ?? 0, row.FAILURE ?? 0, row.EXECUTION_ERROR ?? 0, 'NA'])),
    text('p', 'Level C 원본 ' + format.format(data.activation.world_frames) + ' 프레임 · 활성 관측 ' +
      format.format(data.activation.active_world_frames) + ' 프레임 · 공식 사건 연결 ' +
      format.format(data.activation.event_link_rows) + '행. 활성 관측은 유효 노출의 분모로 쓰지 않습니다.'),
    text('h3', 'Route별 결과와 근거 기록'),
    text('p', '계측·영상 근거 정상 ' + (data.evidence_counts.complete ?? 0) + '건 · 일부 또는 결측 ' +
      (data.evidence_counts.partial ?? 0) + '건'),
    table(['Route', '공식 결과', 'Driving Score', '관측 Frame', '속도 결측 Frame', '근거'],
      data.routes.map((row) => [row.route, names[row.verdict], row.score?.score_composed, row.frames, row.speed_missing,
        row.evidence_partial ? '일부 또는 결측' : '수집 완료'])),
    text('h3', '두 공식 실패의 LEAD 대체 검색'),
    text('p', '숫자는 고정 LEAD 목록의 가용 논리 로그입니다. 두 뷰는 한 로그로 셉니다. 정확 유형 가용 0은 확인한 고정 목록의 결과입니다.'),
    text('p', 'LEAD 목록 리비전 · ' + data.candidates[0].dataset_revision),
    table(['실패 Route', '후보 유형', '검색 근거', '같은 Town', '모든 Town', '실제 유사 노출', '학습 적격', '근거 한계', '참조 Log와 확인 범위'],
      data.candidates.map((item) => [item.route, item.type, names[item.stage], item.town_logs, item.all_town_logs,
        item.exposure, item.training_eligible, item.limitation, leadReference(item)])),
    text('h3', '미산출 항목'));
  for (const [name, item] of Object.entries(data.unknown)) box.append(text('p', unknown[name] + ' · NA · ' + item.reason));
  box.hidden = false;
}
