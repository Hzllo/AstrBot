import { reactive } from 'vue';
import { isAxiosError } from 'axios';
import type { VirtualPersonApi, VirtualPersonStatus, VirtualPersonTask } from '@/api/virtualPerson';

type Action = 'start' | 'cancel' | 'retry' | 'apply' | 'useCollected';

function safeErrorCode(error: unknown) {
  const code = isAxiosError<{ data?: { code?: unknown } }>(error) ? error.response?.data?.data?.code : undefined;
  return typeof code === 'string' && /^[A-Z_]{1,64}$/.test(code) ? code : '';
}

export function virtualPersonRunning(task: VirtualPersonTask | null) {
  return Boolean(task && (['collecting', 'analyzing', 'applying'].includes(task.status) || task.stage === 'waiting_employee' || task.use_collected && task.status === 'ready'));
}

export function virtualPersonCanApply(task: VirtualPersonTask | null) {
  return Boolean(task?.can_apply && task.review === null);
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
    selectedProfileId: 'default',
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
    } else if (task?.id !== state.task?.id || revision !== state.draftRevision) {
      state.draftRevision = revision;
      state.personaPrompt = task?.draft?.persona_prompt || '';
      state.memoryFactIds = task?.draft?.facts.filter(fact => fact.supported).map(fact => fact.id) || [];
    }
    state.task = task;
    if (state.data) state.data.task = task;
  }

  function schedulePoll() {
    clearTimeout(timer);
    if (!disposed && virtualPersonRunning(state.task)) timer = setTimeout(poll, 2000);
  }

  async function poll() {
    if (disposed || state.busy || !state.task) return;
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

  async function load() {
    if (disposed || state.busy) return;
    const request = beginRead();
    state.loading = true;
    state.error = '';
    state.errorCode = '';
    try {
      const response = await api.status(request.signal);
      if (!current(request)) return;
      if (response.data.status !== 'ok') throw new Error('load');
      const initial = state.data === null;
      state.data = response.data.data;
      acceptTask(state.data.task);
      if (initial && state.task) state.selectedProfileId = state.task.profile_id;
    } catch (error) {
      if (current(request)) {
        state.error = 'load';
        state.errorCode = safeErrorCode(error);
      }
    } finally {
      if (current(request)) {
        state.loading = false;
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
      if (action === 'useCollected' || state.task?.status === 'completed') state.reviewOpen = false;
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
    if (!state.task || !virtualPersonCanApply(state.task) || !state.personaPrompt.trim()) return;
    const taskId = state.task.id;
    const body = {
      persona_prompt: state.personaPrompt,
      memory_fact_ids: [...state.memoryFactIds],
      expected_revision: state.draftRevision,
    };
    await perform('apply', signal => api.apply(taskId, body, signal));
  }

  async function start() {
    const profileId = state.selectedProfileId;
    const profile = state.data?.profiles.find(item => item.id === profileId);
    if (!state.data?.account.authorized || !profile?.model || virtualPersonRunning(state.task)) return;
    await perform('start', signal => api.start(profileId, signal));
  }

  async function cancel() {
    if (!state.task) return;
    const taskId = state.task.id;
    await perform('cancel', signal => api.cancel(taskId, signal));
  }

  async function useCollected() {
    if (!state.task?.can_use_collected) return;
    const taskId = state.task.id;
    await perform('useCollected', signal => api.useCollected(taskId, signal));
  }

  async function retry(confirmDiscard?: () => Promise<boolean>) {
    if (!state.task?.can_retry) return;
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

  return { state, load, start, apply, cancel, useCollected, retry, dispose };
}
