import { reactive } from 'vue';
import { isAxiosError } from 'axios';
import type { VirtualPersonApi, VirtualPersonCollectionRange, VirtualPersonStatus, VirtualPersonTask } from '@/api/virtualPerson';

export const VIRTUAL_PERSON_RANGES: VirtualPersonCollectionRange[] = ['1m', '3m', '6m', '1y'];
const configuredRange = String(import.meta.env.VITE_HAULBOT_VIRTUAL_PERSON_COLLECTION_RANGE || '').trim() as VirtualPersonCollectionRange;
export const DEFAULT_VIRTUAL_PERSON_RANGE = VIRTUAL_PERSON_RANGES.includes(configuredRange) ? configuredRange : '3m';

type Action = 'start' | 'cancel' | 'retry' | 'apply' | 'useCollected';

function safeErrorCode(error: unknown) {
  const code = isAxiosError<{ data?: { code?: unknown } }>(error) ? error.response?.data?.data?.code : undefined;
  return typeof code === 'string' && /^[A-Z_]{1,64}$/.test(code) ? code : '';
}

export function virtualPersonRunning(task: VirtualPersonTask | null) {
  return Boolean(task && (['collecting', 'analyzing', 'applying'].includes(task.status) || task.stage === 'waiting_employee' || task.use_collected && task.status === 'ready'));
}

// Count characters by code point, as the server limits the persona.
export function virtualPersonCharacters(text: string | null | undefined) {
  return [...(text || '')].length;
}

export function virtualPersonCanApply(task: VirtualPersonTask | null, providerId: string) {
  if (!task?.can_apply || task.review !== null || virtualPersonRunning(task)) return false;
  return virtualPersonCanRestartDraft(task) || Boolean(task.status === 'ready' && task.draft && task.provider_id === providerId);
}

export function virtualPersonCanRetry(task: VirtualPersonTask | null) {
  return Boolean(task?.can_retry && task.provider_available && !virtualPersonRunning(task));
}

export function virtualPersonCanRestartDraft(task: VirtualPersonTask | null) {
  return Boolean(task?.status === 'ready' && task.draft && task.review === null && task.provider_available === false);
}

export function virtualPersonProviderLabel(provider: VirtualPersonStatus['providers'][number]) {
  return provider.name === provider.model ? provider.name : `${provider.name} · ${provider.model}`;
}

export function virtualPersonCanSkipPersona(task: VirtualPersonTask | null) {
  return Boolean(task?.draft && (!task.draft.persona_prompt.trim() || task.draft.persona_error));
}

export function virtualPersonHasOutputs(task: VirtualPersonTask | null) {
  return Boolean(task && (task.status === 'applying' || Object.values(task.outputs).some(output => output.status !== 'pending')));
}

