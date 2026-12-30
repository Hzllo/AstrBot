import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import * as vue from 'vue';
import { compileScript, compileTemplate, parse } from 'vue/compiler-sfc';
import { createMemoryHistory, createRouter, RouterView, useRoute } from 'vue-router';

const source = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');

function evaluate(code, imports, globals = {}) {
  const scope = { exports: {}, ...globals, require(name) {
    assert.ok(name in imports, `Unexpected unit dependency: ${name}`);
    return imports[name];
  } };
  vm.runInNewContext(ts.transpileModule(code, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, scope);
  return scope.exports;
}

function find(node, predicate) {
  if (predicate(node)) return node;
  for (const child of node.children || []) {
    const match = find(child, predicate);
    if (match) return match;
  }
}

// A Vue renderer host exercises Teleport mount/update/unmount without a browser or server.
function rendererHost() {
  const node = (tag, text = '') => ({ tag, text, children: [], props: {}, style: {}, parent: null,
    getBoundingClientRect: () => ({ width: 640 }), scrollIntoView() {}, focus() {} });
  const body = node('body');
  const missingTargets = [];
  const remove = child => {
    if (child.parent) child.parent.children.splice(child.parent.children.indexOf(child), 1);
    child.parent = null;
  };
  const renderer = vue.createRenderer({
    createElement: node, createText: text => node('#text', text), createComment: text => node('#comment', text),
    setText: (element, text) => { element.text = text; },
    setElementText: (element, text) => { element.text = text; element.children = []; },
    parentNode: element => element.parent,
    nextSibling: element => element.parent?.children[element.parent.children.indexOf(element) + 1] || null,
    patchProp: (element, key, _previous, value) => { element.props[key] = value; },
    insert(child, parent, anchor = null) {
      assert.ok(parent, 'A Teleport destination must exist before insertion');
      remove(child);
      const index = anchor ? parent.children.indexOf(anchor) : parent.children.length;
      assert.ok(index >= 0, 'The insertion anchor must belong to its parent');
      parent.children.splice(index, 0, child);
      child.parent = parent;
    },
    remove,
    querySelector(selector) {
      const target = selector === 'body' ? body : find(body, element => element.props.id === selector.slice(1));
      if (!target) missingTargets.push(selector);
      return target;
    },
  });
  return { renderer, body, missingTargets };
}

const settle = async () => { await vue.nextTick(); await new Promise(setImmediate); await vue.nextTick(); };
const hasClass = name => element => String(element.props.class || '').split(' ').includes(name);

for (const name of ['ChatDetail', 'ChatBoxDetail']) test(`${name} keeps the same editor and files across thread moves until the item or login changes`, async t => {
  const { renderer, body, missingTargets } = rendererHost();
  const route = { name, params: { conversationId: 'room' } };
  const { useAttentionStore } = evaluate(source('stores/attention.ts'), {
    vue, pinia: { defineStore: (_, setup) => () => vue.reactive(setup()) },
    'vue-router': { useRoute: () => route }, '@/api/v1': {}, '@/api/http': {},
  });
  const center = useAttentionStore();
  const question = { id: 'question', title: 'Question', kind: 'task', status: 'needs_you', version: 1,
    session_id: 'room', thread_id: 'one', expires: 20, suggestions: [] };
  center.items = [question];
  const cleared = [];
  const imports = {
    vue, 'vue-router': { useRouter: () => ({}) }, '@/stores/attention': { useAttentionStore: () => center },
    '@lucide/vue': new Proxy({}, { get: () => () => vue.h('svg') }),
    '@/i18n/composables': { useI18n: () => ({ t: key => key }), useModuleI18n: () => ({ tm: key => key }) },
    './inboxPresentation': { inboxPresentation: item => ({ title: item.title, fields: [] }) },
    '@/composables/useMediaHandling': { useMediaHandling() {
      const stagedFiles = vue.ref([]);
      return { stagedFiles, activeUploadViews: vue.ref([]), failedUploadViews: vue.ref([]),
        processAndUploadFile: file => stagedFiles.value.push({ attachment_id: file.name, original_name: file.name }),
        clearStaged: () => cleared.push(stagedFiles.value.map(file => file.original_name)) };
    } },
  };
  const component = name => {
    const { descriptor } = parse(source(`components/chat/${name}.vue`));
    return evaluate(compileScript(descriptor, { id: name, inlineTemplate: true }).content, imports).default;
  };
  imports['./InboxCard.vue'] = { default: component('InboxCard') };
  const Pending = component('ChatPendingItems');
  const app = renderer.createApp({ setup: () => () => vue.h('main', {}, [
    vue.h('parent', {}, [vue.h(Pending, { inbox: center.chat })]),
    center.thread && vue.h('thread', {}, [vue.h(Pending, { inbox: center.thread })]),
  ]) });
  const threadTargets = vue.shallowReactive(new Map());
  app.provide('threadPendingTargets', threadTargets);
  for (const tag of ['v-textarea', 'v-btn', 'v-spacer', 'v-progress-circular'])
    app.component(tag, (props, { slots }) => vue.h(tag, props, slots.default?.()));
  const errors = [];
  app.config.warnHandler = warning => errors.push(warning);
  app.config.errorHandler = error => errors.push(error);
  app.mount(body);
  t.after(() => {
    app.unmount();
    assert.deepEqual(errors, []);
    assert.deepEqual(missingTargets, []);
    assert.equal(threadTargets.size, 0);
    assert.equal(cleared.length, 4, 'each editor releases its files exactly once');
  });
  await settle();
  const panel = tag => find(body, node => node.tag === tag);
  const editor = root => find(root, node => node.tag === 'v-textarea');
  const attachment = root => find(root, node => String(node.text).includes('notes.pdf'));
  const original = editor(panel('parent'));
  original.props['onUpdate:modelValue']('Keep this draft');
  find(body, hasClass('editor')).props.onPaste({ stopPropagation() {}, preventDefault() {},
    clipboardData: { files: [{ name: 'notes.pdf' }] } });
  await settle();
  assert.equal(original.props.modelValue, 'Keep this draft');
  assert.ok(attachment(panel('parent')));
  for (const [thread, location] of [['one', 'thread'], ['two', 'parent'], ['one', 'thread'], [undefined, 'parent']]) {
    center.openThreadId = thread;
    await settle();
    assert.equal(editor(panel(location)).props.modelValue, 'Keep this draft');
    assert.equal(editor(panel(location)), original);
    assert.ok(attachment(panel(location)));
    assert.deepEqual(cleared, []);
  }
  center.openThreadId = 'one';
  await settle();
  center.items.push({ ...question, id: 'urgent', title: 'Urgent', expires: 10 });
  await settle();
  assert.equal(find(panel('thread'), hasClass('subject')).text, 'Urgent');
  center.items = [{ ...question, version: 2 }];
  await settle();
  assert.equal(editor(panel('thread')).props.modelValue, '');
  assert.equal(cleared.length, 2);
  assert.deepEqual(cleared.flat(), ['notes.pdf']);
  editor(panel('thread')).props['onUpdate:modelValue']('Previous login');
  await settle();
  center.reset('other');
  center.items = [{ ...question, version: 2 }];
  await settle();
  assert.equal(editor(panel('thread')).props.modelValue, '');
  center.openThreadId = undefined;
  await settle();
});

async function mountChatLayout(t, initialPath, mobile = false, messages = []) {
  const { renderer, body, missingTargets } = rendererHost();
  const document = { getElementById: id => find(body, element => element.props.id === id) };
  const runtime = { ...vue, Transition: vue.BaseTransition };
  const display = vue.reactive({ smAndDown: mobile, width: mobile ? 375 : 1440 });
  const customizer = vue.reactive({
    chatNavigationInSidebar: true, chatSidebarCollapsed: true, chatSidebarWidth: 245,
  });
  const preferences = { global: {}, sessions: {} };
  const { useChatWorkbench } = evaluate(source('composables/useChatWorkbench.ts'), {
    vue: runtime,
    '@/utils/chatViews': { workbenchKey: Symbol('unit-workbench'), workbenchBrowserKey: Symbol() },
    '@/api/http': {},
    '@/composables/useCustomWorkbenchApps': {},
    '@/utils/chatPreferences': { chatPreferences: update => { update?.(preferences); return preferences; } },
    '@/utils/chatConfigBinding': { getStoredDashboardUsername: () => 'unit-user' },
  });
  const emptyView = { setup: () => () => vue.h('div') };
  const { descriptor: workbench } = parse(source('components/chat/ChatWorkbench.vue'));
  const ChatWorkbench = evaluate(compileScript(workbench, { id: 'workbench-unit', inlineTemplate: true }).content, {
    vue: runtime,
    './chatPanelTransition.css': {},
    vuetify: { useDisplay: () => vue.toRefs(display) },
    '@lucide/vue': Object.fromEntries(['File', 'Maximize2', 'Minimize2', 'PanelRightClose', 'Plus', 'X']
      .map(name => [name, emptyView])),
    '@/i18n/composables': {
      useI18n: () => ({ locale: vue.ref('zh-CN') }),
      useModuleI18n: () => ({ tm: key => key }),
    },
    '@/utils/pluginI18n': { resolvePluginViewText: (_i18n, _locale, metadata) => metadata.title || metadata.name },
    '@/api/http': { fetchWithAuth: async () => ({ ok: true, json: async () => ({ data: [] }) }) },
    '@/composables/useCustomWorkbenchApps': { workbenchSaveCount: vue.ref(0) },
    './WorkbenchLauncher.vue': { default: emptyView },
    '@/components/plugins/PluginViewFrame.vue': { default: emptyView },
    './message_list_comps/PluginViewCard.vue': { default: emptyView },
  }, { document, AbortSignal }).default;

  const { descriptor: chat } = parse(source('components/chat/Chat.vue'));
  const root = find(chat.template.ast, node => node.tag === 'div');
  const drawer = find(root, node => node.tag === 'v-navigation-drawer');
  const mainArea = find(root, node => node.tag === 'main');
  const stack = find(mainArea, node => node.props?.some(prop => prop.value?.content === 'conversation-stack'));
  const launcher = find(chat.template.ast, node => node.tag === 'Teleport');
  const panel = find(chat.template.ast, node => node.tag === 'ChatWorkbench');
  assert.ok(root && drawer && mainArea && stack && launcher && panel);
  const opening = node => node.loc.source.slice(0, node.loc.source.indexOf('>') + 1)
    .replace(/\s+v-else(?=\s|>)/, '');
  const layoutNames = ['sidebarNavigation', 'pairedNavigation', 'sidebarMaxWidth', 'sidebarWidth', 'isSidebarCollapsed'];
  const program = ts.createSourceFile('Chat.ts', chat.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const layoutDeclarations = program.statements.filter(node => ts.isVariableStatement(node) &&
    node.declarationList.declarations.some(declaration => layoutNames.includes(declaration.name.getText(program))));
  assert.equal(layoutDeclarations.length, layoutNames.length);
  const widths = ts.createSourceFile('customizer.ts', source('stores/customizer.ts'), ts.ScriptTarget.Latest, true);
  const widthDeclarations = widths.statements.filter(node =>
    ts.isVariableStatement(node) && node.declarationList.declarations.some(declaration =>
      declaration.name.getText(widths) === 'CHAT_SIDEBAR_WIDTH') ||
    ts.isFunctionDeclaration(node) && node.name?.text === 'chatSidebarWidthFor');
  const widthBindings = evaluate(widthDeclarations.map(node => node.getText(widths)).join('\n'), {});
  // Include the real content boundary and drawer bindings; messaging children are outside this unit.
  const compiled = compileTemplate({ id: 'chat-layout-unit', filename: 'Chat.vue',
    source: `${opening(root)}${opening(drawer)}</v-navigation-drawer>${opening(mainArea)}${opening(stack)}
      ${launcher.loc.source}<section class="messages-panel"><p v-for="message in messages" :key="message">{{ message }}</p></section>
      <section class="composer-shell"><textarea aria-label="Unit message" /><button type="button">Unit send</button></section>
      </div></main>${panel.loc.source}</div>`,
    compilerOptions: { isCustomElement: tag => tag === 'v-navigation-drawer' } });
  assert.deepEqual(compiled.errors, []);
  const { render } = evaluate(compiled.code, { vue: runtime });
  const ChatSurface = {
    props: { chatboxMode: Boolean, active: { type: Boolean, default: true } },
    components: { ChatWorkbench, PanelRightOpen: emptyView }, render,
    setup(props) {
      const route = useRoute();
      const isMobile = vue.toRef(display, 'smAndDown');
      const isOnboardingWorkspace = vue.computed(() => route.meta.chatWorkspace === 'onboarding');
      const layout = evaluate(`${layoutDeclarations.map(node => node.getText(program)).join('\n')}
        exports.bindings = { ${layoutNames.join(', ')} };`, {}, {
        props, customizer, isMobile, isOnboardingWorkspace, computed: vue.computed,
        viewportWidth: vue.toRef(display, 'width'), ...widthBindings,
      }).bindings;
      const currSessionId = vue.computed(() => route.params.conversationId || '');
      const chatHeader = vue.reactive({ workbenchWidth: null });
      const { state, closeTab, openPage } = useChatWorkbench(currSessionId, vue.toRef(chatHeader, 'workbenchWidth'));
      return { props, currSessionId, chatHeader, workbench: state, ...layout, ...widthBindings,
        isMobile, isOnboardingWorkspace, messages, isEmptyChat: messages.length === 0,
        mobileDrawer: { open: false }, sidebarResizing: false, dragEvents: {}, threadPanelVisible: false, refsSidebarOpen: false,
        workbenchVisible: vue.computed(() => Boolean(state.value?.open)), isDark: false,
        tm: key => key, closeWorkbenchTab: closeTab, openWorkbenchPage: openPage };
    },
  };
  const FullLayout = { setup() {
    const Chat = vue.defineAsyncComponent(async () => ChatSurface);
    const route = useRoute();
    return () => vue.h('main', { class: 'unit-full-layout' }, [
      vue.h('header', [vue.h('div', { id: 'chat-workbench-header' })]),
      route.meta.chatWorkspace ? vue.h(Chat) : vue.h(RouterView),
    ]);
  } };
  const BlankLayout = { setup: () => () => vue.h('main', { class: 'unit-blank-layout' }, [vue.h(RouterView)]) };
  const ChatBoxPage = { setup: () => () => vue.h(ChatSurface, { chatboxMode: true }) };
  const navigation = evaluate(source('router/chatNavigation.ts'), {});
  const main = evaluate(source('router/MainRoutes.ts'), {
    './chatNavigation': navigation, './routeConstants.mjs': evaluate(source('router/routeConstants.mjs'), {}),
  }).default;
  const chatbox = evaluate(source('router/ChatBoxRoutes.ts'), { './chatNavigation': navigation }).default;
  const stubRoutes = route => ({ ...route, ...(route.component && { component: emptyView }),
    ...(route.children && { children: route.children.map(stubRoutes) }) });
  const standalone = stubRoutes(chatbox);
  standalone.component = BlankLayout;
  standalone.children[0].component = ChatBoxPage;
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { ...stubRoutes(main), component: FullLayout }, standalone,
  ] });
  await router.push(initialPath);
  const errors = [];
  const warnings = [];
  const app = renderer.createApp({ setup: () => () => vue.h(RouterView) });
  app.use(router);
  app.config.errorHandler = error => errors.push(error);
  app.config.warnHandler = warning => warnings.push(warning);
  t.after(() => {
    app.unmount();
    assert.deepEqual(errors, [], 'Vue updates and teardown must not throw');
    assert.deepEqual(warnings, [], 'Teleport must not warn about a missing target');
    assert.deepEqual(missingTargets, []);
    assert.equal(find(body, hasClass('workbench-launcher')), undefined);
    assert.equal(find(body, hasClass('workbench-header')), undefined);
  });
  app.mount(body);
  await settle();
  return { body, router, preferences, document, display, customizer,
    chatRoot: () => find(body, hasClass('chat-ui')),
    drawer: () => find(body, node => node.tag === 'v-navigation-drawer'),
    launcher: () => find(body, hasClass('workbench-launcher')),
    header: () => find(body, hasClass('workbench-header')),
    async navigate(path) { await router.push(path); await settle(); },
    async back() {
      await new Promise(resolve => {
        const stop = router.afterEach(() => { stop(); resolve(); });
        router.back();
      });
      await settle();
    },
    async click(element) { assert.ok(element); element.props.onClick({}); await settle(); },
  };
}

