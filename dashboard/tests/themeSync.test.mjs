import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { nextTick, reactive, watch } from 'vue';
import { createVuetify } from 'vuetify';
import { PurpleTheme } from '../src/theme/LightTheme.ts';
import { PurpleThemeDark } from '../src/theme/DarkTheme.ts';
import { vueSetup } from './helpers/vueSetup.mjs';

const source = (path) => ts.createSourceFile(path, readFileSync(new URL(path, import.meta.url), 'utf8'), ts.ScriptTarget.Latest, true);
const main = source('../src/main.ts');
const config = source('../src/config.ts');
const store = source('../src/stores/customizer.ts');
const sync = main.statements.find((node) => ts.isFunctionDeclaration(node) && node.name?.text === 'setupThemeSync');
const resolveTheme = config.statements.find((node) => ts.isFunctionDeclaration(node) && node.name?.text === 'resolveUiTheme');
let setMode;
const visit = (node) => {
  if (ts.isMethodDeclaration(node) && node.name.getText(store) === 'SET_THEME_MODE') setMode = node;
  ts.forEachChild(node, visit);
};
visit(store);
assert.ok(sync && resolveTheme && setMode);

async function session({ mode = 'dark', system = 'light', native = 'dark', desktop = true } = {}) {
  let systemTheme = system;
  let nativeTheme = native;
  const listeners = new Set();
  const calls = [];
  const values = new Map();
  const customizer = reactive({ themeMode: mode, uiTheme: native === 'dark' ? 'PurpleThemeDark' : 'PurpleTheme' });
  const media = {
    get matches() { return (nativeTheme ?? systemTheme) === 'dark'; },
    addEventListener: (event, listener) => { assert.equal(event, 'change'); listeners.add(listener); },
  };
  const changeAppearance = (update) => {
    const previous = media.matches;
    update();
    if (previous !== media.matches) for (const listener of listeners) listener({ matches: media.matches });
  };
  const vuetify = { theme: { global: { name: { value: customizer.uiTheme } }, themes: { value: {} } } };
  const bridge = {
    setWindowTheme: (choice) => {
      calls.push(choice);
      changeAppearance(() => { nativeTheme = choice; });
      return Promise.resolve({ ok: true });
    },
  };
  const context = vm.createContext({
    customizer, vuetify, watch,
    window: { matchMedia: () => media, astrbotDesktop: desktop ? bridge : undefined },
    localStorage: { getItem: (key) => values.get(key), setItem: (key, value) => values.set(key, value) },
    useCustomizerStore: () => customizer,
  });
  const program = [
    resolveTheme.getText(config).replace(/^export /, ''),
    sync.getText(main).replace("import('./stores/customizer')", 'Promise.resolve({ useCustomizerStore })'),
    `const actions = { ${setMode.getText(store)} };`,
    'globalThis.selectMode = actions.SET_THEME_MODE.bind(customizer); setupThemeSync({});',
  ].join('\n');
  vm.runInContext(ts.transpile(program, { target: ts.ScriptTarget.ES2022 }), context);
  await nextTick();
  return {
    customizer, vuetify, calls, values,
    async select(mode) { context.selectMode(mode); await nextTick(); },
    async system(mode) { changeAppearance(() => { systemTheme = mode; }); await nextTick(); },
  };
}

test('returning from explicit dark mode to system clears the native override even when the rendered color is unchanged', async () => {
  const app = await session();
  await app.select('system');
  assert.equal(app.calls.at(-1), null);
  assert.equal(app.customizer.uiTheme, 'PurpleTheme');
  assert.equal(app.vuetify.theme.global.name.value, 'PurpleTheme');
  assert.equal(app.values.get('themeMode'), 'system');
  await app.system('dark');
  assert.equal(app.customizer.uiTheme, 'PurpleThemeDark');
  await app.system('light');
  assert.equal(app.customizer.uiTheme, 'PurpleTheme');
});

