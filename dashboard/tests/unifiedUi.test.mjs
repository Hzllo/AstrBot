import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, createSSRApp, h, ref } from 'vue';
import { renderToString } from 'vue/server-renderer';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';
import { compileStyle, parse } from 'vue/compiler-sfc';
import * as sass from 'sass';
import { renderUi, vueSetup } from './helpers/vueSetup.mjs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');

function cssRules(source) {
  const result = compileStyle({ source, id: 'unit-layout' });
  assert.deepEqual(result.errors, []);
  const rules = [];
  result.rawResult.root.walkRules(rule => rules.push(rule));
  return rules;
}

const luminance = hex => hex.slice(1).match(/../g).map(value => parseInt(value, 16) / 255)
  .map(value => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4)
  .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index], 0);

const sharedRules = cssRules(sass.compileString(read('../src/scss/_haulbot.scss')).css);
const controls = cssRules(sass.compileString("@import 'variables'; @import 'components/VCard'; @import 'components/VTabs';", {
  loadPaths: ['../src/scss/', '../node_modules/'].map(path => fileURLToPath(new URL(path, import.meta.url))),
}).css);
const componentRules = path => cssRules(parse(read(path)).descriptor.styles.map(style => style.content).join('\n'));
const declaration = (rule, property) => rule.nodes.find(node => node.prop === property);

test('macOS keeps the shared shell gradient and translucent panel instead of masking them', () => {
  const shell = sharedRules.find(rule => rule.selector === '.haulbot-shell.v-application, .haulbot-shell.login-page-container');
  assert.equal(declaration(shell, 'background').value, 'var(--haulbot-shell-background)');
  const light = sharedRules.find(rule => rule.selector === '.v-theme--PurpleTheme');
  assert.match(declaration(light, '--haulbot-shell-background').value, /radial-gradient.*linear-gradient/s);
  assert.match(declaration(light, '--haulbot-glass-panel').value, /radial-gradient.*linear-gradient/s);
  const layout = componentRules('../src/layouts/full/FullLayout.vue');
  const panel = layout.find(rule => rule.selector === ':global(.page-wrapper::before)');
  assert.equal(declaration(panel, 'background').value, 'var(--haulbot-glass-panel)');
  const platformBackgrounds = layout.filter(rule => rule.selector.includes("data-astrbot-desktop-platform='macos'") && declaration(rule, 'background'));
  assert.ok(platformBackgrounds.length);
  assert.ok(platformBackgrounds.every(rule => !rule.selector.split(',').some(selector => /\s\.v-application\)\s*$/.test(selector))));
});

test('empty and active conversations share scalable route artwork in both palettes', () => {
  const base = sharedRules.find(rule => rule.selector.endsWith(' .conversation-stack'));
  assert.equal(declaration(base, 'background').value, 'var(--haulbot-chat-bg)');
  const art = sharedRules.find(rule => rule.selector.includes('.conversation-stack::before'));
  assert.match(art.selector, /\.attention-page\.inbox/);
  assert.match(declaration(art, 'background').value, /routes\.svg/);
  assert.equal(declaration(art, 'pointer-events').value, 'none');
  const svg = read('../src/assets/images/routes.svg');
  assert.match(svg, /<svg[^>]*viewBox=/);
  assert.doesNotMatch(svg, /<image\b|data:image/);
  for (const theme of ['.v-theme--PurpleTheme', '.v-theme--PurpleThemeDark']) {
    const rule = sharedRules.find(rule => rule.selector === theme);
    assert.match(declaration(rule, '--haulbot-chat-bg').value, /radial-gradient/);
    assert.ok(Number(declaration(rule, '--haulbot-route-opacity').value) > 0);
  }
});

test('the shared tabs style matches the installed horizontal Vuetify component and native navigation', async t => {
  const vite = await createServer({
    configFile: false, root: fileURLToPath(new URL('..', import.meta.url)),
    ssr: { noExternal: ['vuetify'] }, optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, watch: null },
  });
  t.after(() => vite.close());
  const { createVuetify } = await vite.ssrLoadModule('/node_modules/vuetify/lib/framework.mjs');
  const { VTabs, VTab } = await vite.ssrLoadModule('/node_modules/vuetify/lib/components/VTabs/index.mjs');
  const app = createSSRApp({ render: () => h(VTabs, {}, () => h(VTab, { value: 'files' }, () => 'Files')) });
  app.use(createVuetify({ ssr: true }));
  const html = await renderToString(app);
  const classes = html.match(/class="([^"]*)"[^>]*role="tablist"/)[1].split(' ');
  const rail = controls.find(rule => rule.selectors.includes('.dashboard-tabs'));
  const selector = rail.selectors.find(part => part.startsWith('.v-tabs.'));
  for (const name of selector.slice(1).split('.')) assert.ok(classes.includes(name), name);
  assert.ok(controls.some(rule => rule.selector.includes(selector + ' .v-tab__slider') && declaration(rule, 'display')?.value === 'none'));
  assert.ok(controls.some(rule => rule.selector.includes('[aria-pressed=true]') && rule.selector.includes('.v-tab--selected')
    && declaration(rule, 'background')?.value === 'var(--haulbot-primary-bg)'));
});