test('warm /chat → /chatbox with the same session and Back restore workbench ownership', async t => {
  const unit = await mountChatLayout(t, '/chat/saved-session');
  assert.equal(unit.launcher().parent, unit.document.getElementById('chat-workbench-header'));
  await unit.navigate('/chatbox/saved-session');
  assert.equal(unit.document.getElementById('chat-workbench-header'), undefined);
  assert.ok(hasClass('conversation-stack')(unit.launcher().parent));
  await unit.back();
  assert.equal(unit.router.currentRoute.value.params.conversationId, 'saved-session');
  assert.equal(unit.launcher().parent, unit.document.getElementById('chat-workbench-header'));
  await unit.click(unit.launcher());
  assert.equal(unit.header().parent, unit.document.getElementById('chat-workbench-header'));
  const layout = () => {
    const { tabs, activeId, open } = unit.preferences.sessions['saved-session'].workbench;
    return JSON.stringify({ tabs, activeId, open });
  };
  const saved = layout();

  await unit.navigate('/chatbox/saved-session');
  assert.equal(unit.document.getElementById('chat-workbench-header'), undefined);
  assert.ok(find(unit.body, hasClass('unit-blank-layout')));
  assert.ok(hasClass('chat-workbench')(unit.header().parent));
  assert.equal(layout(), saved);
  await unit.click(find(unit.body, element => element.props['aria-label'] === 'workbench.hide'));
  assert.ok(hasClass('conversation-stack')(unit.launcher().parent));
  await unit.click(unit.launcher());

  await unit.back();
  assert.equal(unit.router.currentRoute.value.path, '/chat/saved-session');
  assert.ok(find(unit.body, hasClass('unit-full-layout')));
  assert.equal(unit.header().parent, unit.document.getElementById('chat-workbench-header'));
  assert.equal(layout(), saved);
  await unit.navigate('/welcome');
  assert.equal(unit.header(), undefined);
  await unit.back();
  assert.equal(unit.router.currentRoute.value.params.conversationId, 'saved-session');
  assert.ok(unit.header());
});

