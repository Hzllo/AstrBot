import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';

const source = readFileSync(
  new URL('../src/layouts/full/vertical-header/VerticalHeader.vue', import.meta.url),
  'utf8',
);
const handleUpdateClick = source.match(/function handleUpdateClick\(\) \{[\s\S]*?^\}/m)?.[0];
assert.ok(handleUpdateClick, 'The header must expose its update action.');

for (const desktop of [false, true]) {
  test(`the ${desktop ? 'desktop' : 'browser'} update action opens manual installation without checking upstream`, () => {
    const requests = [];
    const context = vm.createContext({
      isDesktopReleaseMode: { value: desktop },
      manualUpdateDialog: { value: false },
      updateStatusDialog: { value: false },
      checkUpdate: () => requests.push('core'),
      getReleases: () => requests.push('releases'),
      checkDesktopUpdate: () => requests.push('desktop'),
    });
    vm.runInContext(handleUpdateClick, context);
    context.handleUpdateClick();
    assert.deepEqual(requests, []);
    assert.equal(context.manualUpdateDialog.value, true);
  });

  test(`the ${desktop ? 'desktop' : 'browser'} header mounts without starting an update check`, async () => {
    const requests = [];
    const mounted = [];
    const script = source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1];
    const store = { getStartTime: () => 0, setAstrBotVersion: () => {} };
    const storage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
    const context = vm.createContext({
      console,
      setTimeout,
      ref: (value) => ({ value }),
      computed: (value) => value,
      watch: () => {},
      onMounted: (callback) => mounted.push(callback),
      useCustomizerStore: () => ({ uiTheme: 'Light' }),
      useCommonStore: () => store,
      useAuthStore: () => ({ loadAccount: async () => null }),
      useChatHeaderStore: () => ({}),
      useHeaderContextStore: () => ({}),
      useMobileDrawerStore: () => ({}),
      useTheme: () => ({}),
      useDisplay: () => ({ smAndDown: { value: false }, width: { value: 1200 } }),
      useI18n: () => ({ t: (key) => key }),
      useModuleI18n: () => ({ tm: (key) => key }),
      useRoute: () => ({ path: '/', fullPath: '/', params: {} }),
      useLanguageSwitcher: () => ({}),
      statsApi: {
        version: async () => {
          requests.push('version');
          return { data: { data: { version: '4.30.0-beta.2' } } };
        },
      },
      updatesApi: new Proxy({}, { get: (_, name) => () => requests.push(name) }),
      getDesktopRuntimeInfo: async () => ({ isDesktopRuntime: desktop }),
      window: { astrbotDesktop: { isDesktop: desktop } },
      document: { documentElement: { dataset: {} }, querySelector: () => null },
      localStorage: storage,
      sessionStorage: storage,
    });
    vm.runInContext(ts.transpile(script.replace(/^import .*;$/gm, '')), context);
    for (const callback of mounted) await callback();
    assert.deepEqual(requests, ['version']);
    context.handleUpdateClick();
    assert.equal(vm.runInContext('manualUpdateDialog.value', context), true);
    assert.deepEqual(requests, ['version']);
  });
}
