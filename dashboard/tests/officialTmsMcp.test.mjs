import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { createSSRApp, getCurrentInstance, h, ref, watch } from 'vue';
import { compileStyle, compileTemplate, parse } from 'vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';
import { parseIconCodepoints, scanUsedIcons } from '../scripts/subset-mdi-font.mjs';

const filename = '../src/components/extension/McpServersSection.vue';
const { descriptor } = parse(readFileSync(new URL(filename, import.meta.url), 'utf8'));
const ast = ts.createSourceFile('mcp.js', descriptor.script.content, ts.ScriptTarget.Latest, true);
const code = ast.statements.filter(node => !ts.isImportDeclaration(node)).map(node => node.getText(ast)).join('\n');
const plain = value => JSON.parse(JSON.stringify(value));
const response = data => ({ data: { status: 'ok', data } });
const tms = (extra = {}) => ({
  name: 'haulbot_tms', builtin: true, managed_by: 'tms', active: true,
  connected: true, state: 'ready', tools: ['tms_order_read', 'tms_order_write'], ...extra,
});
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const messages = locale => JSON.parse(readFileSync(new URL(
  `../src/i18n/locales/${locale}/features/tool-use.json`, import.meta.url,
), 'utf8').replace(/^\uFEFF/, ''));

function harness(list = async () => response([]), locale = 'zh-CN') {
  const authSession = ref({});
  const timers = new Map();
  const common = JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}/core/common.json`, import.meta.url), 'utf8').replace(/^\uFEFF/, ''));
  const context = {
    exports: {}, authSession, Date, McpServerDialog: {}, OutlinedActionListItem: {},
    mcpApi: { list },
    setTimeout: (callback, delay) => { const id = Symbol(); timers.set(id, { callback, delay }); return id; },
    clearTimeout: id => timers.delete(id), clearInterval() {},
    useI18n: () => ({ t: key => key.split('.').slice(2).reduce((value, part) => value?.[part], common) ?? key }),
    useModuleI18n: module => ({ tm: key => {
      if (module === 'features/memory') return `memory.${key}`;
      return key.split('.').reduce((value, part) => value?.[part], messages(locale)) || key;
    } }),
    useConfirmDialog: () => {},
    askForConfirmationDialog: async () => true,
    buildSearchQuery: value => value,
    matchesText: (value, query) => String(value ?? '').includes(query),
  };
  vm.runInNewContext(ts.transpileModule(code, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, context);
  const component = context.exports.default;
  const instance = { ...component.data(), ...component.setup(), authSession: authSession.value };
  for (const [key, method] of Object.entries(component.methods)) instance[key] = method.bind(instance);
  for (const [key, getter] of Object.entries(component.computed)) {
    Object.defineProperty(instance, key, { get: () => getter.call(instance) });
  }
  const stop = watch(authSession, value => {
    instance.authSession = value;
    component.watch.authSession.handler.call(instance);
  }, { flush: component.watch.authSession.flush });
  const close = () => { stop(); component.unmounted.call(instance); };
  return { instance, component, context, authSession, timers, close };
}

async function render(component, servers, keys = [], data = {}) {
  const compiled = compileTemplate({ source: descriptor.template.content, filename: 'Mcp.vue', id: 'mcp', ssr: true, ssrCssVars: [] });
  assert.deepEqual(compiled.errors, []);
  const scope = { exports: {}, require: createRequire(import.meta.url) };
  vm.runInNewContext(ts.transpileModule(compiled.code, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, scope);
  const pass = { setup: (_props, { slots }) => () => h('div', [
    slots.activator?.({ props: {} }), slots.default?.({ isActive: ref(true) }),
  ]) };
  const app = createSSRApp({
    ...component,
    ssrRender: scope.exports.ssrRender,
    data: () => ({ ...component.data(), mcpServers: servers, ...data }),
    components: {
      McpServerDialog: { render: () => null },
      OutlinedActionListItem: {
        props: ['title'], setup: (props, { slots }) => {
          keys.push(getCurrentInstance().vnode.key);
          return () => h('article', [h('h3', props.title), ...Object.values(slots).map(slot => slot())]);
        },
      },
    },
  });
  for (const name of new Set([...descriptor.template.content.matchAll(/<(v-[\w-]+)/g)].map(match => match[1]))) {
    app.component(name, pass);
  }
  return renderToString(app);
}

test('one pair of accessible sync and add controls stays in the toolbar for empty, filtered and batch-selection lists', async () => {
  const app = harness();
  const manual = { name: 'manual', tools: [] };
  for (const [servers, data] of [
    [[], {}], [[tms()], {}], [[manual, tms()], {}],
    [[manual], { mcpSearch: 'no-match' }],
    [[manual, tms()], { batchSelectionEnabled: true, selectedMcpServerNames: ['manual'] }],
  ]) {
    const html = await render(app.component, servers, [], data);
    assert.match(html, /class="mcp-list-header"/);
    assert.equal([...html.matchAll(/icon="mdi-sync"/g)].length, 1);
    assert.equal([...html.matchAll(/icon="mdi-plus"/g)].length, 1);
    for (const action of ['sync', 'add']) {
      assert.ok(html.includes(`aria-label="${messages('zh-CN').mcpServers.buttons[action]}"`));
    }
    if (servers.length === 0) {
      assert.ok(html.includes(messages('zh-CN').mcpServers.empty));
      assert.doesNotMatch(html, /mdi-select-multiple/);
    }
    if (data.mcpSearch) assert.ok(html.includes(messages('zh-CN').mcpServers.noSearchResult));
    if (data.batchSelectionEnabled) {
      assert.ok(html.includes(messages('zh-CN').mcpServers.cancel));
      assert.match(html, /mdi-delete-outline/);
    }
  }
  const compiled = compileTemplate({ source: descriptor.template.content, filename: 'Mcp.vue', id: 'mcp' });
  assert.deepEqual(compiled.errors, []);
  const hasClass = (node, name) => node.props?.some(prop => prop.name === 'class' && prop.value?.content.split(/\s+/).includes(name));
  function* elements(node, ancestors = []) {
    if (node.type === 1) yield { node, ancestors };
    for (const child of [...(node.children || []), ...(node.branches || [])]) {
      if (typeof child === 'object') yield* elements(child, [...ancestors, node]);
    }
  }
  const nodes = [...elements(compiled.ast)];
  const stacks = nodes.filter(({ node }) => hasClass(node, 'mcp-fab-stack'));
  assert.equal(stacks.length, 1);
  assert.ok(stacks[0].ancestors.some(node => hasClass(node, 'mcp-list-actions')));
  assert.ok(stacks[0].ancestors.some(node => hasClass(node, 'mcp-list-header')));
  assert.equal(stacks[0].ancestors.some(node => node.type === 9 || node.type === 11), false);
  const handlers = { 'mdi-sync': 'showSyncMcpServerDialog = true', 'mdi-plus': 'openServerDialog()' };
  for (const { node } of nodes.filter(({ node }) => node.tag === 'v-btn' && hasClass(node, 'mcp-fab'))) {
    const icon = node.props.find(prop => prop.name === 'icon').value.content;
    const click = node.props.find(prop => prop.name === 'on' && prop.arg?.content === 'click');
    assert.equal(click.exp.loc.source, handlers[icon]);
  }
  app.close();
});

test('the existing narrow-screen breakpoint puts actions in normal flow and desktop actions stay below dialog scrims', () => {
  const style = compileStyle({ source: descriptor.styles[0].content, filename: 'Mcp.vue', id: 'mcp' });
  assert.deepEqual(style.errors, []);
  const rules = [];
  style.rawResult.root.walkRules(rule => { if (rule.selector === '.mcp-fab-stack') rules.push(rule); });
  const declarations = rule => Object.fromEntries(rule.nodes.filter(node => node.type === 'decl').map(node => [node.prop, node.value]));
  const desktop = rules.find(rule => rule.parent.type === 'root');
  const narrow = rules.find(rule => rule.parent.type === 'atrule' && rule.parent.name === 'media');
  assert.equal(declarations(desktop).position, 'fixed');
  assert.equal(declarations(desktop).display, 'flex');
  assert.equal(declarations(narrow).position, 'static');
  assert.equal(declarations(narrow)['flex-direction'], 'row');
  assert.equal(declarations(narrow)['flex-wrap'], 'wrap');
  assert.equal(declarations(narrow)['z-index'], 'auto');
  assert.equal(declarations(narrow).right, 'auto');
  assert.equal(declarations(narrow).bottom, 'auto');
  for (const selector of ['.mcp-list-header', '.mcp-search-wrap', '.mcp-list-actions']) {
    assert.ok(narrow.parent.nodes.some(rule => rule.selector === selector));
  }
  const overlay = readFileSync(new URL('../node_modules/vuetify/lib/components/VOverlay/VOverlay.mjs', import.meta.url), 'utf8');
  const overlayZIndex = Number(overlay.match(/zIndex:\s*\{[\s\S]*?default:\s*(\d+)/)[1]);
  assert.ok(Number(declarations(desktop)['z-index']) < overlayZIndex);
});

test('tool dialogs reuse the common close translation and official TMS uses an already selected icon', async () => {
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const app = harness(undefined, locale);
    const common = JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}/core/common.json`, import.meta.url), 'utf8').replace(/^\uFEFF/, ''));
    const html = await render(app.component, [tms()]);
    assert.ok(html.includes(common.close));
    assert.equal(app.instance.getServerConfigIcon(tms()), 'mdi-server-network');
    app.close();
  }
  const existing = scanUsedIcons([new URL('../src/views/extension/PluginWorkspacePage.vue', import.meta.url)]);
  assert.ok(existing.has('mdi-server-network'));
  const font = readFileSync(new URL('../node_modules/@mdi/font/css/materialdesignicons.css', import.meta.url), 'utf8');
  assert.ok(parseIconCodepoints(font).has('mdi-server-network'));
});

