const MAX_TIMELINE = 4096;

export async function readNativeTimeline(api, timeline, videoId) {
  const result = [], url = new URL(timeline);
  url.searchParams.set('compact', '1');
  url.searchParams.set('limit', '100');
  for (let offset = 0; ; offset = result.length) {
    url.searchParams.set('offset', String(offset));
    const page = await api(url.href);
    if (page.video_id !== videoId || page.offset !== offset || page.total > MAX_TIMELINE
        || !page.frames.length && offset < page.total) throw new Error('영상 프레임 목록을 확인할 수 없습니다.');
    result.push(...page.frames.map((row) => {
      const [part, full] = row.pts_time_base.split('/').map(Number);
      return {...row, pts_us: Math.round(row.pts * part * 1e6 / full)};
    }));
    if (result.length >= page.total) return result;
  }
}