test('login marks only its blank container as a native drag target', () => {
  const template = parse(read('../src/views/authentication/auth/LoginPage.vue')).descriptor.template;
  assert.ok(template.ast.children.find(node => node.tag === 'div').props.some(prop => prop.name === 'data-tauri-drag-region'));
  assert.equal((template.content.match(/data-tauri-drag-region/g) || []).length, 1);
});

test('login keeps the account card focused and attaches cache cleanup without a doubled border', () => {
  const login = parse(read('../src/views/authentication/auth/LoginPage.vue')).descriptor;
  const account = parse(read('../src/views/authentication/authForms/stages/AuthStageAccount.vue')).descriptor;
  const settings = componentRules('../src/views/Settings.vue');
  assert.doesNotMatch(login.template.content, /logo\.subtitle/);
  assert.match(login.template.content, /authLoginRef\?\.stage === 'totp' \|\| authLoginRef\?\.stage === 'recovery'/);
  assert.doesNotMatch(account.template.content, /tms\.hint|defaultHint/);
  const cleanup = settings.find(rule => rule.selector.includes('.storage-cleanup-panel--attached') &&
    declaration(rule, 'border-top'));
  assert.equal(declaration(cleanup, 'border-top').value, '0');
  assert.equal(declaration(cleanup, 'margin-top').value, '0');
});

test('shared menu and attention refresh controls use one rounded treatment', () => {
  const login = parse(read('../src/views/authentication/auth/LoginPage.vue')).descriptor.template.content;
  assert.match(login, /class="styled-menu-item"[\s\S]*?rounded="md"/);
  assert.doesNotMatch(login, /:active="customizer\.themeMode === mode"/);
  const attention = parse(read('../src/views/AttentionPage.vue')).descriptor;
  assert.match(attention.template.content, /class="dashboard-shell attention-page"/);
  assert.match(attention.template.content, /class="attention-refresh-button"/);
  const attentionRules = componentRules('../src/views/AttentionPage.vue');
  const refresh = attentionRules.find(rule => rule.selector === '.attention-refresh-button');
  assert.equal(declaration(refresh, 'width').value, '40px');
  assert.equal(declaration(refresh, 'height').value, '40px');
  assert.equal(declaration(refresh, 'border-radius').value, 'var(--astrbot-radius-control)');
});

test('the resident chat and the next route share one slot without a full-height leaving wrapper', () => {
  const layout = parse(read('../src/layouts/full/FullLayout.vue')).descriptor.template.content;
  assert.ok(/<Chat v-if="shouldMountChat" :active="isCurrentChatRoute" \/>\s*<RouterView v-if="!isCurrentChatRoute"/.test(layout));
  const root = parse(read('../src/components/chat/Chat.vue')).descriptor.template.ast.children.find(node => node.tag === 'div');
  assert.ok(root.props.some(prop => prop.name === 'if' && prop.exp.content === 'props.active'));
  const chat = componentRules('../src/components/chat/Chat.vue');
  const entry = chat.find(rule => rule.selector === '.chat-mode-container .chat-main');
  assert.ok(declaration(entry, 'animation'));
  assert.equal(entry.parent.params, '(prefers-reduced-motion: no-preference)');
});