for (const base of ['/chat', '/chatbox']) for (const session of ['', '/saved-session']) {
  test(`direct ${base}${session} mounts, opens, hides and reopens the workbench`, async t => {
    const unit = await mountChatLayout(t, `${base}${session}`);
    const standalone = base === '/chatbox';
    assert.equal(hasClass('conversation-stack')(unit.launcher().parent), standalone);
    await unit.click(unit.launcher());
    assert.equal(hasClass('chat-workbench')(unit.header().parent), standalone);
    assert.equal(unit.router.currentRoute.value.params.conversationId || '', session.slice(1));
    await unit.click(find(unit.body, element => element.props['aria-label'] === 'workbench.hide'));
    assert.equal(unit.header(), undefined);
    await unit.click(unit.launcher());
    assert.ok(unit.header());
  });
}

test('mobile full chat retains the existing inline workbench header', async t => {
  const unit = await mountChatLayout(t, '/chat/saved-session', true);
  await unit.click(unit.launcher());
  assert.ok(hasClass('chat-workbench')(unit.header().parent));
});

for (const messages of [[], ['Synthetic user question', 'Synthetic assistant reply']]) {
  test(`standalone content reserves the drawer width through collapse and viewport changes (${messages.length} messages)`, async t => {
    const unit = await mountChatLayout(t, '/chatbox/saved-session', false, messages);
    for (const [width, mobile, collapsed, savedWidth, expectedInset] of [
      [1440, false, true, 245, '56px'],
      [1440, false, false, 245, '245px'],
      [1440, false, false, 480, '480px'],
      [1000, false, false, 480, '354px'],
      [960, false, false, 480, '314px'],
      [959, true, false, 480, '0px'],
      [375, true, true, 480, '0px'],
      [1440, false, true, 480, '56px'],
    ]) {
      Object.assign(unit.display, { width, smAndDown: mobile });
      Object.assign(unit.customizer, { chatSidebarCollapsed: collapsed, chatSidebarWidth: savedWidth });
      await settle();
      const root = unit.chatRoot();
      const style = root.props.style;
      const inset = style.paddingInlineStart?.replace(/var\((--[a-z-]+)\)/g, (_match, name) => style[name]) || '0px';
      assert.equal(inset, expectedInset, `Content inset at ${width}px, collapsed=${collapsed}`);
      const drawer = unit.drawer();
      assert.equal(drawer.props.temporary, mobile);
      if (!mobile) assert.equal(inset, `${drawer.props.rail ? drawer.props['rail-width'] : drawer.props.width}px`);

      const main = find(root, hasClass('chat-main'));
      const stack = unit.launcher().parent;
      assert.equal(drawer.parent, root);
      assert.equal(main.parent, root);
      assert.equal(stack.parent, main, 'The launcher stays in the content flow protected by the drawer inset');
      assert.equal(find(root, hasClass('messages-panel')).parent, stack);
      assert.equal(find(root, hasClass('composer-shell')).parent, stack);
      assert.deepEqual(find(root, hasClass('messages-panel')).children.filter(node => node.tag === 'p')
        .map(node => node.text), messages);

      await unit.click(unit.launcher());
      assert.ok(unit.header());
      await unit.click(find(unit.body, element => element.props['aria-label'] === 'workbench.hide'));
      assert.ok(unit.launcher());
      assert.equal(unit.router.currentRoute.value.path, '/chatbox/saved-session');
    }
  });
}

test('ordinary chat keeps the outer layout responsible for the drawer inset', async t => {
  const unit = await mountChatLayout(t, '/chat/saved-session');
  unit.customizer.chatSidebarCollapsed = false;
  unit.customizer.chatSidebarWidth = 480;
  await settle();
  assert.equal(unit.chatRoot().props.style.paddingInlineStart, undefined);
  assert.equal(unit.launcher().parent, unit.document.getElementById('chat-workbench-header'));
  Object.assign(unit.display, { width: 375, smAndDown: true });
  await settle();
  assert.equal(unit.chatRoot().props.style.paddingInlineStart, undefined);
});