test('official TMS requires strict builtin identity and both ready and connected, with only string tool names', async () => {
  const app = harness();
  const normalize = app.context.officialTmsView;
  assert.equal(app.context.isOfficialTms(tms()), true);
  for (const server of [tms({ builtin: false }), tms({ builtin: 'true' }), tms({ name: 'custom' })]) {
    assert.equal(app.context.isOfficialTms(server), false);
  }
  const tools = ['tms_read', 'tms_create', 'tms_update', 'tms_delete', 'custom:write'];
  assert.deepEqual(plain(normalize(tms({ tools })).tools), tools);
  for (const tools of [[], undefined, null, 'read', [null], ['read', { name: 'write' }]]) {
    assert.deepEqual(plain(normalize(tms({ tools })).tools), []);
  }
  for (const state of ['signed_out', 'connecting', 'unavailable', 'expired']) {
    const server = normalize(tms({ state, connected: false }));
    assert.equal(server.state, state);
    assert.equal(server.connected, false);
    assert.deepEqual(plain(server.tools), []);
    assert.equal(normalize(tms({ state, connected: true })).state, 'unavailable');
  }
  for (const extra of [
    { state: 'ready', connected: false }, { connected: 'true' }, { connected: 1 },
    { connected: undefined }, { state: 'unknown' }, { state: undefined },
  ]) {
    const server = normalize(tms(extra));
    assert.equal(server.state, 'unavailable');
    assert.equal(server.connected, false);
    assert.deepEqual(plain(server.tools), []);
  }
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    assert.deepEqual(Object.keys(messages(locale).officialTms.states).sort(),
      ['connecting', 'expired', 'ready', 'signed_out', 'unavailable']);
  }
  app.close();
});

