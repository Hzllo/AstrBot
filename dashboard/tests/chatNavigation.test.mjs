import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, createSSRApp, effectScope, markRaw, nextTick, reactive, ref, watch } from 'vue';
import { parse } from 'vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';
import { createServer } from 'vite';
import { createMemoryHistory, createRouter } from 'vue-router';

function stubComponents(route) {
  return {
    ...route,
    ...(route.component && { component: {} }),
    ...(route.children && { children: route.children.map(stubComponents) }),
  };
}

test('the chat composer keeps permissions beside the microphone and its pending cards clickable', () => {
  const part = name => parse(readFileSync(new URL(`../src/components/chat/${name}.vue`, import.meta.url), 'utf8')).descriptor;
  const chat = part('Chat').template.content;
  assert.match(chat, /<ChatPendingItems[^>]*>[\s\S]*?<ChatInput\s+v-if="!needsReply"/);
  assert.match(chat, /v-else-if="currSessionId && isSessionRunning\(currSessionId\)"[^>]*@click="stopCurrentSession"[^>]*>[\s\S]*?input\.stopGenerating/);
  assert.match(part('ChatPendingItems').template.content, /<section v-if="[^"]*status\.failed/);
  assert.match(part('ThreadPanel').template.content, /<ChatPendingItems[^>]*>\s*<form\s+v-if="!attention.thread\?\.needsReply"/);
  assert.match(part('ChatPendingItems').styles[0].content, /\.chat-pending\s*\{[^}]*pointer-events:\s*auto/);
  assert.equal((chat.match(/:show-session-permission="!props.chatboxMode"/g) || []).length, 2);
  assert.match(part('ChatInput').template.content, /<Mic [^>]*\/>[\s\S]*?<SessionPermissionMenu [^>]*\/>\s*<\/div>/);
  assert.doesNotMatch(part('ChatToolbarContext').template.content, /SessionPermissionMenu/);
});

test('voice controls follow configured providers and the chat route enters with a transition', () => {
  const chat = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor.template.content;
  const input = parse(readFileSync(new URL('../src/components/chat/ChatInput.vue', import.meta.url), 'utf8')).descriptor.template.content;
  const onboarding = parse(readFileSync(new URL('../src/components/onboarding/OnboardingSetup.vue', import.meta.url), 'utf8')).descriptor.template.content;
  const layout = parse(readFileSync(new URL('../src/layouts/full/FullLayout.vue', import.meta.url), 'utf8')).descriptor.template.content;
  assert.equal((chat.match(/:voice-enabled="sttProviders\.length > 0"/g) || []).length, 2);
  assert.match(onboarding, /:voice-enabled="false"/);
  assert.match(input, /v-if="props\.voiceEnabled && recordingMode !== 'audio'"/);
  assert.match(input, /v-if="!minimal && props\.voiceEnabled && recordingMode !== 'transcribe'"/);
  assert.match(layout, /<Transition name="chat-page">[\s\S]*?<Chat :active="isCurrentChatRoute"/);
});

test('switching chats hides the old thread and restores it only for its parent', () => {
  const { scriptSetup, template } = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor;
  assert.match(template.content, /<ThreadPanel\s+:model-value="threadPanelVisible"/);
  const source = scriptSetup.content.match(/const threadPanelVisible = computed\([\s\S]*?\n\);/)[0];
  const context = {
    props: reactive({ active: true }), currSessionId: ref('room'), threadPanelOpen: ref(true),
    activeThread: ref({ thread_id: 'child', parent_session_id: 'room' }), computed,
  };
  const visible = vm.runInNewContext(ts.transpile(source + '\nthreadPanelVisible;'), context);
  assert.equal(visible.value, true);
  context.currSessionId.value = 'other';
  assert.equal(visible.value, false);
  context.currSessionId.value = 'room';
  assert.equal(visible.value, true);
  context.props.active = false;
  assert.equal(visible.value, false);
});

