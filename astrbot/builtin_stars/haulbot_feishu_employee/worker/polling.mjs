// Transplanted from James/AIPRO; see source.json.
export function messageTime(message) {
  const raw = String(message?.create_time || "");
  if (/^\d{13}$/.test(raw)) return Number(raw);
  const normalized = /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(raw)
    ? `${raw.replace(" ", "T")}:00+08:00`
    : raw;
  const timestamp = Date.parse(normalized);
  return Number.isFinite(timestamp) ? timestamp : 0;
}

export function comparePollingItems(left, right) {
  const leftOwnerActivity = left?.owner_activity === true ? 1 : 0;
  const rightOwnerActivity = right?.owner_activity === true ? 1 : 0;
  if (leftOwnerActivity !== rightOwnerActivity)
    return rightOwnerActivity - leftOwnerActivity;
  return (
    messageTime(left) - messageTime(right) ||
    String(left?.message_position || "").localeCompare(
      String(right?.message_position || ""),
    ) ||
    String(left?.message_id || "").localeCompare(
      String(right?.message_id || ""),
    )
  );
}

export function toLarkSearchIso(date) {
  const shifted = new Date(date.getTime() + 8 * 60 * 60 * 1000);
  return `${shifted.toISOString().slice(0, 19)}+08:00`;
}

export function pollFailureDelayMs(
  error,
  failures,
  { baseIntervalMs = 5_000, random = Math.random } = {},
) {
  const detail = [
    String(error?.message || error || ""),
    String(error?.stderr || "").slice(-4_000),
  ]
    .join(" ")
    .toLowerCase();
  const rateLimited = /too many request|rate.?limit|http\s*429|\b429\b|\b99991400\b/.test(
    detail,
  );
  const baseDelay = rateLimited
    ? Math.min(
        5 * 60_000,
        60_000 * 2 ** Math.max(0, Math.min(3, Number(failures) - 1)),
      )
    : Math.max(
        Math.max(1_000, Number(baseIntervalMs) || 5_000),
        1_000 * 2 ** Math.min(Math.max(1, Number(failures) || 1), 9),
      );
  const jitterWindow = rateLimited
    ? 10_000
    : Math.min(30_000, Math.floor(baseDelay * 0.2));
  const jitter = Math.floor(
    Math.max(0, Math.min(1, Number(random()) || 0)) * jitterWindow,
  );
  return Math.min(5 * 60_000, baseDelay + jitter);
}