test('list envelope preserves manual and memory entries and places TMS beside memory without configuration or error details', async () => {
  const manual = { name: 'custom', transport: 'stdio', command: 'node', args: ['custom.mjs'], connected: true, tools: ['custom_tool'] };
  const memory = { name: 'haulbot_memory', builtin: true, connected: true, state: 'ready', tools: ['memory_read'] };
  const app = harness(async () => response([manual, tms({
    url: 'PRIVATE_ADDRESS', token: 'PRIVATE_TOKEN', env: { SECRET: 'PRIVATE_ENV' }, errlogs: 'PRIVATE_ERROR',
  }), memory]));
  await app.instance.getServers();
  assert.deepEqual(plain(app.instance.mcpServers.map(server => server.name)), ['custom', 'haulbot_memory', 'haulbot_tms']);
  assert.equal(app.instance.mcpServers[0], manual);
  assert.equal(app.instance.mcpServers[1], memory);
  const official = app.instance.mcpServers[2];
  assert.equal(app.instance.serverTitle(official), '官方 TMS');
  assert.equal(app.instance.getServerConfigSummary(official), '由 TMS 账号管理');
  assert.equal(app.instance.selectableMcpServers.length, 1);
  for (const action of ['openServerDialog', 'editServer', 'updateServerStatus', 'deleteServer']) {
    await app.instance[action](official);
  }
  assert.equal(app.instance.showMcpServerDialog, false);
  const html = await render(app.component, [official]);
  assert.match(html, /官方 TMS/);
  assert.match(html, /就绪/);
  assert.match(html, /tms_order_read/);
  assert.match(html, /tms_order_write/);
  assert.doesNotMatch(html, /PRIVATE_|memory\.mcp\.manage|to="\/memory"|mdi-delete-outline|mdi-lan-disconnect/);
  const existing = await render(app.component, [manual, memory]);
  assert.match(existing, /memory\.mcp\.manage/);
  assert.match(existing, /title="stdio"/);
  assert.equal(app.instance.getServerConfigSummary({ ...manual, transport: undefined }), 'node custom.mjs');
  assert.match(existing, /mdi-delete-outline/);
  for (const state of ['signed_out', 'connecting', 'unavailable', 'expired']) {
    const html = await render(app.component, [app.context.officialTmsView(tms({ state, connected: false }))]);
    assert.match(html, new RegExp(messages('zh-CN').officialTms.states[state]));
    assert.doesNotMatch(html, /tms_order_|就绪/);
  }
  app.close();
});

