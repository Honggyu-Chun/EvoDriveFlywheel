const interactions = ['play', 'pause', 'seek', 'frame_select', 'mark'];

// Only an accepted review operation can commit a detached, nonoverlapping segment.
export function reviewBurden(clock = () => performance.now()) {
  let started, elapsed, counts;
  function reset() {
    started = null;
    elapsed = 0;
    counts = Object.fromEntries(interactions.map(key => [key, 0]));
  }
  function active(enabled) {
    if (enabled && started === null) started = clock();
    if (!enabled && started !== null) {
      elapsed += Math.max(0, clock() - started);
      started = null;
    }
  }
  function take() {
    active(false);
    const ms = Math.floor(elapsed);
    const measured = Number.isSafeInteger(ms) && ms <= 86_400_000 &&
      Object.values(counts).every(count => count <= 1_000_000);
    const part = measured ? { schema: 'phase6-independent-review-burden/v1', foreground_ms: ms, interactions: counts } : null;
    reset();
    return part;
  }
  const record = (key) => { counts[key]++; };
  reset();
  return { reset, active, take, record };
}
