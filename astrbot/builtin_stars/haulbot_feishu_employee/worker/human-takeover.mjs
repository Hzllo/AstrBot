// Transplanted from James/AIPRO; see source.json.
export const MINIMUM_TAKEOVER_MS = 5 * 60_000;
const OWNER_COMMAND_REASON = "owner_command";

function normalizeControlText(text) {
  return String(text || "")
    .trim()
    .replace(/[\s\u00a0]+/g, "")
    .replace(/[。！!？?，,；;]+$/g, "");
}

export function matchHumanTakeoverCommand(text) {
  const normalized = normalizeControlText(text);
  if (
    /^(数字人请退场|数字人停止|数字人先不要你了|暂停接管|暂停回复|我来回复)$/.test(
      normalized,
    )
  ) {
    return "pause";
  }
  if (/^(恢复接管|恢复回复|你来回复)$/.test(normalized)) return "resume";
  return null;
}

export function humanTakeoverStatus(value, nowMs = Date.now()) {
  if (value === true) {
    return {
      active: true,
      pausedUntilMs: Number.POSITIVE_INFINITY,
      remainingMs: Number.POSITIVE_INFINITY,
    };
  }
  const pausedUntilMs = Number(value?.pausedUntilMs || 0);
  const active =
    Number.isFinite(pausedUntilMs) && pausedUntilMs > Number(nowMs);
  return {
    active,
    pausedUntilMs,
    remainingMs: active ? pausedUntilMs - Number(nowMs) : 0,
  };
}

export function activateHumanTakeover(
  previous,
  {
    nowMs = Date.now(),
    sourceMessageId = "",
    minimumMs = MINIMUM_TAKEOVER_MS,
    reason = "owner_human_takeover",
  } = {},
) {
  const startedAtMs = Number(nowMs);
  const durationMs = Math.max(
    MINIMUM_TAKEOVER_MS,
    Number(minimumMs) || MINIMUM_TAKEOVER_MS,
  );
  const previousUntilMs = Number(previous?.pausedUntilMs || 0);
  // An owner's spoken message never downgrades an active command pause into a replaying one.
  const keepCommand =
    previous?.reason === OWNER_COMMAND_REASON &&
    humanTakeoverStatus(previous, startedAtMs).active;
  return {
    pausedAtMs: startedAtMs,
    pausedUntilMs: Math.max(previousUntilMs, startedAtMs + durationMs),
    sourceMessageId: String(sourceMessageId || ""),
    reason: keepCommand
      ? OWNER_COMMAND_REASON
      : String(reason || "owner_human_takeover"),
  };
}

// Only the automatic pause from the owner's own message answers its held mentions afterwards.
export function takeoverReplaysHeldMessages(value) {
  return value?.reason === "owner_human_takeover";
}

export function requestHumanTakeoverResume(value, nowMs = Date.now()) {
  const status = humanTakeoverStatus(value, nowMs);
  if (status.active)
    return { resumed: false, state: value, remainingMs: status.remainingMs };
  return { resumed: true, state: null, remainingMs: 0 };
}

export function evaluateHumanTakeover({
  current = null,
  text = "",
  authenticatedOwner = false,
  nowMs = Date.now(),
  sourceMessageId = "",
} = {}) {
  const command = authenticatedOwner ? matchHumanTakeoverCommand(text) : null;
  if (command === "pause") {
    const state = activateHumanTakeover(current, {
      nowMs,
      sourceMessageId,
      reason: OWNER_COMMAND_REASON,
    });
    return { command, handled: true, suppressed: true, state, resumed: false };
  }
  if (command === "resume") {
    const result = requestHumanTakeoverResume(current, nowMs);
    return {
      command,
      handled: true,
      suppressed: !result.resumed,
      state: result.state,
      resumed: result.resumed,
    };
  }
  return {
    command: null,
    handled: false,
    suppressed: humanTakeoverStatus(current, nowMs).active,
    state: current,
    resumed: false,
  };
}
