import { presentedVideoFrame } from './research.js';
import { nativeTimeseries } from './native-timeseries.js';
import { nativeDiagnostics } from './native-diagnostics.js';
import { nativeComparison } from './native-comparison.js';
import { nativePlanning } from './native-planning.js';
import { nativeJudgments } from './native-judgments.js';
import { readNativeTimeline } from './native-media.js';

const videoTitles = {
  route_overview_video: '전체 주행 · 6카메라 모자이크',
  event_clip_video: '전방 이벤트 클립',
  full_reference_video: '전체 전방 영상 (Full Reference)',
};
const cameras = [
  ['rgb_1', '전방 좌'], ['rgb_2', '전방 정면'], ['rgb_3', '전방 우'],
  ['rgb_6', '후방 좌'], ['rgb_5', '후방 정면'], ['rgb_4', '후방 우'],
];
const stateNames = {
  complete: '기록 완료', available: '기록 있음', partial: '일부 근거만 있음',
  not_requested: '수집 미요청', missing_error: '수집 오류로 미생성', no_records: '기록 없음',
};
const reasonNames = {
  blank_missing_camera_tiles: '누락 카메라 타일 포함', one_or_more_partial_clips: '일부 사건 범위만 확보',
  camera_coverage_incomplete: '일부 카메라 미기록', pre_window_incomplete: '사건 이전 구간 일부 미기록',
  post_window_incomplete: '사건 이후 구간 일부 미기록', route_ended_before_post_window: '후속 구간 전에 주행 종료',
  mode_has_no_media: '실행 설정에서 영상 수집을 요청하지 않음',
  no_linked_clip: '같은 사건과 Actor에 연결된 클립 없음',
  risk_lifecycle_inconsistent: '위험 신호의 상태 순서가 일치하지 않아 시점과 근거를 확인할 수 없습니다.',
  adapter_reported_partial_or_incomplete: '기록 일부만 확보',
};
const eventNames = {
  COLLISION_VEHICLE: '차량 충돌', COLLISION_PEDESTRIAN: '보행자 충돌', COLLISION_STATIC: '장애물 충돌',
  VEHICLE_BLOCKED: '주행 정체', ROUTE_DEVIATION: '경로 이탈', ROUTE_TIMEOUT: '경로 시간 초과',
};
const timeoutEvent = (id, row) => id === 'off:route_timeout_node' || row?.event_type === 'ROUTE_TIMEOUT'
  || row?.source?.kind === 'bench2drive_route_timeout_node';
const label = (state) => stateNames[state] ?? (state ? state : '상태 미기록');
const reasons = (values) => (values ?? []).map((value) => reasonNames[value] ?? value).join(' · ');
const sameGroup = (left, right) => left && right && ['event_id', 'group', 'actor_id', 'part'].every((key) => left[key] === right[key]);
const sameAnchor = (left, right) => left == null && right == null || left != null && right != null
  && ['world_frame', 'simulation_time_us', 'route_time_us'].every((key) => left[key] === right[key]);
const noEventVideo = '이 이벤트에 연결된 영상이 없습니다. 원본 관측과 물리량을 표시합니다.';

