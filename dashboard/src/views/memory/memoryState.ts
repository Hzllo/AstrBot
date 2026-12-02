import { isAxiosError } from "axios";
import type { ApiEnvelope, MemoryStats } from "@/api/v1";

export function memoryData<T>(response: { data: ApiEnvelope<T> }): T {
  if (response.data.status !== "ok")
    throw new Error(response.data.message || "");
  return response.data.data;
}

export function memoryError(error: unknown, fallback: string): string {
  if (isAxiosError(error)) return error.response?.data?.message || fallback;
  return error instanceof Error ? error.message || fallback : fallback;
}

export function parseMemoryObject(value: string): Record<string, unknown> {
  const parsed: unknown = JSON.parse(value);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
    throw new Error("object");
  return parsed as Record<string, unknown>;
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

export function memoryActivityCells(activity: MemoryStats["activity"]) {
  const start = Date.parse(`${activity.start_date}T00:00:00Z`);
  const end = Date.parse(`${activity.end_date}T00:00:00Z`);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start)
    return [];
  const counts = new Map(activity.items.map((day) => [day.date, day.count]));
  const days: { date: string; count: number | null }[] = [];
  for (let date = start; date <= end; date += 86400000) {
    const key = new Date(date).toISOString().slice(0, 10);
    days.push({ date: key, count: counts.get(key) ?? null });
  }
  return days;
}