test('same-name manual and official TMS have separate keys and only the manual server is managed by its original name', async () => {
  const builtin = tms();
  let manual = { name: 'haulbot_tms', builtin: false, active: false, connected: false, tools: ['manual_read'], transport: 'stdio' };
  const app = harness(async () => response([...(manual ? [manual] : []), builtin]));
  const calls = [];
  const settle = () => new Promise(resolve => setImmediate(resolve));
  Object.assign(app.context.mcpApi, {
    setEnabled: async (name, active) => {
      calls.push(['enabled', name, active]);
      manual.active = active;
      manual.connected = active;
      return response(null);
    },
    update: async (name, config) => { calls.push(['update', name, plain(config)]); return response(null); },
    test: async (name, config) => { calls.push(['test', name, plain(config)]); return response(['manual_read']); },
    delete: async name => { calls.push(['delete', name]); manual = null; return response(null); },
    create: async config => {
      calls.push(['create', plain(config)]);
      manual = { ...config, builtin: false, connected: false };
      return response(null);
    },
  });
  await app.instance.getServers();
  const official = app.instance.mcpServers.find(server => server.builtin === true);
  assert.equal(app.instance.serverTitle(manual), 'haulbot_tms');
  assert.equal(app.instance.serverTitle(official), '官方 TMS');
  const keys = [];
  const html = await render(app.component, app.instance.mcpServers, keys, {
    batchSelectionEnabled: true, selectedMcpServerNames: ['haulbot_tms'],
  });
  assert.deepEqual(keys, ['manual:haulbot_tms', 'builtin:haulbot_tms']);
  assert.equal(new Set(keys).size, 2);
  const cards = [...html.matchAll(/<article class="([^"]*)"/g)].map(match => match[1]);
  assert.deepEqual(cards, ['mcp-server-list-item--selected', '']);
  app.instance.updateServerStatus(manual);
  await settle();
  assert.equal(manual.active, true);
  app.instance.updateServerStatus(manual);
  await settle();
  assert.equal(manual.active, false);
  assert.deepEqual(calls.slice(0, 2), [['enabled', 'haulbot_tms', true], ['enabled', 'haulbot_tms', false]]);
  assert.equal(builtin.connected, true);
  app.instance.editServer(manual);
  assert.equal(app.instance.editingServer, manual);
  await app.instance.saveServer('ignored-ui-name', { command: 'node' });
  await app.instance.testServerConnection('haulbot_tms', { command: 'node' });
  assert.deepEqual(calls.slice(2), [
    ['update', 'haulbot_tms', { command: 'node', active: false }],
    ['test', 'haulbot_tms', { command: 'node' }],
  ]);
  const beforeBuiltinActions = calls.length;
  for (const action of ['openServerDialog', 'editServer', 'updateServerStatus', 'deleteServer']) {
    await app.instance[action](official);
  }
  app.instance.editingServer = official;
  await app.instance.saveServer('haulbot_tms', {});
  await app.instance.testServerConnection('haulbot_tms', {});
  assert.equal(calls.length, beforeBuiltinActions);
  await app.instance.deleteServer(manual);
  await settle();
  assert.equal(app.instance.mcpServers.length, 1);
  assert.equal(app.instance.mcpServers[0].builtin, true);
  assert.equal(app.instance.selectableMcpServers.length, 0);
  app.instance.toggleSelectAll();
  app.instance.confirmBatchDelete();
  assert.equal(app.instance.batchDeleteTargets.length, 0);
  app.instance.openServerDialog();
  await app.instance.saveServer('haulbot_tms', { command: 'node' });
  await settle();
  assert.equal(app.instance.selectableMcpServers.length, 1);
  app.instance.toggleSelectAll();
  app.instance.confirmBatchDelete();
  await app.instance.deleteSelectedMcpServers();
  assert.deepEqual(calls.slice(-3), [
    ['delete', 'haulbot_tms'], ['create', { command: 'node', active: true, name: 'haulbot_tms' }], ['delete', 'haulbot_tms'],
  ]);
  assert.equal(app.instance.mcpServers.length, 1);
  assert.equal(app.instance.mcpServers[0].builtin, true);
  assert.deepEqual(plain(app.instance.mcpServers[0].tools), ['tms_order_read', 'tms_order_write']);
  app.close();
});