test('chat workbench controls align with the shared header button treatment', () => {
  const workbenchRules = componentRules('../src/components/chat/ChatWorkbench.vue');
  const controls = workbenchRules.find(rule => rule.selector === '.workbench-controls button');
  assert.equal(declaration(controls, 'width').value, '36px');
  assert.equal(declaration(controls, 'height').value, '36px');
  assert.equal(declaration(controls, 'border').value, '1px solid var(--haulbot-line)');
  const header = componentRules('../src/layouts/full/vertical-header/VerticalHeader.vue');
  const mount = header.find(rule => rule.selector === '#chat-workbench-header');
  assert.equal(declaration(mount, 'align-items').value, 'center');
  assert.equal(declaration(mount, 'width')?.value, undefined, 'the launcher must not reserve the panel width');
  const emptyMount = header.find(rule => rule.selector === '#chat-workbench-header:empty');
  assert.equal(declaration(emptyMount, 'display').value, 'none');
  const open = header.find(rule => rule.selector === '#chat-workbench-header:has(.workbench-header)');
  assert.equal(declaration(open, 'width').value, 'calc(var(--astrbot-workbench-width) - var(--workbench-caption-width, 0px))');
  const toolbar = header.find(rule => rule.selector === '.top-header.chat-mode-header .v-toolbar__content');
  assert.equal(declaration(toolbar, 'padding-inline-end').value, 'calc(var(--astrbot-content-gap) + var(--astrbot-content-border))');
  const launcher = header.find(rule => rule.selector === '#chat-workbench-header:has(.workbench-launcher)');
  const tabs = workbenchRules.find(rule => rule.selector === '.workbench-header');
  assert.equal(declaration(launcher, 'padding-inline-end').value, declaration(tabs, 'padding').value.split(' ')[1]);
  assert.ok(!header.some(rule => rule.selector.includes('.workbench-header') &&
    (declaration(rule, 'padding-block-start') || declaration(rule, 'margin-right'))));
  const context = componentRules('../src/components/chat/ChatToolbarContext.vue');
  const model = context.find(rule => declaration(rule, '--chat-pane-width'));
  const title = context.find(rule => rule.selector === '.chat-toolbar-context-title' && declaration(rule, 'left'));
  assert.match(declaration(model, '--chat-pane-width').value, /--astrbot-active-workbench-width/);
  assert.match(declaration(model, 'max-width').value, /--chat-pane-width/);
  assert.match(declaration(title, 'width').value, /--chat-pane-width.*--chat-caption-width/);
});

test('sidebar navigation keeps app icons in the rail and uses the new page titles', () => {
  const nav = JSON.parse(read('../src/i18n/locales/zh-CN/core/navigation.json'));
  assert.deepEqual([nav.groups.dailyWork, nav.groups.aiAssistants, nav.groups.companyAssets], ['日常办公', 'AI助理', '公司资产']);
  assert.deepEqual([nav.memory, nav.cron], ['智能大脑', '定时任务']);
  const item = parse(read('../src/layouts/full/vertical-sidebar/NavItem.vue')).descriptor.template.content;
  assert.match(item, /<WorkbenchIcon v-if="item\.workbenchApp"/);
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const load = path => JSON.parse(read(`../src/i18n/locales/${locale}/${path}.json`).replace(/^\uFEFF/, ''));
    const navigation = load('core/navigation');
    assert.equal(navigation.memory, load('features/memory').title);
    assert.equal(navigation.cron, load('features/cron').page.title);
  }
});

test('assistant entry labels use their scoped translations in both create states', () => {
  const nav = JSON.parse(read('../src/i18n/locales/zh-CN/core/navigation.json'));
  const platform = JSON.parse(read('../src/i18n/locales/zh-CN/features/platform.json'));
  assert.equal(nav.platforms, '我的助理');
  assert.equal(platform.workspace.listTitle, '助理');
  assert.equal(platform.addAdapter, '创建我的助理');
  const page = read('../src/views/PlatformPage.vue');
  assert.equal((page.match(/tm\("addAdapter"\)/g) || []).length, 2);
  assert.match(page, /tm\("workspace.listTitle"\)/);
});

test('chat focus belongs to the rounded input shell while other controls keep visible keyboard focus', () => {
  const focus = sharedRules.find(rule => rule.selector.includes(':focus-visible'));
  assert.match(focus.selector, /:focus-visible:not\(\.chat-textarea\)/);
  assert.match(focus.selector, /:not\(:where\(\.v-field input, \.v-field textarea\)\)/);
  assert.match(declaration(focus, 'outline').value, /^2px solid/);
  const native = sharedRules.find(rule => rule.selector.startsWith(':where(.haulbot-shell)'));
  assert.match(native.selector, /:where\(input, textarea, select\)/);
  assert.equal(declaration(native, 'border-radius').value, 'var(--astrbot-radius-control)');
  const shell = sharedRules.find(rule => rule.selector.includes('.input-container:focus-within'));
  assert.match(declaration(shell, 'outline').value, /^2px solid/);
  assert.equal(declaration(shell, 'outline-offset').value, '-2px');
  const input = componentRules('../src/components/chat/ChatInput.vue');
  assert.equal(declaration(input.find(rule => rule.selector === '.chat-textarea'), 'outline').value, 'none');
  assert.match(declaration(input.find(rule => rule.selector === '.input-container'), 'border-radius').value, /22px/);
});