test('a new question cancels the voice context and stops submissions before clearing a draft or its files', async () => {
  const script = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
  const voice = script.match(/useChatVoice\(\{[\s\S]*?\n\}\);/)[0];
  const send = script.match(/async function sendCurrentMessage[\s\S]*?\n\}/)[0];
  const needsReply = ref(false), sending = ref(false), draft = ref('keep this draft'), stagedFiles = ref(['keep.txt']);
  const context = {
    useChatVoice: options => options, props: { active: true }, currSessionId: ref('here'),
    activeWorkspace: ref('chat'), selectedProjectId: ref(''), selectedProject: ref(null),
    activeDraftSessionId: 'here', needsReply, draft, stagedFiles, sending,
    workbenchVisible: ref(false),
    canOperate: ref(true), canSend: ref(true), getAuthSession: () => 'owner',
    permission: { mode: 'full', ready: true, canSend: async () => true },
    attention: { canSend: async () => false },
    buildOutgoingParts: () => [], focusChatInput() {}, tm: key => key,
    console: { error(...args) { assert.fail(String(args)); } },
  };
  const options = vm.runInNewContext(ts.transpile(send + '\n' + voice, { target: ts.ScriptTarget.ES2022 }), context);
  const before = options.contextKey();
  await options.send();
  assert.equal(options.contextKey(), before);
  assert.equal(draft.value, 'keep this draft');
  context.attention.canSend = async id => { assert.equal(id, 'here'); needsReply.value = true; return true; };
  await options.send();
  assert.notEqual(options.contextKey(), before);
  await options.send();
  assert.equal(sending.value, false);
  assert.equal(draft.value, 'keep this draft');
  assert.deepEqual(stagedFiles.value, ['keep.txt']);
});

test('sending captures the visible selection before asynchronous permission checks', async () => {
  const script = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
  const send = script.match(/async function sendCurrentMessage[\s\S]*?\n\}/)[0];
  const activeContext = ref({ instance: 'first' }), sent = [];
  const context = {
    canOperate: ref(true), sending: ref(false), getAuthSession: () => 'owner', activeContext,
    workbenchVisible: ref(true), activeDraftSessionId: 'here', currSessionId: ref('here'),
    selectedProjectId: ref(''), selectedProject: ref(null), props: {}, transportMode: ref('sse'),
    permission: { mode: 'full', ready: true, async canSend() { activeContext.value = { instance: 'second' }; return true; } },
    crypto: { randomUUID: () => 'message' }, getSelectedProviderSelection() {}, writeSessionProviderSelection() {},
    createLocalExchange: () => ({}), updateTitleFromText() {}, scrollToBottom() {}, focusChatInput() {},
    enableStreaming: ref(true), enableReasoning: ref(true), sendMessageStream: input => sent.push(input),
  };
  const sendText = vm.runInNewContext(ts.transpile(send + '\nsendCurrentMessage;', { target: ts.ScriptTarget.ES2022 }), context);
  await sendText('update this');
  context.workbenchVisible.value = false;
  await sendText('a separate request');
  assert.equal(sent[0].workbenchContext.instance, 'first');
  assert.equal(sent[1].workbenchContext, undefined);
});

function watchInbox(t, context) {
  const script = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
  const source = script.match(/const activeHistoryId = [\s\S]*?\n\);/)[0];
  const scope = effectScope();
  t.after(() => scope.stop());
  scope.run(() => vm.runInNewContext(ts.transpile(source), { watch, computed, attention: context.useAttentionStore(), ...context }));
}