test('connecting TMS refreshes serially until ready and stale timers cannot restart polling', async () => {
  const pending = [];
  const app = harness(() => {
    const request = deferred();
    pending.push(request);
    return request.promise;
  });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const timer = delay => {
    assert.equal(app.timers.size, 1);
    const [next] = app.timers.values();
    assert.equal(next.delay, delay);
    return next.callback;
  };
  const connecting = tms({ state: 'connecting', connected: false });
  app.component.mounted.call(app.instance);
  pending[0].resolve(response([connecting]));
  await settle();
  const retry = timer(2000);
  retry();
  retry();
  assert.equal(pending.length, 2);
  assert.equal(app.timers.size, 0);
  pending[1].resolve(response([tms()]));
  await settle();
  assert.deepEqual(plain(app.instance.mcpServers[0].tools), tms().tools);
  timer(30000)();
  app.authSession.value = {};
  pending[2].resolve(response([connecting]));
  await settle();
  assert.equal(app.timers.size, 0);
  pending[3].resolve(response([connecting]));
  await settle();
  const stale = timer(2000);
  app.authSession.value = null;
  stale();
  assert.equal(app.timers.size, 0);
  app.authSession.value = {};
  pending[4].resolve(response([connecting]));
  await settle();
  const afterLeave = timer(2000);
  app.close();
  afterLeave();
  assert.equal(app.timers.size, 0);
  assert.equal(pending.length, 5);
});

