import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { effectScope, nextTick, reactive, watch } from 'vue';
import { vueSetup } from './helpers/vueSetup.mjs';

const source = readFileSync(new URL('../src/composables/useMessages.ts', import.meta.url), 'utf8');
const messageHelpers = {};
vm.runInNewContext(ts.transpile(source, { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 }),
  { exports: messageHelpers, require: () => ({}) });

function setup(t, busy = true) {
  const calls = [];
  let action, payload, end;
  const context = {
    streamViewAction(id, input, onPayload, onEnd) {
      calls.push({ id, input }); payload = onPayload; end = onEnd;
      return Promise.resolve({ snapshot: { revision: 4, data: { count: 1 } } });
    },
  };
  const viewActionKey = Symbol();
  const { panel, props } = openPanel(t, {
    viewActionKey,
    provide: (key, handler) => { if (key === viewActionKey) action = handler; },
    streamViewAction: (...args) => context.streamViewAction(...args),
  });
  const { messages, sending, activeBotRecord } = panel;
  messages.value = [{ content: { type: 'bot', message: [{ type: 'view', id: 'draft', revision: 3 }] } }];
  if (busy) activeBotRecord.value = messages.value[0];
  const input = { action_id: 'other-plugin-action', interaction_id: 'once', expected_revision: 3, data: { amount: 1 } };
  return { props, messages, sending, activeBotRecord, calls, context, input, action,
    payload: (...args) => payload(...args), end: () => end() };
}

const record = (id, type = 'bot') => ({ id, content: { type, message: [] } });

function openPanel(t, overrides = {}) {
  const scope = effectScope();
  t.after(() => scope.stop());
  const props = reactive({ modelValue: true, thread: { thread_id: 'one' }, inboxRevision: 'room:question:1' });
  const requests = [];
  const loads = [];
  const attention = reactive({
    state: { inbox: {} }, thread: { needsReply: false }, load: target => loads.push(target),
    canSend: async id => { assert.equal(id, 'one'); attention.thread.needsReply = true; return true; },
  });
  const panel = scope.run(() => vueSetup('components/chat/ThreadPanel.vue', {
    defineProps: () => props, defineEmits: () => () => {}, provide() {}, workbenchKey: Symbol(), viewActionKey: Symbol(),
    ...messageHelpers, watch, nextTick, reactive, crypto, console: { error() {} }, AbortController, TextDecoder,
    useAttentionStore: () => attention, getAuthSession: () => 'owner',
    chatApi: {
      getThread: id => new Promise((resolve, reject) => requests.push({
        id, reject, finish: (history, status = 'ok') => resolve({ data: { status, data: { history } } }),
      })),
      sendThreadMessageUrl: id => id,
    },
    ...overrides,
  }).binding);
  return { panel, requests, attention, props, loads, scope };
}

test('an open thread refreshes the private exchange once it is idle and ignores late history from another thread', async t => {
  const { panel, requests, attention, props, loads } = openPanel(t);
  requests[0].finish([record(1, 'bot')]);
  await new Promise(setImmediate);
  assert.equal(panel.messages.value.length, 1);
  panel.draft.value = 'keep this draft';
  assert.equal(attention.openThreadId, 'one');
  await panel.send();
  assert.equal(panel.draft.value, 'keep this draft');
  attention.thread.needsReply = false;
  panel.activeBotRecord.value = record(2);
  props.inboxRevision = 'room:question:3';
  await nextTick();
  assert.equal(requests.length, 1);
  panel.activeBotRecord.value = null;
  await nextTick();
  assert.equal(requests.length, 2);
  assert.deepEqual(loads, ['inbox']);
  requests[1].finish([record(1, 'bot'), record(2, 'user'), record(3, 'bot')]);
  await new Promise(setImmediate);
  assert.deepEqual(Array.from(panel.messages.value, m => m.content.type), ['bot', 'user', 'bot']);
  assert.equal(panel.draft.value, 'keep this draft');
  props.inboxRevision = 'room:question:4';
  await nextTick();
  props.thread = { thread_id: 'two' };
  await nextTick();
  requests[3].finish([record(4, 'bot')]);
  requests[2].finish([record(1, 'bot')]);
  await new Promise(setImmediate);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [4]);
  props.inboxRevision = undefined;
  await nextTick();
  props.inboxRevision = 'room:question:4';
  await nextTick();
  assert.equal(requests.length, 5, 'reloading the inbox after login must not reuse the previous revision');
  props.modelValue = false;
  await nextTick();
  assert.equal(attention.openThreadId, undefined);
});

test('reopening the same thread refreshes its cached history after a reply leaves the inbox', async t => {
  const { panel, props, requests } = openPanel(t);
  requests[0].finish([record(1)]);
  await new Promise(setImmediate);
  panel.draft.value = 'keep this draft';
  props.modelValue = false;
  props.inboxRevision = undefined;
  await nextTick();
  assert.equal(requests.length, 1);
  props.modelValue = true;
  await nextTick();
  assert.equal(requests.length, 2);
  requests[1].finish([record(1), record(2, 'user'), record(3)]);
  await new Promise(setImmediate);
  assert.deepEqual(Array.from(panel.messages.value, row => row.id), [1, 2, 3]);
  assert.equal(panel.draft.value, 'keep this draft');
});