for (const source of ['employee', 'webchat', 'local bot', 'relay']) test(`inbox history refresh for a cached ${source} conversation after streaming ends`, async (t) => {
  const employee = source === 'employee';
  const item = reactive({ id: 'question', kind: 'task', session_id: 'room', status: 'needs_you', version: 1 });
  const items = reactive([item]);
  const attention = reactive({ items, state: { inbox: {} } });
  const activeMessages = ref([]);
  const props = reactive({ active: true });
  const running = ref(false);
  let pending;
  const loaded = [];
  watchInbox(t, {
    props, activeMessages, currSessionId: ref('room'), loadedSessions: { room: true },
    currentBotSession: ref(source === 'webchat' ? null : { sessionId: 'room', employee, relay: source === 'relay' }),
    currentSession: ref({ platform_id: source === 'webchat' ? 'webchat' : 'target' }),
    isSessionRunning: () => running.value, useAttentionStore: () => attention,
    loadSessionMessages: (...args) => { loaded.push(args); return pending ?? true; },
  });
  running.value = true;
  item.version++;
  await nextTick();
  assert.equal(loaded.length, 0);
  running.value = false;
  await nextTick();
  if (source === 'relay') {
    assert.equal(loaded.length, 0);
    return;
  }
  assert.deepEqual(loaded, [['room', true, false, true]]);
  props.active = false;
  item.version++;
  await nextTick();
  assert.equal(loaded.length, 1);
  props.active = true;
  await nextTick();
  assert.equal(loaded.length, 2);
  if (employee) return;
  items.push({ ...item, id: 'approval', kind: 'approval' }, { ...item, id: 'elsewhere', session_id: 'other' },
    { ...item, id: 'child', thread_id: 'one' });
  running.value = true;
  await nextTick();
  running.value = false;
  await nextTick();
  assert.equal(loaded.length, 2, 'unrelated changes and another turn must not reload unchanged history');
  item.status = 'working';
  item.version++;
  await nextTick();
  assert.equal(loaded.length, 2, 'the in-progress card does not imply a persisted answer');
  activeMessages.value = [{ id: 'local-bot-failed', content: { message: [{ type: 'error' }] } }];
  item.status = 'needs_you';
  item.history_pending = true;
  item.version++;
  await nextTick();
  assert.equal(loaded.length, 2, 'the new question can block input before its history is ready');
  item.history_pending = false;
  await nextTick();
  assert.equal(loaded.length, 3, 'a failed turn must not block new inbox history');
  attention.items = [];
  attention.state = { inbox: {} };
  await nextTick();
  attention.items = [item];
  await nextTick();
  assert.equal(loaded.length, 4, 'a fresh login must not reuse the old login’s revision cache');
  let finish;
  pending = new Promise(resolve => { finish = resolve; });
  item.version++;
  await nextTick();
  running.value = true;
  await nextTick();
  finish();
  await nextTick();
  running.value = false;
  await nextTick();
  assert.equal(loaded.length, 6, 'a stream starting during history loading defers the interrupted refresh until idle');
});

test('only reopening an idle cached conversation revalidates history when there are no visible cards', async t => {
  const currSessionId = ref('room');
  const props = reactive({ active: true });
  const attention = reactive({ items: [], state: { inbox: {} } });
  const loadedSessions = reactive({ room: true });
  const running = ref(false);
  const loaded = [];
  watchInbox(t, {
    props, currSessionId, loadedSessions, currentBotSession: ref(null), currentSession: ref({ platform_id: 'webchat' }),
    isSessionRunning: () => running.value, useAttentionStore: () => attention,
    loadSessionMessages: (...args) => { loaded.push(args); return true; },
  });
  currSessionId.value = 'other';
  await nextTick();
  loadedSessions.other = true;
  await nextTick();
  assert.equal(loaded.length, 0, 'the initial GET is sufficient');
  running.value = true;
  currSessionId.value = 'room';
  await nextTick();
  assert.equal(loaded.length, 0);
  running.value = false;
  await nextTick();
  assert.deepEqual(loaded, [['room', true, false, true]]);
  attention.items = [{ kind: 'task', session_id: 'other', status: 'done', id: 'other', version: 3 }];
  await nextTick();
  running.value = true;
  await nextTick();
  running.value = false;
  await nextTick();
  assert.equal(loaded.length, 1, 'polls and normal stream completion must not revalidate without a change');
});

function messageModule(options) {
  const source = readFileSync(new URL('../src/composables/useMessages.ts', import.meta.url), 'utf8');
  const ast = ts.createSourceFile('messages.ts', source, ts.ScriptTarget.Latest, true);
  const code = ast.statements.filter(node => !ts.isImportDeclaration(node)).map(node => node.getText(ast)).join('\n');
  const context = {
    exports: {}, computed, reactive, ref, provide() {}, onBeforeUnmount() {}, viewActionKey: Symbol(),
    useI18n: () => ({ locale: ref('zh-CN') }), console, ...options,
  };
  vm.runInNewContext(ts.transpile(code, { module: ts.ModuleKind.CommonJS }), context);
  return context.exports;
}

