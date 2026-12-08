import type { ApiEnvelope } from './v1';
import type { VirtualPersonProgress, VirtualPersonProgressCount } from './generated/openapi-v1';

export type { VirtualPersonProgress, VirtualPersonProgressCount };

export type VirtualPersonSource = 'messages' | 'documents' | 'meetings';
export type VirtualPersonTaskStatus = 'collecting' | 'analyzing' | 'ready' | 'applying' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'paused';
export type VirtualPersonOutputStatus = 'pending' | 'processing' | 'completed' | 'failed' | 'paused' | 'unavailable' | 'conflict';
export type VirtualPersonEvidenceStatus = 'current' | 'historical' | 'uncertain';

export interface VirtualPersonEvidenceClaim {
  text: string;
  source_ids: string[];
  as_of: string | null;
  status: VirtualPersonEvidenceStatus;
}

export interface VirtualPersonKnowledge {
  id: string;
  title: string;
  scope: string;
  sections: (VirtualPersonEvidenceClaim & { heading: string })[];
}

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
  persona_error: 'PERSONA_TOO_LARGE' | 'CURATION_REQUIRED' | null;
  knowledge: VirtualPersonKnowledge[];
  profile: (VirtualPersonEvidenceClaim & { kind: 'identity' | 'responsibility' | 'capability' | 'work_context' })[];
  style: { trait: string; scope: string; examples: { source_id: string; quote: string }[] }[];
  responsibilities: string[];
  capabilities: string[];
  work_topics: string[];
  facts: (VirtualPersonEvidenceClaim & { id: string; supported: boolean })[];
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
  collect_only?: boolean;
  // Counts and ratios from a collect-only dry run; never source content.
  collection_stats?: Record<string, unknown> | null;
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
  start(providerId: string, collectOnly: boolean, signal?: AbortSignal): Response<VirtualPersonTask>;
  task(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  cancel(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  retry(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  useCollected(taskId: string, providerId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  apply(taskId: string, body: VirtualPersonApply, signal?: AbortSignal): Response<VirtualPersonTask>;
}