export function virtualPersonEvidenceUrl(value: string | null) {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    if (['https:', 'http:'].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch {
    return undefined;
  }
}

export function createVirtualPersonState(api: VirtualPersonApi) {
  const state = reactive({
    data: null as VirtualPersonStatus | null,
    task: null as VirtualPersonTask | null,
    selectedProviderId: '',
    selectedCollectionRange: DEFAULT_VIRTUAL_PERSON_RANGE,
    applyToEmployee: true,
    personaPrompt: '',
    memoryFactIds: [] as string[],
    draftRevision: '',
    reviewOpen: false,
    loading: false,
    busy: '' as Action | '',
    error: '',
    errorCode: '',
  });
  let disposed = false;
  let read: AbortController | undefined;
  let mutation: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let taskPolls = 0;

  function beginRead() {
    clearTimeout(timer);
    read?.abort();
    read = new AbortController();
    return read;
  }

  function current(request: AbortController) {
    return !disposed && read === request && !request.signal.aborted;
  }

  function acceptTask(task: VirtualPersonTask | null) {
    const revision = task?.draft?.revision || '';
    if (task?.review) {
      state.draftRevision = revision;
      state.personaPrompt = task.review.persona_prompt;
      state.memoryFactIds = [...task.review.memory_fact_ids];
      state.applyToEmployee = task.review.apply_to_employee;
    } else if (task?.id !== state.task?.id || revision !== state.draftRevision) {
      state.draftRevision = revision;
      state.personaPrompt = task?.draft?.persona_prompt || '';
      state.memoryFactIds = task?.draft?.facts.filter(fact => fact.supported).map(fact => fact.id) || [];
    }
    // Show a task's saved employee choice once; later polls keep the owner's edits.
    if (task && !task.review && task.id !== state.task?.id && typeof task.apply_to_employee === 'boolean') state.applyToEmployee = task.apply_to_employee;
    state.task = task;
    if (state.data) state.data.task = task;
  }

  function schedulePoll() {
    clearTimeout(timer);
    if (!disposed) timer = setTimeout(poll, virtualPersonRunning(state.task) ? 2000 : 10000);
  }

  async function poll() {
    if (disposed || state.busy) return;
    // Preparation can change after login, including while a task is running.
    if (!state.task || !virtualPersonRunning(state.task) || ++taskPolls >= 5) return loadStatus(false);
    const taskId = state.task.id;
    const request = beginRead();
    try {
      const response = await api.task(taskId, request.signal);
      if (!current(request)) return;
      if (response.data.status !== 'ok') throw new Error('load');
      state.error = '';
      state.errorCode = '';
      acceptTask(response.data.data);
    } catch (error) {
      if (current(request)) {
        state.error = 'load';
        state.errorCode = safeErrorCode(error);
      }
    } finally {
      if (current(request)) schedulePoll();
    }
  }

  async function loadStatus(showLoading: boolean) {
    if (disposed || state.busy) return;
    const request = beginRead();
    state.loading = showLoading;
    state.error = '';
    state.errorCode = '';
    try {
      const response = await api.status(request.signal);
      if (!current(request)) return;
      if (response.data.status !== 'ok') throw new Error('load');
      const initial = state.data === null;
      state.data = response.data.data;
      acceptTask(state.data.task);
      // Re-initializing keeps the range the last run used.
      if (initial && state.task?.collection_range) state.selectedCollectionRange = state.task.collection_range;
      if (state.data.providers.length === 1) {
        state.selectedProviderId = state.data.providers[0].id;
      } else if (initial) {
        const providerId = state.task ? state.task.provider_id : state.data.providers[0]?.id;
        state.selectedProviderId = state.data.providers.find(provider => provider.id === providerId)?.id || '';
      } else if (!state.data.providers.some(provider => provider.id === state.selectedProviderId)) {
        state.selectedProviderId = '';
      }
    } catch (error) {
      if (current(request)) {
        state.error = 'load';
        state.errorCode = safeErrorCode(error);
      }
    } finally {
      if (current(request)) {
        state.loading = false;
        taskPolls = 0;
        schedulePoll();
      }
    }
  }

  async function perform(action: Action, request: (signal: AbortSignal) => Promise<Awaited<ReturnType<VirtualPersonApi['task']>> | null>) {
    if (state.busy || disposed) return;
    clearTimeout(timer);
    read?.abort();
    state.loading = false;
    mutation = new AbortController();
    state.busy = action;
    state.error = '';
    state.errorCode = '';
    try {
      const response = await request(mutation.signal);
      if (disposed || !response) return;
      if (response.data.status !== 'ok') throw new Error(action);
      acceptTask(response.data.data);
      if (action === 'start' || action === 'useCollected' || state.task?.status === 'completed') state.reviewOpen = false;
    } catch (error) {
      if (!disposed) {
        state.error = action;
        state.errorCode = safeErrorCode(error);
      }
    } finally {
      if (!disposed) {
        state.busy = '';
        schedulePoll();
      }
    }
  }

  async function apply() {
    if (!state.task || !virtualPersonCanApply(state.task, state.selectedProviderId)) return;
    if (!state.personaPrompt.trim() && !virtualPersonCanSkipPersona(state.task)) return;
    const taskId = state.task.id;
    const body = {
      persona_prompt: state.personaPrompt,
      memory_fact_ids: [...state.memoryFactIds],
      expected_revision: state.draftRevision,
      apply_to_employee: state.applyToEmployee,
    };
    await perform('apply', signal => api.apply(taskId, body, signal));
  }

  async function start(confirmDiscard?: () => Promise<boolean>) {
    const providerId = state.selectedProviderId;
    const provider = state.data?.providers.find(item => item.id === providerId);
    const needsConfirmation = virtualPersonCanRestartDraft(state.task);
    if (!state.data?.account.authorized || !provider || state.loading || state.task?.can_apply && !needsConfirmation || virtualPersonRunning(state.task)) return;
    await perform('start', async signal => {
      if (needsConfirmation && !(await confirmDiscard?.())) return null;
      return signal.aborted ? null : api.start(providerId, state.selectedCollectionRange, signal);
    });
  }

  async function cancel() {
    if (!state.task) return;
    const taskId = state.task.id;
    await perform('cancel', signal => api.cancel(taskId, signal));
  }

  async function useCollected() {
    const providerId = state.selectedProviderId;
    if (!state.task?.can_use_collected || !state.data?.providers.some(provider => provider.id === providerId)) return;
    const taskId = state.task.id;
    await perform('useCollected', signal => api.useCollected(taskId, providerId, state.applyToEmployee, signal));
  }

  async function stop() {
    if (!state.task || !virtualPersonRunning(state.task)) return;
    if (state.task.can_use_collected) await useCollected();
    else await cancel();
  }

  async function retry(confirmDiscard?: () => Promise<boolean>) {
    if (!virtualPersonCanRetry(state.task) || !state.task) return;
    const taskId = state.task.id;
    const draft = state.task.draft;
    const defaults = new Set(draft?.facts.filter(fact => fact.supported).map(fact => fact.id));
    const changed = draft && (state.personaPrompt !== draft.persona_prompt || defaults.size !== state.memoryFactIds.length || state.memoryFactIds.some(id => !defaults.has(id)));
    const needsConfirmation = state.task.status === 'ready' && state.task.review === null && changed;
    await perform('retry', async signal => {
      if (needsConfirmation && !(await confirmDiscard?.())) return null;
      return signal.aborted ? null : api.retry(taskId, signal);
    });
  }

  function dispose() {
    disposed = true;
    clearTimeout(timer);
    read?.abort();
    mutation?.abort();
  }

  return { state, load: () => loadStatus(true), start, apply, cancel, useCollected, stop, retry, dispose };
}
