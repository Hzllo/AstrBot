import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { nextTick, reactive, watch } from 'vue';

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
