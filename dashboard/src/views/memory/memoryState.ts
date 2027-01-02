import { isAxiosError } from "axios";
import { getAuthSession } from "@/api/http";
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

export function createMemoryRequest(session = getAuthSession()) {
  let active: AbortController | undefined;
  return {
    start() {
      active?.abort();
      active = new AbortController();
      if (session !== getAuthSession()) active.abort();
      return active.signal;
    },
    current(signal: AbortSignal) {
      return (
        session === getAuthSession() &&
        active?.signal === signal &&
        !signal.aborted
      );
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

/**
 * Class of memory alerts. Light surfaces get on-surface text and icons,
 * decided from the theme's dark flag rather than a theme class name.
 */
export function memoryAlertClass(dark: boolean): string {
  return dark ? "mb-4" : "mb-4 memory-alert--light";
}

const directoryKeys = ["memories", "resources", "shared"] as const;
type Directory = (typeof directoryKeys)[number];
export type FileTab = Directory | "search";

export function memoryDirectories(userRoot?: string | null) {
  return {
    memories: userRoot ? `${userRoot}/memories` : "",
    resources: userRoot ? `${userRoot}/resources` : "",
    shared: "viking://resources",
  };
}

export function directoryTab(uri: string, userRoot?: string | null) {
  const dirs = memoryDirectories(userRoot);
  return directoryKeys.find(key =>
    dirs[key] && (uri === dirs[key] || uri.startsWith(dirs[key] + "/")),
  );
}

export function canDeleteMemoryFile(tab: FileTab, uri: string, userRoot?: string | null) {
  if (tab !== "memories" && tab !== "resources") return false;
  const root = memoryDirectories(userRoot)[tab];
  return !!root && uri.startsWith(root + "/");
}

/** Display prefixes for the visible roots and the top level, as [original URI, label]. */
export function memoryRoots(
  userRoot: string | null | undefined,
  t: (key: string) => string,
): [string, string][] {
  const dirs = memoryDirectories(userRoot);
  const roots: [string, string][] = [
    [dirs.shared, t("roots.shared")],
    ["viking://", t("roots.all")],
  ];
  if (userRoot)
    roots.unshift(
      [dirs.memories, t("roots.memories")],
      [dirs.resources, t("roots.resources")],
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