test('a pending question never exposes a hidden draft in another thread or after a change of account', async t => {
  const { panel, attention, props } = openPanel(t);
  panel.draft.value = 'first draft';
  attention.thread.needsReply = true;
  props.modelValue = false;
  await nextTick();
  props.thread = { thread_id: 'two' };
  props.modelValue = true;
  attention.thread.needsReply = false;
  await nextTick();
  assert.equal(panel.draft.value, '');
  panel.draft.value = 'second draft';
  attention.canSend = async () => false;
  await panel.send();
  assert.equal(panel.draft.value, 'second draft');
  assert.equal(panel.messages.value.length, 0);
  props.thread = { thread_id: 'one' };
  await nextTick();
  assert.equal(panel.draft.value, 'first draft');
  attention.state.inbox = {};
  await nextTick();
  assert.equal(panel.draft.value, '');
  props.thread = { thread_id: 'two' };
  await nextTick();
  assert.equal(panel.draft.value, '');
});

test('closing and reopening the same thread preserves its active stream and final reply', async t => {
  let finish;
  const { panel, attention, props, requests } = openPanel(t, {
    fetchWithAuth: async () => ({ ok: true, body: new ReadableStream({ start(controller) {
      finish = () => {
        const events = [{ type: 'plain', data: 'continued' }, { type: 'message_saved', data: { id: 3 } }];
        controller.enqueue(new TextEncoder().encode(events.map(event => 'data: ' + JSON.stringify(event) + '\n\n').join('')));
        controller.close();
      };
    } }) }),
  });
  attention.canSend = async () => true;
  props.getProviderSelection = () => ({ providerId: '', modelName: '' });
  requests[0].finish([record(1)]);
  await new Promise(setImmediate);
  panel.draft.value = 'hello';
  const send = panel.send();
  await new Promise(setImmediate);
  props.modelValue = false;
  await nextTick();
  props.modelValue = true;
  await nextTick();
  assert.equal(panel.sending.value, true);
  finish();
  await send;
  assert.equal(panel.sending.value, false);
  assert.equal(panel.messages.value.at(-1).id, 3);
  assert.equal(panel.messages.value.at(-1).content.message[0].text, 'continued');
});

test('the shared history merge fills gaps in server order without losing earlier pages', () => {
  const earlier = [record('older'), record('previous')];
  const loading = { id: 'local-empty', content: { isLoading: true, message: [] } };
  const displayed = [...earlier, record(1), record('4'), record(5), loading];
  const history = [record(1), record(2, 'user'), record(3), record(4, 'user'), record(5), record(6)];
  const merged = messageHelpers.mergeChatHistory(displayed, history);
  assert.deepEqual(Array.from(merged), [...earlier, ...history]);
  assert.deepEqual(Array.from(messageHelpers.mergeChatHistory(merged, history)), [...earlier, ...history]);
});

test('an unsaved failed turn stays visible while earlier inbox replies fill gaps before a later stream', async t => {
  const { panel, attention, props, requests } = openPanel(t, {
    fetchWithAuth: async () => ({ ok: false, status: 503 }),
  });
  attention.canSend = async () => true;
  props.getProviderSelection = () => ({ providerId: '', modelName: '' });
  requests[0].finish([record(1)]);
  await new Promise(setImmediate);
  panel.draft.value = 'unsaved';
  await panel.send();
  const failed = panel.messages.value.slice(1);
  assert.equal(failed[0].content.message[0].text, 'unsaved');
  assert.equal(failed[1].content.message[0].code, 'connection_error');
  panel.messages.value.push(record(4, 'user'), record(5));
  props.inboxRevision = 'room:question:3';
  await nextTick();
  assert.equal(requests.length, 2);
  requests[1].finish([], 'error');
  await new Promise(setImmediate);
  assert.equal(panel.historyFailed.value, true);
  panel.retryHistory();
  await nextTick();
  const history = [record(1), record(2, 'user'), record(3), record(4, 'user'), record(5)];
  requests[2].finish(history);
  await new Promise(setImmediate);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [1, ...failed.map(m => m.id), 2, 3, 4, 5]);
  props.inboxRevision = 'room:question:4';
  await nextTick();
  requests[3].finish([...history, record(6)]);
  await new Promise(setImmediate);
  assert.equal(panel.historyFailed.value, false);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [1, ...failed.map(m => m.id), 2, 3, 4, 5, 6]);
  assert.equal(panel.messages.value[1].content.message[0].text, 'unsaved');
});

