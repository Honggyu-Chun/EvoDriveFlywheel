import { presentedVideoFrame } from './research.js';
import { readNativeTimeline } from './native-media.js';

const reasonText = {
  infrastructure_or_telemetry_missing: '인프라 오류 또는 원본 계측 미기록',
  same_attempt: '현재 재생과 동일한 Attempt',
  different_source: '평가 자료 출처 불일치',
  primary_incomplete: '현재 주행의 종료 결과 미확인',
  route_or_xml_unmatched: 'Route, Town 또는 원본 경로 XML 불일치',
  run_conditions_unmatched: '평가 계획, 모델 또는 실행 조건 불일치',
  normal_result_unverified: '정상 완주를 뒷받침하는 평가 결과 미확인',
  official_infraction_inventory_missing: '공식 평가 결과에 위반 목록 미기록',
  official_infraction_inventory_incomplete: '공식 위반 목록의 필수 항목 12개 중 일부 미기록',
  official_infraction_inventory_malformed: '공식 위반 목록 형식 불일치',
  official_infraction_count_missing: '공식 평가 결과에 위반 총수 미기록',
  official_infraction_count_malformed: '공식 위반 총수가 0 이상의 정수가 아님',
  official_infraction_count_mismatch: '공식 위반 총수와 목록의 건수 불일치',
  reference_contains_official_infraction: '공식 평가 결과에 위반 기록 있음',
  normal_telemetry_unverified: '공식 결과와 원본 계측 대조 미확인',
  risk_evidence_unverified: '실패·위험 탐지 기록의 수집 범위 미확인',
  weather_unmatched: '날씨 조건 일치 여부 미확인',
  reference_contains_failure_or_risk: '비교 Attempt에 실패 또는 위험 신호 기록 있음',
  complete_reference_video_missing: '완전한 비교 영상과 원본 PTS 미확인',
};
const title = (row) => row.source_kind === 'cpu_contract_fixture' ? 'CPU 검증 자료' : 'CARLA 평가';
const identity = (row) => [row.evaluation_run_id, row.attempt_id, row.manifest_sha256];
const equalScope = (row, scope) => identity(row).every((value, index) => value === scope[index]);