test('after reading earlier group messages, each send appears once even when the text repeats', async t => {
  let socket;
  class Socket {
    static OPEN = 1;
    readyState = Socket.OPEN;
    constructor() { socket = markRaw(this); }
    send(body) { this.request = JSON.parse(body); }
    close() { this.readyState = 3; return this.onclose(); }
    receive(type, data, extra = {}) {
      this.onmessage({ data: JSON.stringify({ ct: 'chat', type, data, message_id: this.request.message_id, ...extra }) });
    }
  }
  const row = (id, type, text, turn_id) => ({ id, turn_id, content: { type, message: [{ type: 'plain', text }] } });
  const history = Array.from({ length: 60 }, (_, i) =>
    row('old-' + i, i % 2 ? 'bot' : 'user', '之前的消息'));
  const api = messageModule({
    WebSocket: Socket, localStorage: { getItem: () => null },
    chatApi: {
      unifiedWebSocketUrl: () => '',
      stopSession: async () => ({ data: { status: 'ok' } }),
      getSession: async (_, { page, page_size }) => {
        const end = history.length - (page - 1) * page_size;
        return { data: { status: 'ok', data: {
          page, page_size, total: history.length, has_more: end > page_size,
          history: history.slice(Math.max(0, end - page_size), end),
        } } };
      },
    },
  });
  const currSessionId = ref('group');
  const messages = api.useMessages({ currentSessionId: currSessionId });
  watchInbox(t, {
    ...messages, currSessionId, props: reactive({ active: true }),
    currentBotSession: ref({ employee: true }), useAttentionStore: () => reactive({ items: [], state: { inbox: {} } }),
  });
  await messages.loadSessionMessages('group');
  await messages.loadEarlierMessages('group');
  for (const turn of ['first', 'second', 'stop', 'disconnect', 'again']) {
    const send = { sessionId: 'group', messageId: turn, parts: [{ type: 'plain', text: '帮我确认一下' }] };
    const workbenchContext = turn === 'first'
      ? { plugin_name: 'haulbot_workbench', view_name: 'app', instance: 'a'.repeat(32) } : undefined;
    messages.sendMessageStream({ ...send, ...messages.createLocalExchange(send), transport: 'websocket', workbenchContext });
    assert.deepEqual(socket.request.workbench_context, workbenchContext);
    await nextTick();
    socket.receive('session_id', null, { turn_id: turn });
    if (turn !== 'second') socket.receive('run_started', { run_id: 'run-' + turn });
    socket.receive('plain', turn === 'disconnect' ? '已' : '已确认。');
    history.push(row(turn + '-user', 'user', '帮我确认一下', turn), row(turn + '-bot', 'bot', '已确认。', turn));
    if (turn === 'disconnect') await socket.close();
    else if (turn === 'stop') await messages.stopSession('group');
    else socket.receive('end', '');
    await new Promise(setImmediate);
    assert.deepEqual(Array.from(messages.activeMessages.value, r => r.id), history.map(r => r.id));
    assert.equal(messages.activeMessages.value.at(-1).content.message[0].text, '已确认。');
    if (turn === 'disconnect') assert.equal(messages.activeMessages.value.at(-1).content.message[1].type, 'error');
  }
  await messages.loadSessionMessages('group');
  await messages.loadEarlierMessages('group');
  assert.deepEqual(Array.from(messages.activeMessages.value, r => r.id), history.map(r => r.id));
});

test('history keeps distinct messages within a turn and an unsaved failure', () => {
  const { mergeChatHistory, appendError } = messageModule();
  const row = (id, type) => ({ id, turn_id: 'shared', content: { type, message: [{ type: 'plain', text: '确认' }] } });
  const history = [row('q1', 'user'), row('comment', 'bot'), row('q2', 'user'), row('answer', 'bot')];
  const existing = [row('local-user-1', 'user'), row('local-user-2', 'user'), row('active-run-1', 'bot')];
  const failed = { id: 'local-bot-3', turn_id: 'failed', content: { type: 'bot', message: [] } };
  appendError(failed, 'offline');
  const merged = mergeChatHistory([...existing, failed], history);
  assert.deepEqual(Array.from(merged), [...history, failed]);
  assert.deepEqual(Array.from(mergeChatHistory(merged, history)), [...history, failed]);
});

test('a failed run keeps its partial reply and error once through repeated history refreshes', () => {
  const { mergeChatHistory, appendError } = messageModule();
  const content = { type: 'bot', message: [{ type: 'plain', text: '我查一下。' }] };
  const saved = { id: 'comment', turn_id: 't', content };
  const partial = { ...saved, id: 'local-bot-t', content: structuredClone(content) };
  appendError(partial, 'offline');
  let rows = [partial];
  for (let i = 0; i < 2; i++) {
    rows = mergeChatHistory(rows, [saved]);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].id, saved.id);
    assert.deepEqual(Array.from(rows[0].content.message), partial.content.message);
  }
});

