import type { ApiEnvelope } from './v1';
import type { VirtualPersonProgress, VirtualPersonProgressCount } from './generated/openapi-v1';

export type { VirtualPersonProgress, VirtualPersonProgressCount };

export type VirtualPersonSource = 'messages' | 'documents' | 'meetings';
export type VirtualPersonTaskStatus = 'collecting' | 'analyzing' | 'ready' | 'applying' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'paused';
export type VirtualPersonOutputStatus = 'pending' | 'processing' | 'completed' | 'failed' | 'unavailable' | 'conflict';

export interface VirtualPersonCounts {
  discovered: number;
  fetched: number;
  skipped: number;
  failed: number;
}

export interface VirtualPersonOutput {
  status: VirtualPersonOutputStatus;
  id: string | null;
  completed: number;
  failed: number;
  error: string | null;
}

export interface VirtualPersonDraft {
  revision: string;
  persona_prompt: string;
  responsibilities: string[];
  capabilities: string[];
  work_topics: string[];
  facts: { id: string; text: string; source_ids: string[]; supported: boolean }[];
  examples: { text: string; source_id: string }[];
  evidence: { source_id: string; title: string; url: string | null; created_at: string | null; excerpt: string }[];
}

export interface VirtualPersonTask {
  id: string;
  status: VirtualPersonTaskStatus;
  stage: string;
  provider_id: string | null;
  account_name: string;
  created_at: string;
  updated_at: string;
  counts: Record<VirtualPersonSource, VirtualPersonCounts>;
  progress: VirtualPersonProgress;
  issues: { source: string; code: string; count: number }[];
  draft: VirtualPersonDraft | null;
  review: { persona_prompt: string; memory_fact_ids: string[] } | null;
  outputs: Record<'persona' | 'knowledge_base' | 'memory', VirtualPersonOutput>;
  can_apply: boolean;
  can_retry: boolean;
  can_use_collected: boolean;
  use_collected: boolean;
}

export interface VirtualPersonStatus {
  account: { authorized: boolean; name: string | null };
  providers: { id: string; name: string; model: string }[];
  memory: { enabled: boolean; state: string; shared: true };
  task: VirtualPersonTask | null;
}

export interface VirtualPersonApply {
  persona_prompt?: string;
  memory_fact_ids?: string[];
  expected_revision?: string;
}

type Response<T> = Promise<{ data: ApiEnvelope<T> }>;

export interface VirtualPersonApi {
  status(signal?: AbortSignal): Response<VirtualPersonStatus>;
  start(providerId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  task(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  cancel(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  retry(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  useCollected(taskId: string, providerId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  apply(taskId: string, body: VirtualPersonApply, signal?: AbortSignal): Response<VirtualPersonTask>;
}