test('reduced transparency overrides input material at equal specificity in both themes and layouts', () => {
  const normal = sharedRules.find(rule => rule.selector.includes('.input-container') &&
    declaration(rule, 'backdrop-filter')?.value.includes('blur'));
  const reduced = sharedRules.find(rule => rule.selector === normal.selector &&
    rule.parent.type === 'atrule' && rule.parent.params === '(prefers-reduced-transparency: reduce)');
  assert.ok(reduced, 'the fallback must cover all the same light/dark and full/blank layout selectors');
  assert.ok(sharedRules.indexOf(reduced) > sharedRules.indexOf(normal));
  assert.equal(declaration(reduced, 'backdrop-filter').value, 'none');
  assert.equal(declaration(reduced, 'background').value, 'rgb(var(--v-theme-surface))');
  assert.equal(declaration(reduced, 'background').important, true);
});

test('reduced transparency makes local bot notices opaque in either theme without changing normal material', () => {
  const overrides = sharedRules.filter(rule => rule.selector.includes('.bot-session-notice'));
  assert.equal(overrides.length, 1);
  const [reduced] = overrides;
  assert.equal(reduced.parent.name, 'media');
  assert.equal(reduced.parent.params, '(prefers-reduced-transparency: reduce)');
  assert.ok(reduced.selector.split(',').map(selector => selector.trim())
    .includes('.haulbot-shell .chat-ui .bot-session-notice:not(.bot-session-notice--relay)'));
  assert.equal(declaration(reduced, 'background').value, 'rgb(var(--v-theme-surface))');
  assert.equal(declaration(reduced, 'background').important, true);
  assert.equal(declaration(reduced, 'backdrop-filter').value, 'none');
  assert.deepEqual(reduced.nodes.filter(node => node.type === 'decl').map(node => node.prop), ['background', 'backdrop-filter']);
  const normal = componentRules('../src/components/chat/Chat.vue').find(rule => rule.selector === '.bot-session-notice');
  assert.equal(declaration(normal, 'background').value, 'var(--haulbot-glass-card)');
});

