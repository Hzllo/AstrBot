import type { ApiEnvelope } from './v1';
import type { VirtualPersonProgress, VirtualPersonProgressCount, VirtualPersonTaskResult } from './generated/openapi-v1';

export type { VirtualPersonProgress, VirtualPersonProgressCount };

export type VirtualPersonSource = 'messages' | 'documents' | 'meetings';
export type VirtualPersonTaskStatus = 'collecting' | 'analyzing' | 'ready' | 'applying' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'paused';
export type VirtualPersonOutputStatus = 'pending' | 'processing' | 'completed' | 'failed' | 'paused' | 'unavailable' | 'conflict' | 'empty';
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
  category: string;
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
  persona_error: 'NO_PERSONA_EVIDENCE' | 'PERSONA_TOO_LONG' | 'PERSONA_GENERATION_FAILED' | 'CURATION_REQUIRED' | null;
  knowledge: VirtualPersonKnowledge[];
  categories: string[];
  profile: VirtualPersonEvidenceClaim[];
  work_topics: string[];
  facts: (VirtualPersonEvidenceClaim & { id: string; supported: boolean; kind?: 'memory' | 'relation' })[];
  examples: { text: string; source_id: string }[];
  evidence: { source_id: string; title: string; url: string | null; created_at: string | null; excerpt: string }[];
}

export type VirtualPersonCollectionRange = '1m' | '3m' | '6m' | '1y';

export interface VirtualPersonTask {
  id: string;
  status: VirtualPersonTaskStatus;
  stage: string;
  provider_id: string | null;
  provider_name: string | null;
  provider_available: boolean;
  account_name: string;
  created_at: string;
  updated_at: string;
  counts: Record<VirtualPersonSource, VirtualPersonCounts>;
  progress: VirtualPersonProgress;
  issues: { source: string; code: string; count: number }[];
  draft: VirtualPersonDraft | null;
  review: { persona_prompt: string; memory_fact_ids: string[]; apply_to_employee: boolean } | null;
  outputs: Record<'persona' | 'knowledge_base' | 'memory', VirtualPersonOutput>;
  missing_outputs?: VirtualPersonTaskResult['missing_outputs'];
  can_apply: boolean;
  can_retry: boolean;
  can_use_collected: boolean;
  use_collected: boolean;
  apply_to_employee?: boolean;
  collection_range?: VirtualPersonCollectionRange;
  // Frozen collection window; null for tasks created before it existed.
  window: { start: string; end: string; documents_outside_window: number; documents_undated: number } | null;
  employee_profiles?: string[];
}

export interface VirtualPersonStatus {
  account: { authorized: boolean; name: string | null };
  providers: { id: string; name: string; model: string }[];
  memory: { state: 'ready' | 'no_identity' | 'unreachable' };
  task: VirtualPersonTask | null;
}

export interface VirtualPersonApply {
  persona_prompt?: string;
  memory_fact_ids?: string[];
  expected_revision?: string;
  apply_to_employee?: boolean;
}

type Response<T> = Promise<{ data: ApiEnvelope<T> }>;

export interface VirtualPersonApi {
  status(signal?: AbortSignal): Response<VirtualPersonStatus>;
  start(providerId: string | null, collectionRange: VirtualPersonCollectionRange, signal?: AbortSignal, missingOnly?: boolean): Response<VirtualPersonTask>;
  task(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  cancel(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  retry(taskId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  useCollected(taskId: string, providerId: string, signal?: AbortSignal): Response<VirtualPersonTask>;
  apply(taskId: string, body: VirtualPersonApply, signal?: AbortSignal): Response<VirtualPersonTask>;
}