test('fast refresh is bounded and exclusive to a connecting official TMS', async () => {
  const connecting = tms({ state: 'connecting', connected: false });
  let server = connecting;
  const app = harness(async () => response([server]));
  const delay = () => app.timers.values().next().value.delay;
  await app.instance.getServers();
  for (let i = 0; i < 15; i++) {
    assert.equal(delay(), 2000);
    app.timers.values().next().value.callback();
    await new Promise(resolve => setImmediate(resolve));
  }
  assert.equal(delay(), 30000);
  for (server of [tms(), { ...connecting, builtin: false }, { ...connecting, state: 'unavailable' }]) {
    await app.instance.getServers();
    assert.equal(delay(), 30000);
  }
  app.close();
});

test('account replacement, logout, expiry and unmount clear tools and reject late results and errors', async () => {
  const pending = [];
  const app = harness(() => { const request = deferred(); pending.push(request); return request.promise; });
  app.instance.mcpServers = [app.context.officialTmsView(tms())];
  const old = app.instance.getServers();
  app.authSession.value = {};
  assert.equal(app.instance.mcpServers[0].state, 'connecting');
  assert.equal(app.instance.mcpServers[0].tools.length, 0);
  pending[1].resolve(response([tms({ tools: ['new_account_write'] })]));
  await Promise.resolve(); await Promise.resolve();
  pending[0].resolve(response([tms({ tools: ['old_account_read'] })]));
  await old;
  assert.deepEqual(plain(app.instance.mcpServers[0].tools), ['new_account_write']);
  const lateError = app.instance.getServers();
  app.authSession.value = null;
  assert.equal(app.instance.mcpServers[0].state, 'signed_out');
  assert.equal(app.instance.mcpServers[0].tools.length, 0);
  pending[2].reject(new Error('PRIVATE_ERROR'));
  await lateError;
  assert.equal(app.instance.save_message_snack, false);
  app.authSession.value = { expiresAt: new Date(Date.now() - 1000).toISOString() };
  assert.equal(app.instance.mcpServers[0].state, 'expired');
  assert.equal(pending.length, 3);
  app.authSession.value = { expiresAt: new Date(Date.now() + 10000).toISOString() };
  assert.equal(app.timers.size, 1);
  pending[3].resolve(response([tms()]));
  await Promise.resolve(); await Promise.resolve();
  const afterUnmount = app.instance.getServers();
  app.close();
  assert.equal(app.timers.size, 0);
  pending[4].resolve(response([tms({ tools: ['late_after_unmount'] })]));
  await afterUnmount;
  assert.deepEqual(plain(app.instance.mcpServers[0].tools), ['tms_order_read', 'tms_order_write']);
});

test('expiry timer clears tools without waiting for polling and newer polls supersede older polls', async () => {
  const pending = [];
  const app = harness(() => { const request = deferred(); pending.push(request); return request.promise; });
  app.authSession.value = { expiresAt: new Date(Date.now() + 10000).toISOString() };
  const newer = app.instance.getServers();
  pending[1].resolve(response([tms({ tools: ['latest_write'] })]));
  await newer;
  pending[0].resolve(response([tms()]));
  await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(plain(app.instance.mcpServers[0].tools), ['latest_write']);
  const now = Date.now;
  Date.now = () => now() + 11000;
  try { [...app.timers.values()][0].callback(); } finally { Date.now = now; }
  assert.equal(app.instance.mcpServers[0].state, 'expired');
  assert.equal(app.instance.mcpServers[0].tools.length, 0);
  app.close();
});

test('list failures and malformed envelopes remove old tools without rendering error payloads', async () => {
  for (const result of [
    { data: { status: 'error', message: 'PRIVATE_ERROR' } },
    { data: { status: 'unknown', data: [tms()] } },
    { data: { status: 'ok', data: {} } },
    new Error('PRIVATE_ADDRESS'),
  ]) {
    const app = harness(async () => { if (result instanceof Error) throw result; return result; });
    app.instance.mcpServers = [app.context.officialTmsView(tms())];
    await app.instance.getServers();
    assert.equal(app.instance.mcpServers[0].state, 'unavailable');
    assert.equal(app.instance.mcpServers[0].tools.length, 0);
    assert.equal(app.instance.save_message, messages('zh-CN').officialTms.requestFailed);
    app.close();
  }
});