for (const scenario of ['during first load', 'after reopening', 'after manual retry', 'after a local failure']) test(`inbox history reaches a cached session ${scenario}`, async t => {
  const duringInitialLoad = scenario === 'during first load';
  const manualRetry = scenario === 'after manual retry';
  const localFailure = scenario === 'after a local failure';
  const history = ids => ({ data: { status: 'ok', data: { has_more: true, history: ids.map(id => ({ id, content: { type: 'bot', message: [] } })) } } });
  const pages = [];
  let release, calls = 0, latest = [1, 2, 3];
  const api = messageModule({
    console: { error() {} },
    chatApi: { getSession: async (_, { page }) => {
      pages.push(page);
      if (page === 2) return history([0]);
      if (++calls === 1) return new Promise(resolve => { release = resolve; });
      if (!duringInitialLoad && !localFailure && calls === 2) throw new Error('temporary history read failure');
      return history(latest);
    } },
  });
  const currSessionId = ref('room'), props = reactive({ active: true });
  const attention = reactive({ items: [], state: { inbox: {} } });
  const messages = api.useMessages({ currentSessionId: currSessionId });
  watchInbox(t, {
    ...messages, currSessionId, props, currentBotSession: ref(null), currentSession: ref({ platform_id: 'webchat' }),
    useAttentionStore: () => attention,
  });
  const answer = { id: 'question', session_id: 'room', status: 'done', version: 3, kind: 'task' };
  const initial = messages.loadSessionMessages('room');
  if (duringInitialLoad) attention.items = [answer];
  await nextTick();
  assert.equal(calls, 1);
  release(history([1]));
  await initial;
  if (localFailure) {
    const { botRecord } = messages.createLocalExchange({ sessionId: 'room', messageId: 'failed', parts: [{ type: 'plain', text: 'hello' }] });
    api.appendError(botRecord, new Error('503'));
  }
  if (!duringInitialLoad) attention.items = [answer];
  await new Promise(setImmediate);
  assert.equal(calls, 2);
  const reopen = async () => {
    props.active = false;
    await nextTick();
    props.active = true;
    await new Promise(setImmediate);
  };
  if (manualRetry) {
    const script = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
    const retry = script.match(/async function retryCurrentSessionLoad[\s\S]*?\n\}/)[0];
    await vm.runInNewContext(ts.transpile(retry + '\nretryCurrentSessionLoad()'), {
      ...messages, currSessionId, activeSessionPagination: computed(() => messages.paginationBySession.room),
      loadEarlierWithAnchor: () => messages.loadEarlierMessages('room'),
    });
    assert.deepEqual(pages, [1, 1, 1]);
    assert.equal(messages.paginationBySession.room.error, undefined);
  } else if (!duringInitialLoad && !localFailure) await reopen();
  assert.deepEqual(Array.from(messages.activeMessages.value, row => row.id),
    localFailure ? [1, 'local-user-failed', 'local-bot-failed', 2, 3] : [1, 2, 3]);
  if (manualRetry) return;
  const before = calls;
  await messages.loadEarlierMessages('room');
  props.active = false;
  await nextTick();
  latest = [1, 2, 3, 4, 5];
  attention.items = [{ ...answer, id: 'another-answer' }];
  await nextTick();
  attention.items = localFailure ? [answer] : [{ ...answer, session_id: 'other' }];
  await nextTick();
  assert.equal(calls, before, 'hidden rooms do not refresh history');
  props.active = true;
  await new Promise(setImmediate);
  assert.equal(calls, before + 1, 'returning checks the cached room once even if the new answer left the inbox');
  assert.equal(messages.paginationBySession.room.page, 2);
  assert.deepEqual(Array.from(messages.activeMessages.value, row => row.id),
    [0, 1, ...(localFailure ? ['local-user-failed', 'local-bot-failed'] : []), 2, 3, 4, 5]);
});

for (const chatboxMode of [true, false]) test(`chat completion refreshes the inbox alongside sessions (embedded: ${chatboxMode})`, async () => {
  const script = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
  const source = script.match(/useMessages\(\{[\s\S]*?\n\}\);/)[0];
  const loads = [];
  const options = vm.runInNewContext(ts.transpile(source), {
    useMessages: options => options, currSessionId: ref('room'), props: { chatboxMode },
    attention: { load: target => loads.push(target) }, getSessions: () => loads.push('sessions'),
  });
  await options.onSessionsChanged();
  assert.deepEqual(loads.sort(), ['inbox', 'sessions']);
});

