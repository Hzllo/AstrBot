import { isAxiosError } from "axios";
import type { ApiEnvelope } from "@/api/v1";

export function memoryData<T>(response: { data: ApiEnvelope<T> }): T {
  if (response.data.status !== "ok")
    throw new Error(response.data.message || "");
  return response.data.data;
}

export function memoryError(error: unknown, fallback: string): string {
  if (isAxiosError(error)) return error.response?.data?.message || fallback;
  return error instanceof Error ? error.message || fallback : fallback;
}

export function createMemoryRequest() {
  let active: AbortController | undefined;
  return {
    start() {
      active?.abort();
      active = new AbortController();
      return active.signal;
    },
    current(signal: AbortSignal) {
      return active?.signal === signal && !signal.aborted;
    },
    cancel() {
      active?.abort();
    },
  };
}

export function appendMemoryPage<T extends { uri: string }>(
  current: T[],
  next: T[],
): T[] {
  return Array.from(
    new Map([...current, ...next].map((item) => [item.uri, item])).values(),
  );
}

/** Entries published by the team-memory compiler; listed and changed only through data. */
export const TEAM_MEMORY_ROOT = "viking://resources/team";

export function isTeamMemory(uri: string) {
  return uri === TEAM_MEMORY_ROOT || uri.startsWith(`${TEAM_MEMORY_ROOT}/`);
}

/**
 * Team-list failures that need a TMS sign-in rather than a new Dashboard session:
 * "relogin" when the TMS sign-in is missing or expired, "required" for a local session.
 */
export function teamMemorySignIn(error: unknown): "relogin" | "required" | undefined {
  if (!isAxiosError(error)) return undefined;
  const code = error.response?.data?.data?.code;
  if (code === "TEAM_MEMORY_TMS_RELOGIN") return "relogin";
  if (code === "TEAM_MEMORY_TMS_REQUIRED") return "required";
  return undefined;
}

/** Display-only: data still checks the AI-config permission on every withdrawal. */
export function canWithdrawTeamEntry(
  item: { entry_id?: string; revision?: number | null; state?: string },
  canWithdraw: boolean,
): boolean {
  return (
    canWithdraw &&
    item.state === "PUBLISHED" &&
    Boolean(item.entry_id) &&
    Number.isInteger(item.revision)
  );
}

/** Withdrawal failures the team list handles in place beyond showing the message. */
export function teamWithdrawFailure(
  error: unknown,
): "conflict" | "gone" | undefined {
  if (!isAxiosError(error)) return undefined;
  const code = error.response?.data?.data?.code;
  if (code === "TEAM_MEMORY_VERSION_CONFLICT") return "conflict";
  if (code === "TEAM_MEMORY_NOT_FOUND") return "gone";
  return undefined;
}

/**
 * Class of the team list alerts. Light surfaces get on-surface text and icons,
 * decided from the theme's dark flag rather than a theme class name.
 */
export function memoryAlertClass(dark: boolean): string {
  return dark ? "mb-4" : "mb-4 memory-alert--light";
}

/** Display prefixes for the visible roots and the top level, as [original URI, label]. */
export function memoryRoots(
  userRoot: string | null | undefined,
  t: (key: string) => string,
): [string, string][] {
  const roots: [string, string][] = [
    [TEAM_MEMORY_ROOT, t("roots.team")],
    ["viking://resources", t("roots.shared")],
    ["viking://", t("roots.all")],
  ];
  if (userRoot)
    roots.unshift(
      [`${userRoot}/memories`, t("roots.memories")],
      [`${userRoot}/resources`, t("roots.resources")],
      [`${userRoot}/sessions`, t("roots.sessions")],
    );
  return roots;
}

function swapPrefix(value: string, pairs: [string, string][]) {
  // The top level "viking://" maps only as a whole, never as a prefix.
  for (const [from, to] of pairs)
    if (
      value === from ||
      (!from.endsWith("/") && !to.endsWith("/") && value.startsWith(`${from}/`))
    )
      return to + value.slice(from.length);
  return value;
}

/** Shows a URI under its root label; unknown prefixes stay as they are. */
export function displayMemoryPath(uri: string, roots: [string, string][]) {
  return swapPrefix(uri, roots);
}

/** Turns a label path back into its URI; the backend still validates the result. */
export function memoryPathUri(path: string, roots: [string, string][]) {
  return swapPrefix(
    path,
    roots.map(([uri, label]) => [label, uri]),
  );
}
