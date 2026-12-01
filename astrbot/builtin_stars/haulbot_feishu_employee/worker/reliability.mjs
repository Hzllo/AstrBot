// Transplanted from James/AIPRO; see source.json.
export function planPollWindow(
  cursorMs,
  nowMs,
  { overlapMs, maxCatchupMs, maxWindowMs },
) {
  const safeCursor = Number.isFinite(cursorMs)
    ? Math.min(cursorMs, nowMs)
    : nowMs;
  const effectiveCursor = Math.max(safeCursor, nowMs - maxCatchupMs);
  const startMs = effectiveCursor - overlapMs;
  return {
    startMs,
    endMs: Math.min(nowMs, startMs + maxWindowMs),
  };
}