export async function openNativeReview({ base, scope, api, get, guard, button, formatTime, draw, focus }) {
  const summary = await api(base);
  if (summary.manifest_sha256 !== scope[2] || summary.evaluation_run_id !== scope[0] || summary.attempt_id !== scope[1])
    throw new Error('평가 Run, Attempt 또는 봉인이 일치하지 않습니다.');
  const terminalEvent = summary.telemetry?.terminal_event_without_observation;
  const infra = summary.execution_state === 'infrastructure_error' && summary.telemetry?.state === 'missing_error';
  const player = get('player');
  let videos = [], events = [], frames = [], video, selected, currentFrame = null, packs = [];
  let videoVersion = 0, frameVersion = 0, eventVersion = 0, packVersion = 0, seekVersion = 0;
  let pendingUs = null, requestedUs = null, followsVideo = true;
  let loadedFrame = null, frameRequest = null;
  let intent = -1, navigationVersion = 0, navigationPending = false, comparison;

  function checkedLink(url) {
    if (!url) return null;
    const route = new URL(url, location.origin);
    if (route.origin !== location.origin || !route.pathname.startsWith(`${base}/`)) throw new Error('근거 링크의 봉인이 일치하지 않습니다.');
    return route.href;
  }
  function setLink(id, url) {
    const target = get(id), href = checkedLink(url);
    target.hidden = href == null;
    if (href) target.href = href;
    else target.removeAttribute('href');
  }
  function sourceLinks() {
    return Object.entries(summary.core_artifacts ?? summary.artifacts ?? {}).filter(([, spec]) =>
      ['sim_seal_manifest', 'run_manifest', 'attempt_manifest', 'evaluator_disposition', 'official_evaluator_json'].includes(spec.role)
    ).map(([name, spec]) => {
      const item = document.createElement('a');
      item.textContent = name;
      item.href = checkedLink(spec.url);
      return item;
    });
  }

  get('run-summary').textContent = `Route ${summary.route_id} · ${summary.evaluation_set ?? '평가 세트 미기록'} · ${summary.model?.name ?? '모델 미기록'}`;
  get('native-notice').hidden = false;
  get('native-notice').textContent = summary.source_kind === 'cpu_contract_fixture'
    ? 'CPU 검증 자료 · 공식 점수·연구 통계·Expert 승인 제외'
    : summary.diagnosis_review_scope === 'native_diagnosis_technical'
      ? '기술 검증용 판단 저장 · 연구자 기록 제외'
      : summary.diagnosis_review_scope ? '독립 판독을 완료한 주행의 진단 검수' : '평가 자료 · 근거 조회 전용';
  get('fixture-notice').hidden = true;
  const judgments = nativeJudgments({api, get, guard, checkedLink, seek, reload: () => selected && selectEvent(selected)});
  if (summary.diagnosis_review_scope) {
    for (const id of ['dashboard-link', 'catalog-link', 'failure-queue-link']) get(id).hidden = true;
  }
  get('event-heading').textContent = infra ? '실행 실패와 수집 상태' : '이벤트와 원본 근거';
  get('artifacts').replaceChildren(...sourceLinks());
  get('review-state').textContent = [
    `공식 결과 ${label(summary.official?.state === 'present' ? 'available' : summary.official?.state)}`,
    `계측 ${label(summary.telemetry?.state)}`,
    `영상 근거 ${label(summary.evidence?.state)}`,
    summary.evidence?.clip_media ? `이벤트 클립 ${label(summary.evidence.clip_media)}${summary.evidence.clip_media === 'no_records'
      && summary.evidence.detections === 0 ? ' (Trigger 0건)' : ''}` : null,
  ].join(' · ');
  get('event-source').textContent = JSON.stringify({
    manifest_sha256: summary.manifest_sha256, outcome: summary.outcome, telemetry: summary.telemetry,
    evidence: summary.evidence, video_tiers: summary.video_tiers, reported_failure: summary.reported_failure,
  }, null, 2);
  const syncSeries = nativeTimeseries({base, scope, api, get, button, formatTime, draw, seek});
  const loadDiagnosis = nativeDiagnostics({base, summary, api, get, button, checkedLink, formatTime, seek,
    seekRevision: () => seekVersion});
  get('metrics').hidden = true;
  get('path-layout').hidden = true;
  const planning = nativePlanning({base, scope, api, get, formatTime, checkedLink});
  await planning.load();
  if (infra) {
    get('event-time').textContent = '인프라 오류';
    get('diagnosis').textContent = [
      summary.reported_failure?.reason, summary.reported_failure?.timeout_seconds != null ? `${summary.reported_failure.timeout_seconds}초` : null,
      summary.reported_failure?.component, summary.outcome?.reason,
    ].filter(Boolean).join(' · ');
    get('video-state').textContent = `영상 ${label(summary.evidence?.state)}. 시각과 적용 제어 기록이 없습니다.`;
    for (const id of ['events', 'player', 'video-actions', 'frame-choice', 'frame-record', 'path-layout']) get(id).hidden = true;
    await syncSeries(null);
    return;
  }

  get('control-state').hidden = false;
  comparison = summary.diagnosis_review_scope ? {setPrimary() {}} : nativeComparison({base, scope, summary, api, get, guard, formatTime});

  function paintTiles(row) {
    const missing = row?.capture?.missing_tiles;
    const status = get('media-loss');
    status.hidden = !missing?.length;
    status.textContent = missing?.length ? `누락 타일 ${missing.map((id) => `${cameras.find(([key]) => key === id)?.[1] ?? id} (${id})`).join(', ')}` : '';
  }
  async function showFrame(world, row = null) {
    currentFrame = world;
    get('frame-select').value = String(world);
    if (row) paintTiles(row);
    if (loadedFrame?.observation.world_frame === world) comparison.setPrimary(loadedFrame.observation, row);
    const series = guard(() => syncSeries(world, seriesEvent(selected)))();
    if (frameRequest === world || frameRequest == null && loadedFrame?.observation.world_frame === world) {
      await series;
      return;
    }
    const version = ++frameVersion;
    loadedFrame = null;
    frameRequest = world;
    get('frame-state').textContent = `World Frame ${world} 불러오는 중`;
    for (const id of ['prediction-state', 'control-state', 'frame-source']) get(id).textContent = '';
    planning.clear(world);
    try {
      const path = `${base}/frames/${world}`;
      const detail = await api(`${path}?planning=1`).catch((error) => {
        if (![409, 413].includes(error.status)) throw error;
        return api(path);
      });
      if (version !== frameVersion) return;
      if (detail.manifest_sha256 !== scope[2] || detail.observation.world_frame !== world)
        throw new Error('프레임 출처가 일치하지 않습니다.');
      loadedFrame = detail;
      const { observation, controls, predictions, applied_prediction_references: used } = detail;
      comparison.setPrimary(observation, row);
      get('frame-state').textContent = `World Frame ${world} · 시뮬레이션 ${formatTime(observation.simulation_time_us)} · ${observation.observation_id ?? '관측 누락'}`;
      get('prediction-state').textContent = `실제 적용 예측 ${used.map((row) => row.prediction_id).join(', ') || '기록 없음'} / 현재 생성 예측 ${predictions.map((row) => row.prediction_id).join(', ') || '기록 없음'}`;
      const applied = controls.filter((row) => row.record_kind === 'applied');
      get('control-state').textContent = `실제 적용 Control ${applied.map((row) => row.control_id).join(', ') || '기록 없음'}`;
      const {planning: projection, ...original} = detail;
      get('frame-source').textContent = JSON.stringify(original, null, 2);
      planning.show(detail, projection);
    } catch (error) {
      if (version === frameVersion) throw error;
    } finally {
      if (version === frameVersion) frameRequest = null;
    }
    await series;
  }

  function updateEventControls() {
    const status = get('event-navigation-state');
    status.hidden = intent < 0;
    if (intent >= 0) {
      const edge = events.length === 1 ? ' · 이벤트 1건'
        : intent === 0 ? ' · 첫 이벤트' : intent === events.length - 1 ? ' · 마지막 이벤트' : '';
      status.textContent = `이벤트 ${intent + 1}/${events.length}${edge}${navigationPending ? ' · 불러오는 중' : ''}`;
    }
    get('previous-event').disabled = intent <= 0;
    get('next-event').disabled = intent < 0 || intent >= events.length - 1;
    get('seek-event').disabled = navigationPending || eventFrame(selected) == null;
    const nav = selected?.navigation;
    const occurred = nav ? nav.occurred && sameAnchor(nav.event_anchor, nav.occurred) : selected?.official?.occurred_simulation_time_us != null;
    get('seek-event').textContent = occurred ? '발생 시점' : '관측 시점';
    get('play-clip').disabled = navigationPending || !videos.some((item) => selected && item.video_id === selected.video_id);
  }

  async function seek(world) {
    seekVersion++;
    player.pause();
    const row = frames.find((item) => item.world_frame === world);
    followsVideo = Boolean(row);
    requestedUs = row?.pts_us ?? null;
    pendingUs = null;
    if (row) {
      if (player.readyState && player.currentSrc === player.src) player.currentTime = row.pts_us / 1e6;
      else pendingUs = row.pts_us;
      get('video-state').textContent = `영상 위치 ${formatTime(row.pts_us)} · World Frame ${world}`;
    } else {
      paintTiles(null);
      get('video-state').textContent = video
        ? '선택 영상에 해당 World Frame의 PTS가 없습니다. 원본 관측을 표시합니다.'
        : videos.length ? noEventVideo : '이 봉인에 영상이 없습니다. 원본 관측과 물리량을 표시합니다.';
    }
    await showFrame(world, row);
  }

  async function selectVideo(item, preferred = currentFrame) {
    const version = ++videoVersion;
    const seekAtSelection = seekVersion;
    video = item;
    frames = [];
    paintTiles(null);
    pendingUs = requestedUs = null;
    followsVideo = false;
    player.pause();
    player.removeAttribute('src');
    player.load();
    player.hidden = !item;
    get('video-select').value = item?.video_id ?? '';
    setLink('source-video', item?.url);
    get('frame-select').replaceChildren();
    if (!item) {
      get('video-choice').querySelector('label').removeAttribute('title');
      get('video-select').removeAttribute('aria-description');
      get('video-disposition').textContent = '';
      get('video-state').textContent = noEventVideo;
      const page = await syncSeries(preferred);
      if (version === videoVersion) setObservationChoices(page?.samples ?? []);
      return;
    }
    frameVersion++;
    loadedFrame = frameRequest = null;
    for (const id of ['frame-state', 'prediction-state', 'control-state', 'metrics', 'frame-source']) get(id).textContent = '';
    planning.clear(preferred);
    const status = [label(item.metadata.state), reasons(item.metadata.reasons ?? item.metadata.partial_reasons)].filter(Boolean).join(' · ');
    get('video-state').textContent = `프레임 연결 불러오는 중 · ${status}`;
    const mapped = await readNativeTimeline(api, checkedLink(item.timeline_url), item.video_id);
    if (version !== videoVersion) return;
    frames = mapped;
    get('frame-select').replaceChildren(...frames.map((row) =>
      new Option(`${formatTime(row.pts_us)} · Frame ${row.world_frame}`, String(row.world_frame))));
    get('frame-choice').hidden = !frames.length;
    player.src = checkedLink(item.browser_url ?? item.url);
    get('video-actions').hidden = false;
    get('video-choice').querySelector('label').title = status;
    get('video-select').setAttribute('aria-description', status);
    get('video-disposition').textContent = status + (item.browser_url ? '' : ' · 호환 파생 영상 없음');
    updateEventControls();
    if (navigationPending && seekVersion !== seekAtSelection) return;
    if (seekVersion !== seekAtSelection && currentFrame != null) {
      await seek(currentFrame);
    } else {
      const first = frames.find((row) => row.world_frame === preferred) ?? frames[0];
      if (first) await seek(first.world_frame);
    }
  }

  function setObservationChoices(samples) {
    get('frame-select').replaceChildren(...samples.map((item) =>
      new Option(`${formatTime(item.simulation_time_us)} · Frame ${item.world_frame}`, String(item.world_frame))));
    get('frame-select').value = currentFrame == null ? '' : String(currentFrame);
    get('frame-choice').hidden = !samples.length;
  }

  function eventFrame(event) {
    if (terminalEvent && event?.event_id === terminalEvent.event_id) return terminalEvent.occurred_world_frame;
    if (event?.navigation) return event.navigation.event_anchor?.world_frame ?? null;
    if (event?.official?.occurred_simulation_time_us != null) return event.official.occurred_world_frame;
    if (event?.official?.first_seen_simulation_time_us != null) return event.official.first_seen_world_frame;
    const signal = event?.first_signal?.source;
    return signal?.simulation_time_us != null ? signal.world_frame : null;
  }
  function eventName(event) {
    const type = event.official?.event_type ?? event.signal?.event_type ?? event.navigation?.failure_type;
    return eventNames[type] ?? (type === 'risk_warning' ? '위험 후보' : type) ?? '위험 후보';
  }
  function eventTime(event) {
    const official = event.official, signal = event.first_signal?.source;
    if (terminalEvent && event.event_id === terminalEvent.event_id && official)
      return `발생 ${formatTime(official.occurred_simulation_time_us)} · 종료 집계 ${formatTime(official.first_seen_simulation_time_us)} (Frame ${terminalEvent.first_seen_world_frame} · 주행 관측 없음)`;
    if (event.navigation?.group === 'official')
      return `발생 ${formatTime(event.navigation.occurred?.simulation_time_us)} · 최초 관측 ${formatTime(event.navigation.first_seen?.simulation_time_us)}`;
    if (event.navigation) return `신호 관측 ${formatTime(event.navigation.event_anchor?.simulation_time_us)}`;
    return official ? `발생 ${formatTime(official.occurred_simulation_time_us)} · 최초 관측 ${formatTime(official.first_seen_simulation_time_us)}`
      : `신호 관측 ${formatTime(signal?.simulation_time_us)}`;
  }

  async function showPack(item) {
    const version = ++packVersion;
    setLink('raw-pack', null);
    get('camera-images').replaceChildren();
    get('pack-state').textContent = `Frame ${item.world_frame} 상세 팩 불러오는 중`;
    const detail = await api(checkedLink(item.url));
    if (version !== packVersion) return;
    if (detail.world_frame !== item.world_frame || detail.sha256 !== item.sha256) throw new Error('카메라 팩 출처가 일치하지 않습니다.');
    get('pack-select').value = item.url;
    setLink('raw-pack', detail.archive_url);
    const { capture } = detail;
    get('pack-state').textContent = [`Frame ${detail.world_frame}`,
      reasons(item.partial_reasons), capture.missing_cameras?.length ? `누락 ${capture.missing_cameras.join(', ')}` : null,
      `적용 예측 ${capture.applied_control?.prediction_id ?? '기록 없음'} · 적용 Control ${capture.applied_control?.control_id ?? '기록 없음'}`,
      `현재 생성 예측 ${capture.generated_prediction_id ?? '기록 없음'}`,
    ].filter(Boolean).join(' · ');
    get('camera-images').replaceChildren(...cameras.map(([id, position]) => {
      const card = document.createElement('figure'), name = document.createElement('figcaption');
      const camera = capture.cameras?.[id];
      name.textContent = `${position} · ${id}`;
      card.append(name);
      if (camera?.image_url) {
        const image = document.createElement('img');
        image.alt = `${position} Frame ${detail.world_frame}`;
        image.src = checkedLink(camera.image_url);
        card.append(image);
      } else {
        const absent = document.createElement('span');
        absent.textContent = camera?.state === 'missing' ? '관측 누락' : '상세 JPEG 없음';
        if (camera?.reason) absent.title = camera.reason;
        card.append(absent);
      }
      return card;
    }));
  }

  const seriesEvent = (event) => event?.scopedSeries === false ? null : event?.event_id;

  async function navigationEvents() {
    const result = [];
    do {
      const args = new URLSearchParams({run: scope[0], attempt: scope[1], sha: scope[2], limit: 100, offset: result.length});
      const page = await api(`/api/failure-queue/attempt?${args}`);
      if (page.evaluation_run_id !== scope[0] || page.attempt_id !== scope[1] || page.manifest_sha256 !== scope[2]
          || page.offset !== result.length || (!page.groups.length && result.length < page.total))
        throw new Error('같은 Attempt의 이벤트 목록을 확인할 수 없습니다.');
      result.push(...page.groups);
      if (result.length >= page.total) return result;
    } while (true);
  }

  async function verifiedEvent(entry) {
    const nav = entry.navigation;
    if (!nav) return entry;
    const verify = new URL(nav.verify_url, location.origin);
    if (verify.origin !== location.origin || verify.pathname !== '/api/failure-queue/replay'
        || ['run', 'attempt', 'sha'].some((key, index) => verify.searchParams.get(key) !== scope[index]))
      throw new Error('이벤트 링크 출처가 일치하지 않습니다.');
    const verified = await api(verify.href);
    if (verified.manifest_sha256 !== scope[2] || !sameGroup(verified, nav) || !sameAnchor(verified.event_anchor, nav.event_anchor))
      throw new Error('이벤트, Actor 또는 실제 관측 시점이 일치하지 않습니다.');
    const raw = (await api(`${base}/events?${new URLSearchParams({event: nav.event_id})}`)).events[0];
    if (raw?.event_id !== nav.event_id) throw new Error('봉인에 연결된 원본 이벤트가 없습니다.');
    const isTimeout = nav.failure_type === 'ROUTE_TIMEOUT';
    const mediaId = isTimeout ? nav.evidence?.video_id : raw.video_id;
    const media = videos.find((item) => item.video_id === mediaId && item.metadata.actor_id === nav.actor_id);
    const cameraClips = !isTimeout || nav.evidence?.camera_clip_ids?.length ? raw.camera_clips_url : null;
    const signals = isTimeout && !nav.route_timeout?.detection ? {signal: null, first_signal: null} : {};
    return {...entry, ...raw, ...signals, event_id: nav.event_id, navigation: nav, scopedSeries: verified.scoped_series,
      queueWarning: nav.group === 'warning', official: nav.group === 'official' ? raw?.official : null,
      video_id: verified.scoped_series ? media?.video_id : null, camera_clips_url: verified.scoped_series ? cameraClips : null};
  }

  async function navigate(index, jump = true, focusedAnchor = null) {
    const entry = events[index];
    if (!entry) return;
    const previous = events.findIndex((event) => event === selected || sameGroup(event.navigation, selected?.navigation));
    const version = ++navigationVersion;
    intent = index;
    navigationPending = true;
    eventVersion++;
    judgments.clear();
    packVersion++;
    frameVersion++;
    frameRequest = null;
    if (jump) {
      seekVersion++;
      followsVideo = false;
      player.pause();
    }
    updateEventControls();
    try {
      const event = await verifiedEvent(entry);
      if (version !== navigationVersion) return;
      events[index] = event;
      const target = focusedAnchor?.world_frame ?? (jump ? eventFrame(event) : null);
      if ((video?.event_id && video.video_id !== event.video_id) || (!video && event.video_id)) {
        const replacement = videos.find((item) => item.role === 'route_overview_video')
          ?? videos.find((item) => item.role === 'full_reference_video')
          ?? videos.find((item) => item.video_id === event.video_id);
        await selectVideo(replacement, target ?? currentFrame);
      }
      if (version !== navigationVersion) return;
      if (jump && target == null && video)
        get('video-state').textContent = '이 이벤트에 연결된 실제 관측 시점이 없습니다. 현재 영상 위치를 유지합니다.';
      await selectEvent(event, target);
    } catch (error) {
      if (version !== navigationVersion) return;
      intent = previous;
      throw error;
    } finally {
      if (version === navigationVersion) {
        navigationPending = false;
        updateEventControls();
      }
    }
  }

  async function selectEvent(event, target) {
    if (!event) return;
    const version = ++eventVersion;
    packVersion++;
    selected = event;
    judgments.clear();
    packs = [];
    get('camera-evidence').hidden = true;
    get('camera-images').replaceChildren();
    const actor = event.navigation?.actor_id;
    get('event-time').textContent = `${eventName(event)} · ${eventTime(event)}${actor == null ? '' : ` · Actor ${actor}`}`;
    const window = get('event-window'), nav = event.navigation;
    window.hidden = !nav;
    if (nav) {
      const evidence = nav.evidence ?? {};
      window.textContent = [
        nav.start || nav.end ? `이벤트 구간 ${formatTime(nav.start?.simulation_time_us)}–${formatTime(nav.end?.simulation_time_us)}` : '이벤트 구간 미기록',
        label(evidence.status?.toLowerCase()), reasons(evidence.reason?.split(' · ')),
        ...(evidence.media_windows ?? []).map((span) => `영상 요청 ${formatTime(span.requested_start_route_time_us)}–${formatTime(span.requested_end_route_time_us_exclusive)} · 확보 ${formatTime(span.start_route_time_us)}–${formatTime(span.end_route_time_us)} (주행 시각)`),
      ].filter(Boolean).join(' · ');
    }
    get('event-source').textContent = JSON.stringify({ event, manifest_sha256: scope[2] }, null, 2);
    [...get('events').children].forEach((element, index) => element.setAttribute('aria-current', String(events[index] === event)));
    updateEventControls();
    const world = eventFrame(event);
    const [diagnostic] = await Promise.all([loadDiagnosis(event.queueWarning ? null : event.event_id),
      target != null ? seek(target) : syncSeries(currentFrame, seriesEvent(event))]);
    if (version !== eventVersion) return;
    await judgments.show(diagnostic);
    if (version !== eventVersion || !event.camera_clips_url) return;
    const detail = await api(checkedLink(event.camera_clips_url));
    if (version !== eventVersion) return;
    packs = detail.camera_clips.filter((clip) => !nav || (clip.event_id === nav.event_id && clip.actor_id === nav.actor_id
      && (nav.failure_type !== 'ROUTE_TIMEOUT' || nav.evidence?.camera_clip_ids?.includes(clip.clip_id))))
      .flatMap((clip) => clip.packs.map((pack) => ({...pack, partial_reasons: clip.partial_reasons})));
    if (!packs.length) return;
    setLink('calibration', detail.calibration?.url);
    get('camera-evidence').hidden = false;
    get('pack-select').replaceChildren(...packs.map((pack) => new Option(`Frame ${pack.world_frame}`, pack.url)));
    await showPack(packs.find((pack) => pack.world_frame === (world ?? currentFrame)) ?? packs[0]);
  }

  get('video-select').onchange = guard(() => selectVideo(videos.find((item) => item.video_id === get('video-select').value)));
  get('frame-select').onchange = guard(() => seek(Number(get('frame-select').value)));
  get('pack-select').onchange = guard(async () => {
    const pack = packs.find((item) => item.url === get('pack-select').value);
    if (!pack) return;
    await Promise.all([seek(pack.world_frame), showPack(pack)]);
  });
  get('previous-event').onclick = guard(() => navigate(intent - 1));
  get('next-event').onclick = guard(() => navigate(intent + 1));
  get('seek-event').onclick = guard(() => navigate(intent));
  get('play-clip').onclick = guard(async () => {
    const eventVideo = videos.find((item) => item.video_id === selected?.video_id);
    if (!eventVideo) return;
    const revision = navigationVersion;
    await selectVideo(eventVideo, null);
    if (navigationVersion === revision && eventVideo === video) await player.play();
  });
  get('speed').onchange = () => { player.playbackRate = Number(get('speed').value); };

  function showPresented(time) {
    if (!followsVideo || pendingUs != null || player.seeking || player.currentSrc !== player.src || !frames.length) return;
    const row = presentedVideoFrame(frames, time);
    if (!row || (player.paused && requestedUs != null && row.pts_us !== requestedUs)) return;
    get('video-state').textContent = `표시 PTS ${formatTime(row.pts_us)} · World Frame ${row.world_frame}`;
    if (row.world_frame === currentFrame && (loadedFrame || frameRequest != null)) paintTiles(row);
    else guard(() => showFrame(row.world_frame, row))();
  }
  player.addEventListener('loadedmetadata', () => {
    player.playbackRate = Number(get('speed').value);
    if (pendingUs != null && player.currentSrc === player.src) {
      const time = pendingUs / 1e6;
      pendingUs = null;
      player.currentTime = time;
    }
  });
  for (const event of ['play', 'pointerdown', 'keydown']) player.addEventListener(event, () => {
    followsVideo = true;
    requestedUs = null;
  });
  player.addEventListener('error', () => {
    if (video?.video_id) get('video-state').textContent = '브라우저 영상 오류. 원본 MKV와 원본 프레임에 접근할 수 있습니다.';
  });
  if (player.requestVideoFrameCallback) {
    const observe = (_at, metadata) => {
      showPresented(metadata.mediaTime);
      player.requestVideoFrameCallback(observe);
    };
    player.requestVideoFrameCallback(observe);
  } else {
    for (const event of ['seeked', 'timeupdate']) player.addEventListener(event, () => showPresented(player.currentTime));
  }

  const [videoListing, eventListing, navigation] = await Promise.all([
    api(`${base}/videos?limit=100`), api(`${base}/events?limit=100`), navigationEvents(),
  ]);
  const timeoutVideos = new Set(navigation.filter((nav) => nav.failure_type === 'ROUTE_TIMEOUT').map((nav) => nav.evidence?.video_id));
  videos = videoListing.videos.filter((item) => !timeoutEvent(item.event_id, item.metadata?.signal) || timeoutVideos.has(item.video_id));
  const knownEvents = new Map(eventListing.events.map((event) => [event.event_id, event]));
  events = navigation.length ? navigation.map((nav) => ({...knownEvents.get(nav.event_id), event_id: nav.event_id, navigation: nav}))
    : eventListing.events.filter((event) => !timeoutEvent(event.event_id, event.official) && !timeoutEvent(null, event.signal));
  const focused = focus ? events.findIndex((event) => event.navigation ? sameGroup(event.navigation, focus) : event.event_id === focus.event_id) : -1;
  if (focus && focused < 0) throw new Error('검수 사건을 찾을 수 없습니다.');
  get('events').replaceChildren(...events.map((event, index) => {
    const termination = terminalEvent?.event_id === event.event_id ? ' · 종료 집계' : '';
    const element = button(`${eventName(event)} · ${eventTime(event).split(' · ')[0]}${termination}`, () => navigate(index));
    element.dataset.eventId = event.event_id;
    return element;
  }));
  get('video-choice').hidden = player.hidden = !videos.length;
  get('video-select').replaceChildren(...videos.map((item, index) => {
    const incident = item.event_id && events.find((event) => item.event_id === event.event_id);
    const suffix = incident ? ` · ${eventName(incident)}` : item.event_id ? ` · ${index + 1}` : '';
    return new Option(`${videoTitles[item.role] ?? item.role}${suffix}`, item.video_id);
  }));
  get('frame-choice').hidden = true;
  if (videos.length) await selectVideo(videos.find((item) => item.role === 'route_overview_video') ?? videos[0], null);
  else {
    get('video-state').textContent = `영상 ${label(summary.evidence?.state)} · ${reasons([summary.evidence?.reason].filter(Boolean))}`;
    const page = await syncSeries(null);
    const samples = page?.samples ?? [];
    setObservationChoices(samples);
    if (samples.length) await showFrame(samples[0].world_frame);
  }
  if (events.length) await navigate(focused < 0 ? 0 : focused, false, focus?.anchor);
  else get('event-time').textContent = '기록된 이벤트가 없습니다.';
  updateEventControls();
}