test('closed mobile navigation drawers are inert and regain interaction when shown', async () => {
  for (const file of ['components/chat/Chat.vue', 'layouts/full/vertical-sidebar/VerticalSidebar.vue']) {
    const { descriptor } = parse(readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8'));
    const opening = descriptor.template.content.match(/<v-navigation-drawer\b[\s\S]*?>/)[0];
    const drawer = parse(`<template>${opening}</v-navigation-drawer></template>`).descriptor.template.ast.children[0];
    const inert = drawer.props.find(prop => prop.name === 'bind' && prop.arg?.content === 'inert');
    assert.ok(inert, `${file} must disable its offscreen controls together`);
    for (const [isMobile, open] of [[true, false], [true, true], [true, false], [false, false], [false, true], [true, true]]) {
      const html = await renderToString(createSSRApp({
        template: `<aside :inert="${inert.exp.content}"><button>Sidebar action</button></aside>`,
        setup: () => ({ isMobile, mobileDrawer: { open }, workbenchVisible: false,
          isChatNavigation: false, chatHeader: { workbenchOverlay: false } }),
      }));
      assert.equal(/\sinert(?:[ =>])/.test(html), isMobile && !open);
      assert.ok(html.includes('<button>Sidebar action</button>'), 'hide controls without losing mounted sidebar state');
    }
  }
});

test('provider settings navigation follows direct routes and returns to the chosen settings section', async (t) => {
  const { descriptor } = parse(readFileSync(new URL('../src/views/Settings.vue', import.meta.url), 'utf8'));
  const ast = ts.createSourceFile('settings.js', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const names = new Set(['activeSettingsSection', 'settingsNavItems']);
  const statements = ast.statements.filter(node =>
    ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration => names.has(declaration.name.getText(ast))) ||
    ts.isFunctionDeclaration(node) && node.name?.text === 'selectSettingsSection' ||
    ts.isExpressionStatement(node) && ts.isCallExpression(node.expression) && node.expression.expression.getText(ast) === 'watch' &&
      node.expression.arguments[0].getText(ast).includes('route.meta.settingsSection'));
  const route = reactive({ meta: { settingsSection: 'providers' }, hash: '#models', query: { type: 'embedding' } });
  const navigations = [];
  const context = vm.createContext({ ref, computed, watch, route,
    router: { push: to => { navigations.push(to); return Promise.resolve(); } }, tm: key => key, t: key => key });
  const scope = effectScope();
  t.after(() => scope.stop());
  scope.run(() => vm.runInContext(statements.map(node => node.getText(ast)).join('\n') +
    '\nglobalThis.state = { activeSettingsSection, settingsNavItems, selectSettingsSection };', context));
  const state = context.state;
  assert.equal(state.settingsNavItems.value.slice(0, 3).map(item => item.id).join(','), 'general,providers,appearance');
  assert.equal(state.activeSettingsSection.value, 'providers');
  state.selectSettingsSection('appearance');
  assert.equal(navigations.at(-1).name, 'Settings');
  assert.equal(navigations.at(-1).hash, '#settings-appearance');
  route.meta = {};
  route.hash = '#settings-appearance';
  await nextTick();
  assert.equal(state.activeSettingsSection.value, 'appearance');
  state.selectSettingsSection('network');
  assert.equal(state.activeSettingsSection.value, 'network');
  state.selectSettingsSection('providers');
  assert.equal(navigations.at(-1).name, 'Providers');
  assert.equal(navigations.at(-1).query.type, 'embedding');
  route.meta.settingsSection = 'providers';
  await nextTick();
  assert.equal(state.activeSettingsSection.value, 'providers');
});

test('leaving a ChatUI workspace restores ordinary chat or the last conversation', async (t) => {
  const vite = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, watch: null },
  });
  t.after(() => vite.close());
  const [main, chatbox, navigation, sidebar] = await Promise.all([
    vite.ssrLoadModule('/src/router/MainRoutes.ts'),
    vite.ssrLoadModule('/src/router/ChatBoxRoutes.ts'),
    vite.ssrLoadModule('/src/router/chatNavigation.ts'),
    vite.ssrLoadModule('/src/layouts/full/vertical-sidebar/sidebarItem.ts'),
  ]);
  const sidebarScript = parse(readFileSync(new URL('../src/layouts/full/vertical-sidebar/VerticalSidebar.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
  const sidebarAst = ts.createSourceFile('sidebar.js', sidebarScript, ts.ScriptTarget.Latest, true);
  const menuBuilder = sidebarAst.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'buildSidebarMenu');
  const pluginView = { title: 'Custom view', to: '/plugin-view/demo/custom' };
  const sidebarContext = vm.createContext({
    sidebarItems: sidebar.default,
    SYSTEM_FUNCTIONS_GROUP_KEY: sidebar.SYSTEM_FUNCTIONS_GROUP_KEY,
    customWorkbenchItem: sidebar.customWorkbenchItem,
    customWorkbenchApps: { value: [
      { id: 'saved-app', name: 'My app', icon: [{ d: 'M0 0H50V50Z', fill: '#91D7FF' }] },
      { id: 'older-app', name: 'Older app' },
    ] },
    groupByPlugin: { value: false },
    pluginItems: { value: { children: [pluginView] } },
    pluginGroups: { value: [{ title: 'Demo', children: [pluginView] }] },
  });
  vm.runInContext(ts.transpile(menuBuilder.getText(sidebarAst)), sidebarContext);
  for (const grouped of [false, true]) {
    sidebarContext.groupByPlugin.value = grouped;
    const items = sidebarContext.buildSidebarMenu();
    assert.equal(items.filter(item => item.header).map(item => item.header).join(','),
      [sidebar.SYSTEM_GROUP_KEY, sidebar.EXTENSION_GROUP_KEY, sidebar.SYSTEM_FUNCTIONS_GROUP_KEY].join(','));
    const groups = new Map();
    let current;
    for (const item of items) {
      if (item.header) { current = []; groups.set(item.header, current); }
      else current.push(item);
    }
    assert.equal(groups.get(sidebar.SYSTEM_FUNCTIONS_GROUP_KEY).map(item => item.to).join(','), '/config,/extension,/data');
    assert.ok(groups.get(sidebar.EXTENSION_GROUP_KEY).some(item => item.to === pluginView.to || item.children?.includes(pluginView)));
    assert.equal(groups.get(sidebar.SYSTEM_GROUP_KEY).map(item => item.to || item.value).join(','), '/welcome,/chat,custom-workbench,/inbox,/today-reminders,/platforms');
    const [all, saved, older] = items.find(item => item.value === 'custom-workbench').children;
    assert.equal(all.icon, 'mdi-apps');
    assert.equal(all.workbenchApp, undefined);
    assert.equal(saved.workbenchApp.icon, sidebarContext.customWorkbenchApps.value[0].icon);
    assert.equal(older.workbenchApp.id, 'older-app');
  }
  const { LAST_BOT_ROUTE_KEY, LAST_CHAT_ROUTE_KEY, resolveModeRoute } = navigation;
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [stubComponents(main.default), stubComponents(chatbox.default)],
  });
  for (const [path, name] of [['/inbox', 'Inbox'], ['/today-reminders', 'TodayReminders']]) {
    const page = router.resolve(path);
    assert.equal(page.name, name);
    assert.equal(page.meta.requiresAuth, true);
    assert.equal(page.meta.chatWorkspace, undefined);
    assert.ok(sidebar.default.some(item => item.to === path));
  }
  const connection = router.resolve({ name: 'FeishuEmployee' });
  assert.equal(connection.path, '/extension/feishu-employee');
  assert.equal(connection.meta.extensionTab, 'feishu-employee');
  assert.ok(connection.matched.some(record => record.path === '/extension'));
  assert.equal(connection.meta.requiresAuth, true);
  assert.equal(connection.params.conversationId, undefined);
  await router.push('/feishu-employee?source=bookmark#authorization');
  assert.equal(router.currentRoute.value.fullPath, '/extension/feishu-employee?source=bookmark#authorization');
  await router.push('/providers?type=embedding#models');
  assert.equal(router.currentRoute.value.fullPath, '/settings/providers?type=embedding#models');
  assert.equal(router.currentRoute.value.meta.settingsSection, 'providers');
  assert.ok(router.currentRoute.value.matched.some(record => record.name === 'Settings'));
  assert.equal(router.currentRoute.value.meta.requiresAuth, true);
  const cached = new Map();
  const previousStorage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: { getItem: (key) => cached.get(key) ?? null },
  });
  t.after(() => {
    if (previousStorage) Object.defineProperty(globalThis, 'sessionStorage', previousStorage);
    else delete globalThis.sessionStorage;
  });

  for (const base of ['/chat', '/chatbox']) {
    const onboarding = router.resolve(`${base}/onboarding?redirect=%2Fwelcome`);
    const models = router.resolve(`${base}/models?type=speech_to_text`);
    assert.equal(onboarding.meta.chatWorkspace, 'onboarding');
    assert.equal(models.meta.chatWorkspace, 'providers');
    assert.equal(onboarding.params.conversationId, undefined);
    assert.equal(models.params.conversationId, undefined);
    assert.equal(router.resolve(`${base}/saved-session`).params.conversationId, 'saved-session');
  }

  cached.set(LAST_BOT_ROUTE_KEY, '/welcome');
  for (const workspace of ['/chat/onboarding?redirect=%2Fwelcome', '/chat/models?type=speech_to_text']) {
    await router.push(workspace);
    await router.push(resolveModeRoute(router, 'bot'));
    cached.set(LAST_CHAT_ROUTE_KEY, workspace.slice('/chat/'.length));
    await router.push(resolveModeRoute(router, 'chat'));
    assert.equal(router.currentRoute.value.fullPath, '/chat');
    assert.equal(router.currentRoute.value.meta.chatWorkspace, 'chat');
  }

  cached.set(LAST_CHAT_ROUTE_KEY, 'saved-session?source=old-cache');
  await router.push(resolveModeRoute(router, 'chat'));
  assert.equal(router.currentRoute.value.fullPath, '/chat/saved-session');
  assert.equal(router.currentRoute.value.params.conversationId, 'saved-session');

  const { descriptor } = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8'));
  const program = ts.createSourceFile('chat.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const bindings = program.statements.filter(node =>
    ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration =>
      ['sidebarNavigation', 'pairedNavigation', 'isSidebarCollapsed'].includes(declaration.name.getText(program))) ||
    ts.isFunctionDeclaration(node) && node.name?.text === 'backToNavigation');
  function sidebarTop(node) {
    if (node.tag === 'div' && node.props?.some(prop => prop.name === 'class' && prop.value?.content === 'sidebar-top'))
      return node.loc.source;
    for (const child of node.children || []) {
      const found = sidebarTop(child);
      if (found) return found;
    }
  }
  assert.doesNotMatch(descriptor.template.content, /attentionTabs|attention-link/);
  const template = sidebarTop(descriptor.template.ast);
  assert.ok(template);
  const id = 'real-session/part one';
  cached.set(LAST_CHAT_ROUTE_KEY, encodeURIComponent(id));
  cached.set(LAST_BOT_ROUTE_KEY, '/config?section=profiles');
  for (const chatboxMode of [false, true]) for (const inSidebar of [false, true])
    for (const mobile of [false, true]) for (const collapsed of [false, true]) {
      const drawer = [];
      const context = vm.createContext({ computed, router, resolveModeRoute,
        props: { chatboxMode }, customizer: { chatNavigationInSidebar: inSidebar, chatSidebarCollapsed: collapsed },
        isMobile: ref(mobile), mobileDrawer: { SET: value => drawer.push(value) } });
      vm.runInContext(`${bindings.map(node => node.getText(program)).join('\n')}
        globalThis.binding = { props, sidebarNavigation, pairedNavigation, isSidebarCollapsed, backToNavigation };`, context);
      const view = createSSRApp({ template, setup: () => ({ ...context.binding,
        t: key => key, tm: key => key, isProviderWorkspace: false,
        toggleChatSidebar() {}, openProviderWorkspace() {}, startNewChat() { assert.fail('Returning must not create a chat'); },
      }) });
      view.config.compilerOptions.isCustomElement = tag => tag.startsWith('v-') || /^[A-Z]/.test(tag);
      const html = await renderToString(view);
      assert.equal((html.match(/aria-label="core.navigation.backToHome"/g) || []).length,
        Number(!chatboxMode && !inSidebar));
      // Models come from TMS, so the chat sidebar has no model settings entry.
      assert.doesNotMatch(html, /actions\.providerConfig|sidebar-provider-btn/);
      assert.equal((html.match(/mdi-home-outline/g) || []).length, Number(!chatboxMode && !inSidebar));
      assert.doesNotMatch(html, /mdi-robot/);
      assert.equal((html.match(/aria-label="core.navigation.backToNavigation"/g) || []).length,
        Number(!chatboxMode && inSidebar && mobile));
      if (!chatboxMode) {
        await router.push(`/chat/${encodeURIComponent(id)}`);
        await context.binding.backToNavigation();
        assert.equal(router.currentRoute.value.fullPath, '/config?section=profiles');
        assert.deepEqual(drawer, mobile ? [true] : []);
        await router.push(resolveModeRoute(router, 'chat'));
        assert.equal(router.currentRoute.value.params.conversationId, id);
      }
    }
});