export function nativeComparison({base, scope, summary, api, get, guard, formatTime}) {
  const player = get('comparison-player'), chooser = get('comparison-select'), frameChooser = get('comparison-frame');
  const status = get('comparison-status');
  let revision = 0, frameRevision = 0, reference = null, frames = [], pending = null, requested = null, current = null;
  get('native-comparison').hidden = false;
  get('comparison-primary-source').textContent = `${title(summary)} · Route ${summary.route_id} · Run ${scope[0]} · Attempt ${scope[1]} · 봉인 ${scope[2]}`;
  const clock = (observation, pts) => `World Frame ${observation.world_frame} · 시뮬레이션 ${formatTime(observation.simulation_time_us)} · 주행 ${formatTime(observation.route_time_us)} · PTS ${formatTime(pts)}`;

  function checked(url, prefix) {
    const parsed = new URL(url, location.origin);
    if (parsed.origin !== location.origin || !parsed.pathname.startsWith(`${prefix}/`))
      throw new Error('비교 근거의 봉인이 일치하지 않습니다.');
    return parsed.href;
  }

  function clearReference() {
    reference = current = pending = requested = null;
    frames = [];
    player.pause();
    player.removeAttribute('src');
    player.load();
    get('comparison-reference').hidden = true;
    get('comparison-reference-clock').textContent = '';
    get('comparison-reference-control').textContent = '';
    frameChooser.replaceChildren();
  }

  async function frameAt(row) {
    if (!reference || current === row.world_frame) return;
    current = row.world_frame;
    const version = ++frameRevision;
    frameChooser.value = String(row.world_frame);
    get('comparison-reference-clock').textContent = `World Frame ${row.world_frame} 불러오는 중`;
    get('comparison-reference-control').textContent = '';
    try {
      const detail = await api(`${reference.base}/frames/${row.world_frame}`);
      if (version !== frameRevision) return;
      const { observation } = detail;
      if (detail.manifest_sha256 !== reference.sha || observation.world_frame !== row.world_frame
          || observation.simulation_time_us !== row.simulation_time_us || observation.route_time_us !== row.route_time_us)
        throw new Error('비교 영상과 원본 관측이 일치하지 않습니다.');
      get('comparison-reference-clock').textContent = `${clock(observation, row.pts_us)} · ${observation.observation_id}`;
      const predictions = detail.applied_prediction_references.map((item) => item.prediction_id);
      const controls = detail.controls.filter((item) => item.record_kind === 'applied').map((item) => item.control_id);
      get('comparison-reference-control').textContent = `실제 적용 예측 ${predictions.join(', ') || '기록 없음'} · 실제 적용 Control ${controls.join(', ') || '기록 없음'}`;
    } catch (error) {
      if (version !== frameRevision) return;
      current = null;
      throw error;
    }
  }

  async function seek(row) {
    player.pause();
    requested = row.pts_us;
    if (player.readyState && player.currentSrc === player.src) player.currentTime = requested / 1e6;
    else pending = requested;
    await frameAt(row);
  }

  async function select(row) {
    const version = ++revision;
    frameRevision++;
    clearReference();
    if (!row) {
      status.textContent = '비교 Attempt를 선택하세요.';
      return;
    }
    const [run, attempt, sha] = identity(row);
    const refBase = `/api/pilot/${[run, attempt, sha].map(encodeURIComponent).join('/')}`;
    const query = new URLSearchParams({reference_run: run, reference_attempt: attempt, reference_sha: sha});
    status.textContent = '비교 근거 확인 중';
    try {
      const report = await api(`${base}/comparison?${query}`);
      if (version !== revision) return;
      if (!equalScope(report.primary, scope) || !equalScope(report.reference, [run, attempt, sha]))
        throw new Error('현재 주행 또는 비교 Attempt의 봉인이 일치하지 않습니다.');
      if (!report.evidence) {
        status.textContent = `비교 근거 미확인 · ${reasonText[report.reason] ?? report.reason}`;
        return;
      }
      const evidence = report.evidence;
      const [listing, mapped] = await Promise.all([
        api(`${refBase}/videos?limit=100`),
        readNativeTimeline(api, checked(evidence.timeline_url, refBase), evidence.video_id),
      ]);
      if (version !== revision) return;
      const item = listing.videos.find((media) => media.video_id === evidence.video_id);
      if (!item || item.artifact !== evidence.artifact || !mapped.length
          || mapped[0].world_frame !== evidence.first_frame.world_frame
          || mapped[0].simulation_time_us !== evidence.first_frame.simulation_time_us
          || mapped[0].route_time_us !== evidence.first_frame.route_time_us)
        throw new Error('비교 영상의 PTS 원본이 일치하지 않습니다.');
      get('comparison-outcome').href = checked(evidence.outcome_url, refBase);
      get('comparison-manifest').href = checked(evidence.manifest_url, refBase);
      get('comparison-original').href = checked(evidence.original_url, refBase);
      get('comparison-reference-source').textContent = `${title(row)} · Route ${row.route_id} · Run ${run} · Attempt ${attempt} · 봉인 ${sha} · 원본 영상 SHA-256 ${evidence.video_sha256}`;
      status.textContent = [
        report.state === 'synthetic_reference' ? '합성 정상 비교 · 기술 검증 전용' : '정상 완주 근거 확인',
        evidence.official_status, evidence.model, `Traffic Seed ${evidence.traffic_seed ?? '미기록'}`,
        evidence.weather_id != null ? `날씨 ${evidence.weather_id}` : null,
        item.browser_url ? null : '호환 파생 영상 없음',
      ].filter(Boolean).join(' · ');
      reference = {base: refBase, sha};
      frames = mapped;
      frameChooser.replaceChildren(...frames.map((frame) =>
        new Option(`${formatTime(frame.pts_us)} · Frame ${frame.world_frame}`, String(frame.world_frame))));
      get('comparison-reference').hidden = false;
      player.src = checked(item.browser_url ?? item.url, refBase);
      await seek(frames[0]);
    } catch (error) {
      if (version !== revision) return;
      clearReference();
      throw error;
    }
  }

  const candidates = [];
  const setChoices = (more) => {
    chooser.replaceChildren(new Option('비교 Attempt 선택', ''), ...candidates.map((row, index) =>
      new Option(`Route ${row.route_id} · ${title(row)} · ${row.attempt_id} · 봉인 ${row.manifest_sha256.slice(0, 10)}${row.reason ? ' · 근거 미확인' : ''}`, String(index))));
    if (more) chooser.add(new Option('비교 Attempt 더 불러오기', 'more'));
  };
  async function loadChoices() {
    const page = await api(`${base}/comparison?limit=25&offset=${candidates.length}`);
    if (!equalScope(page.primary, scope) || page.offset !== candidates.length)
      throw new Error('비교 목록의 출처가 일치하지 않습니다.');
    candidates.push(...page.candidates);
    setChoices(candidates.length < page.total);
    status.textContent = candidates.length ? '비교 Attempt를 선택하세요.' : '조회 가능한 비교 Attempt가 없습니다.';
  }
  chooser.onchange = guard(async () => {
    const value = chooser.value;
    if (value !== 'more') return select(value === '' ? null : candidates[Number(value)]);
    chooser.disabled = true;
    try {
      await select(null);
      await loadChoices();
    } finally {
      chooser.disabled = false;
    }
  }, 'comparison-status');
  frameChooser.onchange = guard(() => {
    const row = frames.find((item) => item.world_frame === Number(frameChooser.value));
    if (row) return seek(row);
  }, 'comparison-status');
  player.addEventListener('loadedmetadata', () => {
    if (pending != null && player.currentSrc === player.src) {
      player.currentTime = pending / 1e6;
      pending = null;
    }
  });
  for (const event of ['play', 'pointerdown', 'keydown']) player.addEventListener(event, () => { requested = null; });
  function presented(time) {
    if (!reference || pending != null || player.seeking || player.currentSrc !== player.src) return;
    const row = presentedVideoFrame(frames, time);
    if (row && (!player.paused || requested == null || requested === row.pts_us))
      guard(() => frameAt(row), 'comparison-status')();
  }
  if (player.requestVideoFrameCallback) {
    const observe = (_, metadata) => {
      presented(metadata.mediaTime);
      player.requestVideoFrameCallback(observe);
    };
    player.requestVideoFrameCallback(observe);
  } else {
    for (const event of ['seeked', 'timeupdate']) player.addEventListener(event, () => presented(player.currentTime));
  }
  player.addEventListener('error', () => {
    if (reference) status.textContent += ' · 브라우저에서 이 영상을 열 수 없습니다.';
  });
  status.textContent = '비교 목록 불러오는 중';
  guard(loadChoices, 'comparison-status')();

  return {setPrimary(observation, row) { get('comparison-primary-clock').textContent = clock(observation, row?.pts_us); }};
}
