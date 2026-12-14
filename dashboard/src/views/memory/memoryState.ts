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
