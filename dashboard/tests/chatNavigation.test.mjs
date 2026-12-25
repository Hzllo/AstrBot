import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, createSSRApp, effectScope, nextTick, reactive, ref, watch } from 'vue';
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
  assert.match(chat, /<ChatPendingItems[^>]*>[\s\S]*?<ChatInput/);
  assert.match(part('ChatPendingItems').styles[0].content, /\.chat-pending\s*\{[^}]*pointer-events:\s*auto/);
  assert.equal((chat.match(/:show-session-permission="!props.chatboxMode"/g) || []).length, 2);
  assert.match(part('ChatInput').template.content, /<Mic [^>]*\/>[\s\S]*?<SessionPermissionMenu [^>]*\/>\s*<\/div>/);
  assert.doesNotMatch(part('ChatToolbarContext').template.content, /SessionPermissionMenu/);
});

test('an inbox update during chat refreshes the current conversation after streaming ends', async (t) => {
  const script = parse(readFileSync(new URL('../src/components/chat/Chat.vue', import.meta.url), 'utf8')).descriptor.scriptSetup.content;
  const source = script.match(/const attention = useAttentionStore\(\);\s*watch\([\s\S]*?\n\);/)[0];
  const item = reactive({ id: 'question', kind: 'task', session_id: 'room', version: 1 });
  const props = reactive({ active: true });
  const running = ref(false);
  const loaded = [];
  const scope = effectScope();
  t.after(() => scope.stop());
  scope.run(() => vm.runInNewContext(ts.transpile(source), {
    watch, props, currSessionId: ref('room'), loadedSessions: { room: true },
    currentBotSession: ref({ sessionId: 'room', employee: true }),
    isSessionRunning: () => running.value, useAttentionStore: () => ({ items: [item] }),
    loadSessionMessages: (...args) => loaded.push(args),
  }));
  running.value = true;
  item.version++;
  await nextTick();
  assert.equal(loaded.length, 0);
  running.value = false;
  await nextTick();
  assert.deepEqual(loaded, [['room', true, false, true]]);
  props.active = false;
  item.version++;
  await nextTick();
  assert.equal(loaded.length, 1);
  props.active = true;
  await nextTick();
  assert.equal(loaded.length, 2);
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
    customWorkbenchApps: { value: [{ id: 'saved-app', name: 'My app' }] },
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