for (const reason of ['thread change', 'account change', 'unmount']) test(`${reason} cancels the thread request and its active reader`, async t => {
  let signal, canceled = false;
  const { panel, props, attention, requests, scope } = openPanel(t, {
    fetchWithAuth: async (_, options) => {
      signal = options.signal;
      return { ok: true, body: new ReadableStream({ cancel() { canceled = true; } }) };
    },
  });
  attention.canSend = async () => true;
  props.getProviderSelection = () => ({ providerId: '', modelName: '' });
  requests[0].finish([record(1)]);
  await new Promise(setImmediate);
  panel.draft.value = 'hello';
  const send = reason === 'account change'
    ? panel.handleButtonClick({ message: panel.messages.value[0], callbackData: 'submit' })
    : panel.send();
  await new Promise(setImmediate);
  props.modelValue = false;
  await nextTick();
  assert.equal(canceled, false);
  if (reason === 'thread change') props.thread = { thread_id: 'another' };
  if (reason === 'account change') attention.state.inbox = {};
  if (reason === 'unmount') scope.stop();
  await nextTick();
  assert.equal(signal?.aborted, true);
  assert.equal(canceled, true);
  await send;
});

test('a thread response arriving after navigation is canceled before reading its body', async t => {
  let respond, canceled = false;
  const { panel, props, requests } = openPanel(t, {
    fetchWithAuth: () => new Promise(resolve => { respond = resolve; }),
  });
  const task = panel.handleButtonClick({ message: record(1), callbackData: 'submit' });
  props.thread = { thread_id: 'two' };
  await nextTick();
  requests[1].finish([record(2)]);
  respond({ ok: true, body: new ReadableStream({ cancel() { canceled = true; } }) });
  await task;
  assert.equal(canceled, true);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [2]);
});

test('a late button failure cannot insert a local error or stop loading the newly opened thread', async t => {
  let fail;
  const { panel, props, requests } = openPanel(t, {
    fetchWithAuth: () => new Promise(resolve => { fail = () => resolve({ ok: false, status: 500 }); }),
  });
  requests[0].finish([record(1)]);
  await new Promise(setImmediate);
  const sending = panel.handleButtonClick({ message: panel.messages.value[0], callbackData: 'submit' });
  const finishOld = fail;
  await nextTick();
  props.thread = { thread_id: 'two' };
  await nextTick();
  assert.equal(requests[1]?.id, 'two');
  requests[1].finish([record(2)]);
  await new Promise(setImmediate);
  const active = panel.handleButtonClick({ message: panel.messages.value[0], callbackData: 'submit' });
  const finishNew = fail;
  // The earlier request must not clear the second thread's busy state.
  finishOld();
  await sending;
  assert.equal(panel.sending.value, true);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [2]);
  finishNew();
  await active;
  assert.equal(panel.sending.value, false);
});

test('failed thread history refresh keeps the last good records and supports an explicit retry', async t => {
  const { panel, props, requests } = openPanel(t);
  requests[0].finish([record(1)]);
  await new Promise(setImmediate);
  props.inboxRevision = 'room:question:2';
  await nextTick();
  requests[1].finish([], 'error');
  await new Promise(setImmediate);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [1]);
  assert.equal(panel.historyFailed.value, true);
  panel.retryHistory();
  await nextTick();
  requests[2].reject(new Error('offline'));
  await new Promise(setImmediate);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [1]);
  assert.equal(panel.historyFailed.value, true);
  panel.retryHistory();
  await nextTick();
  requests[3].finish([record(1), record(2)]);
  await new Promise(setImmediate);
  assert.equal(panel.historyFailed.value, false);
  assert.deepEqual(Array.from(panel.messages.value, m => m.id), [1, 2]);
});

test('busy thread actions share the original rejection without a deferred queue or action exceptions', async t => {
  const unit = setup(t);
  for (const actionId of ['page_trial', 'sync', 'simulate', 'save', 'other-plugin-action']) {
    await assert.rejects(unit.action('draft', { ...unit.input, action_id: actionId }), {
      message: 'Wait for the current reply to finish.',
    });
  }
  unit.activeBotRecord.value = null;
  await nextTick();
  assert.equal(unit.calls.length, 0);
});

test('idle thread actions use the shared stream once without workbench-specific handling', async t => {
  const unit = setup(t, false);
  for (const actionId of ['page_trial', 'sync', 'simulate', 'save', 'other-plugin-action']) {
    const input = { ...unit.input, action_id: actionId };
    assert.equal((await unit.action('draft', input)).snapshot.data.count, 1);
    assert.equal(unit.calls.at(-1).input, input);
    assert.equal(unit.sending.value, true);
    unit.end();
    assert.equal(unit.sending.value, false);
  }
  assert.equal(unit.calls.length, 5);
});

test('a dispatched unknown outcome is propagated once, and late payloads cannot move to another thread', async t => {
  const unit = setup(t, false);
  const failure = Object.assign(new Error('Lost receipt'), { code: 'ACTION_OUTCOME_UNKNOWN' });
  const stream = unit.context.streamViewAction;
  unit.context.streamViewAction = (...args) => { stream(...args); return Promise.reject(failure); };
  await assert.rejects(unit.action('draft', unit.input), error => error === failure);
  unit.props.thread = { thread_id: 'other-thread' };
  unit.props.thread = { thread_id: 'one' };
  unit.payload({ type: 'plain', data: 'Old thread output' });
  unit.end();
  await nextTick();
  assert.equal(unit.messages.value.length, 1);
  assert.equal(unit.calls.length, 1);
});