test('saved system mode releases a stale native override at startup', async () => {
  const app = await session({ mode: 'system' });
  assert.equal(app.calls[0], null);
  assert.equal(app.customizer.uiTheme, 'PurpleTheme');
});

test('system mode follows later OS changes while explicit choices retain their appearance', async () => {
  const app = await session({ system: 'dark' });
  await app.select('system');
  assert.equal(app.calls.at(-1), null);
  await app.system('light');
  assert.equal(app.customizer.uiTheme, 'PurpleTheme');
  await app.select('dark');
  await app.system('light');
  assert.equal(app.customizer.uiTheme, 'PurpleThemeDark');
  await app.select('light');
  await app.system('dark');
  assert.equal(app.customizer.uiTheme, 'PurpleTheme');
});

test('browser system mode keeps following the OS without a desktop bridge', async () => {
  const app = await session({ mode: 'system', system: 'light', native: null, desktop: false });
  await app.system('dark');
  assert.equal(app.customizer.uiTheme, 'PurpleThemeDark');
  assert.deepEqual(app.calls, []);
});

test('opening settings preserves both palettes and reset restores their individual defaults', async () => {
  const { theme } = createVuetify({ theme: { defaultTheme: 'PurpleThemeDark', themes: { PurpleTheme, PurpleThemeDark } } });
  const saved = new Map();
  const { binding } = vueSetup('views/Settings.vue', {
    PurpleTheme, PurpleThemeDark, useTheme: () => theme, watch,
    useCustomizerStore: () => ({}), useToastStore: () => ({}), useConfirmDialog: () => ({}),
    useRoute: () => ({ meta: {}, hash: '#settings-appearance' }), useRouter: () => ({}),
    useModuleI18n: () => ({ tm: key => key }), useI18n: () => ({ t: key => key }),
    localStorage: { setItem: (key, value) => saved.set(key, value), removeItem: key => saved.delete(key) },
  });
  const { primaryColor, secondaryColor, resetThemeColors } = binding;
  assert.equal(primaryColor.value, PurpleThemeDark.colors.primary);
  theme.global.name.value = 'PurpleTheme';
  assert.equal(primaryColor.value, PurpleTheme.colors.primary);
  assert.equal(saved.size, 0);

  primaryColor.value = '#247265';
  theme.global.name.value = 'PurpleThemeDark';
  assert.equal(primaryColor.value, '#247265');
  assert.equal(secondaryColor.value, PurpleThemeDark.colors.secondary);
  secondaryColor.value = '#457892';
  assert.equal(saved.get('themePrimary'), '#247265');
  assert.equal(saved.get('themeSecondary'), '#457892');

  resetThemeColors();
  await nextTick();
  assert.equal(saved.size, 0);
  for (const preset of [PurpleTheme, PurpleThemeDark]) {
    for (const key of ['primary', 'darkprimary', 'secondary', 'darksecondary']) {
      assert.equal(theme.themes.value[preset.name].colors[key], preset.colors[key]);
    }
  }
});

test('the light background follows reduced motion and page visibility and releases both listeners', () => {
  const media = Object.assign(new EventTarget(), { matches: false });
  const document = Object.assign(new EventTarget(), { hidden: false });
  let dispose;
  const { binding: { animate } } = vueSetup('components/shared/BrandFlow.vue', {
    document,
    window: { matchMedia(query) {
      assert.equal(query, '(prefers-reduced-motion: reduce)');
      return media;
    } },
    onBeforeUnmount: cleanup => { dispose = cleanup; },
  });

  assert.equal(animate.value, true);
  media.matches = true;
  media.dispatchEvent(new Event('change'));
  assert.equal(animate.value, false);
  document.hidden = true;
  document.dispatchEvent(new Event('visibilitychange'));
  media.matches = false;
  media.dispatchEvent(new Event('change'));
  assert.equal(animate.value, false);
  document.hidden = false;
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(animate.value, true);
  dispose();
  media.matches = true;
  media.dispatchEvent(new Event('change'));
  document.hidden = true;
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(animate.value, true);
});