test('main and chat navigation keep dark brand surfaces, including temporary drawers in reduced transparency mode', () => {
  const brand = sharedRules.find(rule => rule.selector.includes('.v-navigation-drawer:is(.leftSidebar, .chat-sidebar)'));
  assert.equal(declaration(brand, 'background').value, 'var(--haulbot-nav-bg)');
  assert.equal(declaration(brand, 'background').important, true);
  assert.equal(declaration(brand, 'backdrop-filter').value, 'none');
  for (const selector of ['.v-theme--PurpleTheme', '.v-theme--PurpleThemeDark']) {
    const theme = sharedRules.find(rule => rule.selector === selector);
    assert.match(declaration(theme, '--haulbot-nav-bg').value, /linear-gradient/);
    const background = declaration(theme, '--haulbot-nav-bg').value.split('linear-gradient')[1];
    const lightest = Math.max(...background.match(/#[0-9a-f]{6}/gi).map(luminance));
    const text = luminance(declaration(theme, '--haulbot-nav-label').value);
    assert.ok((text + 0.05) / (lightest + 0.05) >= 4.5);
  }
  const reduced = sharedRules.find(rule => rule.selector.includes('.v-navigation-drawer--temporary') &&
    rule.parent.params === '(prefers-reduced-transparency: reduce)');
  assert.match(reduced.selector, /:not\(\.leftSidebar, \.chat-sidebar\)/);
  assert.equal(declaration(reduced, 'background').value, 'rgb(var(--v-theme-surface))');
  assert.equal(declaration(reduced, 'background').important, true);
  assert.equal(declaration(reduced, 'backdrop-filter').value, 'none');
  for (const component of ['components/chat/Chat.vue', 'layouts/full/vertical-sidebar/VerticalSidebar.vue']) {
    const masking = componentRules('../src/' + component).filter(rule =>
      rule.selector.includes('macos') && /\.(leftSidebar|chat-sidebar)\b/.test(rule.selector)
      && declaration(rule, 'background')?.important);
    assert.equal(masking.length, 0);
  }
});

test('stuck plugin headers become opaque without blur only in reduced transparency mode', () => {
  const normal = sharedRules.find(rule => rule.selector.includes('.detail-header--stuck::before') &&
    declaration(rule, 'backdrop-filter')?.value === 'blur(24px)');
  const reduced = sharedRules.find(rule => rule.selector.includes('.detail-header--stuck::before') &&
    rule.parent.params === '(prefers-reduced-transparency: reduce)');
  assert.ok(normal && reduced);
  for (const selector of normal.selector.split(',').map(selector => selector.trim())) {
    assert.ok(reduced.selector.split(',').map(selector => selector.trim()).includes(selector));
  }
  assert.ok(sharedRules.indexOf(reduced) > sharedRules.indexOf(normal));
  assert.equal(declaration(normal, 'background').value, 'var(--haulbot-glass-overlay)');
  assert.equal(declaration(reduced, 'background').value, 'rgb(var(--v-theme-surface))');
  assert.equal(declaration(reduced, 'background').important, true);
  assert.equal(declaration(reduced, 'backdrop-filter').value, 'none');
});

test('workbench iframe confirmation has its own theme-aware reduced transparency fallback', () => {
  const html = read('../../astrbot/builtin_stars/haulbot_workbench/views/app/index.html');
  const rules = cssRules(html.match(/<style>([\s\S]*?)<\/style>/)[1]);
  const normal = rules.find(rule => rule.selector === '#confirm > div' && rule.parent.type === 'root');
  const reduced = rules.find(rule => rule.selector === '#confirm > div' &&
    rule.parent.params === '(prefers-reduced-transparency: reduce)');
  assert.ok(normal && reduced);
  assert.equal(declaration(normal, 'backdrop-filter').value, 'blur(28px)');
  assert.match(declaration(normal, 'background').value, /color-mix\(/);
  assert.ok(rules.indexOf(reduced) > rules.indexOf(normal));
  assert.equal(declaration(reduced, 'background').value, 'var(--astrbot-color-surface, Canvas)');
  assert.equal(declaration(reduced, 'backdrop-filter').value, 'none');
  assert.deepEqual(reduced.nodes.filter(node => node.type === 'decl').map(node => node.prop), ['background', 'backdrop-filter']);
});

test('settings and assistant navigation share the same native button selection timing', () => {
  const generic = sharedRules.find(rule => rule.selector.includes('button:not(.session-item)'));
  const selection = sharedRules.find(rule => rule.selector.includes('.dashboard-nav-list > button'));
  assert.ok(sharedRules.indexOf(selection) > sharedRules.indexOf(generic));
  for (const property of ['background-color', 'border-color', 'color', 'box-shadow']) {
    assert.ok(declaration(selection, 'transition').value.split(',').some(value => value.trim() === `${property} 200ms ease-out`));
  }
  assert.match(declaration(selection, 'transition').value, /scale 160ms ease/);
  const reduced = sharedRules.find(rule => rule.selector.includes('.haulbot-shell *') && rule.parent.params === '(prefers-reduced-motion: reduce)');
  assert.equal(declaration(reduced, 'transition').value, 'none');
  assert.equal(declaration(reduced, 'transition').important, true);
});

test('healthy status text meets normal-text contrast in both themes without changing status semantics', async () => {
  for (const selector of ['.v-theme--PurpleTheme', '.v-theme--PurpleThemeDark']) {
    const rule = sharedRules.find(rule => rule.selector === selector);
    const text = luminance(declaration(rule, '--haulbot-health-text').value);
    const background = luminance(declaration(rule, '--haulbot-health-bg').value);
    assert.ok((Math.max(text, background) + 0.05) / (Math.min(text, background) + 0.05) >= 4.5);
  }
  const healthy = componentRules('../src/components/overview/OverviewStatus.vue')
    .find(rule => rule.selector === '.overview-status.text-success');
  assert.equal(declaration(healthy, 'color').important, true);
  assert.match(declaration(healthy, 'color').value, /--haulbot-health-text/);
  assert.match(declaration(healthy, 'background').value, /--haulbot-health-bg/);
  const component = vueSetup('components/overview/OverviewStatus.vue', { botApi: {} });
  assert.equal(component.binding.statusLabel.value, component.messages.health.checking);
  component.binding.loaded.value = true;
  assert.equal(component.binding.statusLabel.value, component.messages.health.healthy);
  component.binding.platforms.value = [{ id: 'unit', status: 'error', error_count: 1 }];
  assert.notEqual(component.binding.statusLabel.value, component.messages.health.healthy);
  component.binding.loadFailed.value = true;
  assert.equal(component.binding.statusLabel.value, component.messages.health.unavailable);
});

test('resize target is a sibling outside the drawer scrollbar and retains pointer and keyboard resizing', () => {
  const { descriptor } = parse(read('../src/components/chat/Chat.vue'));
  const root = descriptor.template.ast.children.find(node => node.tag === 'div');
  const drawer = root.children.find(node => node.tag === 'v-navigation-drawer');
  const handle = root.children.find(node => node.props?.some(prop => prop.name === 'class' && prop.value?.content === 'chat-sidebar-resize-handle'));
  assert.ok(handle, 'handle must be outside drawer overflow and scrollbar');
  assert.doesNotMatch(drawer.loc.source, /chat-sidebar-resize-handle/);
  assert.match(handle.loc.source, /!isOnboardingWorkspace && !isMobile && !isSidebarCollapsed/);
  for (const event of ['pointerdown', 'pointermove', 'pointerup', 'pointercancel', 'lostpointercapture', 'dblclick', 'keydown.left.prevent', 'keydown.right.prevent']) {
    assert.ok(handle.loc.source.includes(`@${event}=`), `missing ${event}`);
  }
  assert.match(handle.loc.source, /role="separator"[\s\S]*tabindex="0"/);
  const style = componentRules('../src/components/chat/Chat.vue').find(rule => rule.selector === '.chat-sidebar-resize-handle');
  assert.equal(declaration(style, 'position').value, 'fixed');
  assert.equal(declaration(style, 'left').value, 'var(--astrbot-chat-sidebar-width)');
  assert.equal(declaration(style, 'right'), undefined);
  assert.equal(declaration(style, 'width').value, '6px');
  const program = ts.createSourceFile('Chat.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const functions = program.statements.filter(node => ts.isFunctionDeclaration(node) &&
    ['startSidebarResize', 'resizeSidebar', 'setSidebarWidth'].includes(node.name.text));
  const context = vm.createContext({ ref, sidebarWidth: ref(245), sidebarMaxWidth: ref(360), CHAT_SIDEBAR_WIDTH: { min: 200 },
    customizer: { SET_CHAT_SIDEBAR_WIDTH: value => { context.sidebarWidth.value = value; } },
    sidebarResizing: ref(false), sidebarResizeStartX: 0, sidebarResizeStartWidth: 0 });
  vm.runInContext(ts.transpileModule(functions.map(node => node.getText(program)).join('\n'), {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText, context);
  let captured;
  let prevented = false;
  const event = { button: 2, clientX: 245, pointerId: 9, preventDefault() { prevented = true; },
    currentTarget: { setPointerCapture(id) { captured = id; } } };
  context.startSidebarResize(event);
  assert.equal(context.sidebarResizing.value, false);
  context.startSidebarResize({ ...event, button: 0 });
  assert.equal(prevented, true);
  assert.equal(captured, 9);
  context.resizeSidebar({ clientX: 285 });
  assert.equal(context.sidebarWidth.value, 285);
  context.resizeSidebar({ clientX: 900 });
  assert.equal(context.sidebarWidth.value, 360);
  context.resizeSidebar({ clientX: 0 });
  assert.equal(context.sidebarWidth.value, 200);
  context.sidebarResizing.value = false;
  context.resizeSidebar({ clientX: 280 });
  assert.equal(context.sidebarWidth.value, 200);
});

test('remaining nested surfaces use shared materials and explicit list rounding', () => {
  const shell = cssRules(read('../src/styles/dashboard-shell.css')).find(rule => rule.selector === '.dashboard-page');
  assert.equal(declaration(shell, 'background').value, 'transparent');
  const card = controls.find(rule => rule.selectors.includes('.dashboard-card'));
  assert.match(card.selector, /v-card--variant-outlined/);
  assert.equal(declaration(card, 'background').value, 'var(--haulbot-card)');
  const files = read('../src/views/memory/MemoryFiles.vue');
  assert.match(files, /<div class="dashboard-card memory-files">[\s\S]*<v-table/);
  const retrieval = read('../src/views/memory/MemoryRetrieval.vue');
  assert.match(retrieval, /<form class="dashboard-card retrieval-form/);
  assert.match(retrieval, /<v-list [^>]*class="dashboard-card retrieval-results/);
  const kb = parse(read('../src/views/knowledge-base/KBDetail.vue')).descriptor.template.content;
  assert.match(kb, /<v-card-title>{{ t\('overview.embeddingModel'\) }}<\/v-card-title>\s*<v-card-text>\s*<v-list[^>]*class="kb-model-list" rounded="control">/);
  const notice = componentRules('../src/components/chat/Chat.vue').find(rule => rule.selector === '.bot-session-notice');
  assert.equal(declaration(notice, 'background').value, 'var(--haulbot-glass-card)');
  assert.equal(declaration(notice, 'border-radius').value, 'var(--astrbot-radius-card)');
  assert.equal(declaration(notice, 'width').value, 'var(--chat-content-width, 76%)');
});

test('saved workbench refresh targets only the matching resident frame', () => {
  const page = read('../src/views/CustomWorkbenchPage.vue');
  const header = page.match(/<header class="custom-workbench-page__header">[\s\S]*?<\/header>/)?.[0] || '';
  assert.match(page, /:key="`\$\{id\}:\$\{frameVersions\[id\] \|\| 0\}`"/);
  assert.match(page, /lastSavedWorkbenchAppId/);
  assert.match(page, /openedAppIds\.value\.includes\(savedId\)/);
  assert.doesNotMatch(header, /openRename|remove|v-if="currentApp"/);
  const actions = page.split('</RouterLink>')[1].split('</footer>')[0];
  assert.match(actions, /@click="infoApp = app"/);
  assert.match(actions, /@click="openRename\(app\)"/);
  assert.match(actions, /@click="remove\(app\)"/);
});

test('the cockpit shows only the active workbench status and clears it on error or unload', () => {
  const appId = ref('orders');
  const messages = JSON.parse(read('../src/i18n/locales/zh-CN/features/custom-workbench.json'));
  const { binding: page } = vueSetup('views/CustomWorkbenchPage.vue', {
    defineOptions() {}, useRouter() {}, useConfirmDialog() {},
    useRoute: () => ({ params: { get appId() { return appId.value; } } }),
    useCustomWorkbenchApps: () => ({ apps: ref([{ id: 'orders' }, { id: 'sales' }]) }),
    workbenchSaveCount: ref(0),
    useModuleI18n: () => ({ tm: (key, params) => messages[key].replace('{label}', params?.label) }),
  });
  page.rememberCurrentApp();
  page.setStatus('orders', { kind: 'running', label: '同步订单' });
  assert.equal(page.statusText.value, '正在执行：同步订单');
  appId.value = 'sales';
  page.rememberCurrentApp();
  const frameOrder = [...page.residentAppIds.value];
  assert.equal(page.statusText.value, '');
  page.setStatus('sales', { kind: 'empty', label: '刷新' });
  page.setStatus('orders', { kind: 'done', label: '同步订单' });
  assert.equal(page.statusText.value, '本次没有新数据');
  appId.value = '';
  assert.equal(page.statusText.value, '');
  appId.value = 'orders';
  page.rememberCurrentApp();
  assert.deepEqual([...page.residentAppIds.value], frameOrder);
  assert.equal(page.openedAppIds.value.at(-1), 'orders');
  assert.equal(page.statusText.value, '同步订单已完成');
  page.setStatus('orders', null);
  assert.equal(page.statusText.value, '');
});

test('panel materials cannot create a containing block around viewport-fixed chat drawers', () => {
  const fullRules = componentRules('../src/layouts/full/FullLayout.vue');
  const chatRules = componentRules('../src/components/chat/Chat.vue');
  const ancestors = [...fullRules, ...chatRules, ...sharedRules].filter(rule =>
    rule.selector.replaceAll(/:global\(([^)]+)\)/g, '$1').split(',').some(selector =>
      /(?:^|\s)\.(?:page-wrapper|page-content|chat-ui|haulbot-shell)(?:\.is-dark|\.v-application)?$/.test(selector.trim()),
    ),
  );
  assert.ok(ancestors.length > 0);
  for (const rule of ancestors) {
    for (const declaration of rule.nodes.filter(node => node.type === 'decl')) {
      if (['backdrop-filter', 'filter', 'transform', 'perspective', 'contain', 'will-change'].includes(declaration.prop)) {
        assert.ok(['none', 'normal', 'auto'].includes(declaration.value), `${rule.selector} changes fixed positioning with ${declaration.prop}`);
      }
    }
  }
  const background = fullRules.find(rule => rule.selector === ':global(.page-wrapper::before)');
  assert.ok(background.nodes.some(node => node.prop === 'backdrop-filter'));
  assert.ok(background.nodes.some(node => node.prop === 'pointer-events' && node.value === 'none'));
});

test('standalone chat dimensions have one owner regardless of lazy stylesheet order', () => {
  const sizeProperties = ['width', 'height', 'margin', 'box-sizing'];
  for (const rule of sharedRules.filter(rule => rule.selector.includes('#container'))) {
    assert.ok(!rule.nodes.some(node => sizeProperties.includes(node.prop)), `shared size override: ${rule.selector}`);
  }
  const container = componentRules('../src/views/ChatBoxPage.vue').find(rule => rule.selector === '#container');
  for (const property of sizeProperties) assert.ok(container.nodes.some(node => node.prop === property), `missing component-owned ${property}`);
  assert.ok(container.nodes.some(node => node.prop === 'box-sizing' && node.value === 'border-box'));
});

test('account greeting follows local time and the dialog keeps every current permission readable', async () => {
  const longPermission = `permission.${'long_identifier_'.repeat(30)}`;
  const permissions = [...Array.from({ length: 72 }, (_, i) => `permission-${i}`), longPermission];
  const account = ref({ source: 'tms', tms_user: {
    username: 'Operator', account: 'operator', userId: 'private-user-id', userType: 1,
    permissions, login_at: '2026-12-20T00:00:00Z', expires_at: '2026-12-23T00:00:00Z',
  } });
  const component = vueSetup('components/overview/TmsAccountCard.vue', {
    useAuthStore: () => ({ get account() { return account.value; }, loadAccount() {} }),
    useI18n: () => ({ t: key => key }),
  });
  for (const [hour, greeting] of [[0, '晚上好'], [4, '晚上好'], [5, '早上好'], [11, '早上好'], [12, '下午好'], [17, '下午好'], [18, '晚上好'], [23, '晚上好']]) {
    component.binding.hour.value = hour;
    const home = await renderUi(component);
    assert.ok(home.includes(`${greeting}，Operator`));
    assert.match(home, /权限明细/);
    assert.match(home, /73 项/);
    assert.doesNotMatch(home, /private-user-id|permission-71|role="dialog"/);
  }
  component.binding.showPermissions.value = true;
  const html = await renderUi(component);
  assert.equal((html.match(/<li>/g) || []).length, 73);
  assert.ok(html.includes(longPermission));
  assert.match(html, /role="dialog"/);
  assert.match(html, /id="tms-permissions-title"/);
  assert.match(html, /id="tms-permissions-account"[^>]*>Operator/);
  assert.doesNotMatch(html, /private-user-id/);
  account.value.tms_user.permissions.push('permission-new');
  account.value.tms_user.username = 'Current operator';
  const refreshed = await renderUi(component);
  assert.match(refreshed, /74 项/);
  assert.match(refreshed, /permission-new/);
  assert.doesNotMatch(refreshed, />Operator/);
  component.binding.showPermissions.value = false;
  assert.doesNotMatch(await renderUi(component), /role="dialog"|permission-new/);
  account.value.tms_user.username = null;
  assert.doesNotMatch(await renderUi(component), /null|Current operator/);
  account.value = { source: 'local', username: 'local-operator' };
  const local = await renderUi(component);
  assert.match(local, /local-operator/);
  assert.match(local, /本地应急账号/);
  assert.doesNotMatch(local, /permission-new|private-user-id|权限明细/);
});

test('explicit configuration actions retain confirm, discard and close results', async () => {
  const component = vueSetup('components/config/UnsavedChangesConfirmDialog.vue');
  component.binding.tm = key => {
    const messages = JSON.parse(read('../src/i18n/locales/zh-CN/features/config.json'));
    return key.split('.').reduce((value, part) => value[part], messages);
  };
  for (const [handler, result] of [['handleConfirm', true], ['handleCancel', false], ['handleClose', 'close']]) {
    const outcome = component.binding.open({ title: 'Switch', message: 'Unsaved' });
    const html = await renderUi(component);
    assert.match(html, /放弃更改并切换/);
    assert.match(html, /保存并切换/);
    component.binding[handler]();
    assert.equal(await outcome, result);
  }
});

test('a failed skill refresh displays failure rather than empty, and a successful retry clears it', async () => {
  const source = read('../src/components/extension/SkillsSection.vue');
  const script = parse(source).descriptor.script.content;
  const program = ts.createSourceFile('Skills.js', script, ts.ScriptTarget.Latest, true);
  let fetchSkills;
  const visit = node => {
    if (ts.isVariableDeclaration(node) && node.name.getText(program) === 'fetchSkills') fetchSkills = node.initializer.getText(program);
    ts.forEachChild(node, visit);
  };
  visit(program);
  let fail = true;
  const context = vm.createContext({
    ref, computed, loading: ref(false), loadFailed: ref(false), skills: ref([]), selectedSkillNames: ref([]), batchSelectionEnabled: ref(false),
    skillApi: { list: async () => { if (fail) throw new Error('offline'); return [{ name: 'loaded' }]; } },
    normalizeSkillsPayload: value => value, isReadOnlySourceSkill: () => false,
    tm: key => key, showMessage() {},
  });
  vm.runInContext(`globalThis.fetchSkills = ${fetchSkills}`, context);
  assert.equal(await context.fetchSkills(), false);
  assert.equal(context.loading.value, false);
  const start = source.indexOf('<v-progress-linear');
  const end = source.indexOf('<div v-else class="pb-3">', start);
  const ui = { template: `<div>${source.slice(start, end)}</div>`, binding: context };
  const failed = await renderUi(ui);
  assert.match(failed, /skills.loadFailed/);
  assert.doesNotMatch(failed, /skills.empty/);
  fail = false;
  assert.equal(await context.fetchSkills(), true);
  assert.equal(context.loadFailed.value, false);
  assert.equal(context.skills.value[0].name, 'loaded');
});
