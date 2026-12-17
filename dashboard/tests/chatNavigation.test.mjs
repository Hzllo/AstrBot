import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, createSSRApp, ref } from 'vue';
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

test('leaving a ChatUI workspace restores ordinary chat or the last conversation', async (t) => {
  const vite = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, watch: null },
  });
  t.after(() => vite.close());
  const [main, chatbox, navigation] = await Promise.all([
    vite.ssrLoadModule('/src/router/MainRoutes.ts'),
    vite.ssrLoadModule('/src/router/ChatBoxRoutes.ts'),
    vite.ssrLoadModule('/src/router/chatNavigation.ts'),
  ]);
  const { LAST_BOT_ROUTE_KEY, LAST_CHAT_ROUTE_KEY, resolveModeRoute } = navigation;
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [stubComponents(main.default), stubComponents(chatbox.default)],
  });
  const connection = router.resolve({ name: 'FeishuEmployee' });
  assert.equal(connection.path, '/feishu-employee');
  assert.equal(connection.meta.requiresAuth, true);
  assert.equal(connection.params.conversationId, undefined);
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
