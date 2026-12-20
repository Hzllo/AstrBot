import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import * as chatNavigation from '../src/router/chatNavigation.ts';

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
    const modules = {
      vue: {
        ref: (value) => ({ value }), computed: (value) => value, watch() {},
        onMounted: (callback) => mounted.push(callback),
      },
      '@/stores/customizer': { useCustomizerStore: () => ({ uiTheme: 'Light' }) },
      '@/stores/common': { useCommonStore: () => store },
      '@/stores/auth': { useAuthStore: () => ({ loadAccount: async () => null }) },
      '@/stores/chatHeader': { useChatHeaderStore: () => ({}) },
      '@/stores/headerContext': { useHeaderContextStore: () => ({}) },
      '@/stores/mobileDrawer': { useMobileDrawerStore: () => ({}) },
      vuetify: {
        useTheme: () => ({}),
        useDisplay: () => ({ smAndDown: { value: false }, width: { value: 1200 } }),
      },
      '@/i18n/composables': {
        useI18n: () => ({ t: (key) => key }),
        useModuleI18n: () => ({ tm: (key) => key }),
        useLanguageSwitcher: () => ({}),
      },
      'vue-router': { useRoute: () => ({ path: '/', fullPath: '/', params: {}, meta: {} }) },
      '@/api/v1': {
        statsApi: {
          version: async () => {
            requests.push('version');
            return { data: { data: { version: '4.30.0-beta.2' } } };
          },
        },
        updatesApi: new Proxy({}, { get: (_, name) => () => requests.push(name) }),
      },
      '@/utils/desktopRuntime': { getDesktopRuntimeInfo: async () => ({ isDesktopRuntime: desktop }) },
      '@/router/chatNavigation': chatNavigation,
    };
    const module = { exports: {} };
    const context = vm.createContext({
      module, exports: module.exports,
      require(name) {
        assert.ok(name in modules, `unexpected import ${name}`);
        return modules[name];
      },
      console,
      setTimeout,
      window: { astrbotDesktop: { isDesktop: desktop } },
      document: { documentElement: { dataset: {} }, querySelector: () => null },
      localStorage: storage,
      sessionStorage: storage,
    });
    vm.runInContext(ts.transpileModule(script, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText, context);
    for (const callback of mounted) await callback();
    assert.deepEqual(requests, ['version']);
    context.handleUpdateClick();
    assert.equal(vm.runInContext('manualUpdateDialog.value', context), true);
    assert.deepEqual(requests, ['version']);
  });
}
