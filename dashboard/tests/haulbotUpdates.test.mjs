import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import { setImmediate } from 'node:timers/promises';
import { reactive, watch } from 'vue';
import MarkdownIt from 'markdown-it-ts';
import { vueSetup } from './helpers/vueSetup.mjs';
import { checkBrowserRelease } from '../src/api/haulbotReleases.ts';
import ts from 'typescript';
import * as chatNavigation from '../src/router/chatNavigation.ts';

const source = readFileSync(
  new URL('../src/layouts/full/vertical-header/VerticalHeader.vue', import.meta.url),
  'utf8',
);
for (const desktop of [false, true]) {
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
    assert.equal(vm.runInContext('updateDialog.value', context), false);
    assert.match(source, /@click="updateDialog = true"/);
    assert.match(source, /<HaulBotUpdateDialog v-model="updateDialog" :desktop="isDesktopReleaseMode"/);
  });
}

const latest = {
  name: 'HaulBot v4.30.10', tag_name: 'v4.30.10',
  prerelease: false, draft: false, body: '## Release notes',
};

test('browser checks only the public HaulBot release without sending credentials', async (t) => {
  const signal = new AbortController().signal;
  let response = Response.json(latest);
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, 'https://api.github.com/repos/Hzllo/HaulBot-desktop/releases/latest');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.headers, undefined);
    assert.equal(options.signal, signal);
    return response.clone();
  });
  const check = (version = '4.30.4') => checkBrowserRelease(version, signal);
  assert.deepEqual(await check(), {
    ok: true, currentVersion: '4.30.4', latestVersion: '4.30.10', hasUpdate: true, notes: latest.body,
    downloads: [],
  });
  assert.equal((await check('4.30.10')).hasUpdate, false);
  assert.equal((await check('4.30.10-beta.1')).hasUpdate, true);
  assert.equal((await check('4.31.0')).hasUpdate, false);
  for (const patch of [{ draft: true }, { prerelease: true }, { name: 'Other product' },
    { tag_name: 'v4.30.10-rc.1', name: 'HaulBot v4.30.10-rc.1' }]) {
    response = Response.json({ ...latest, ...patch });
    assert.equal((await check()).ok, false);
  }
  response = new Response(null, { status: 404 });
  assert.deepEqual(await check(), { ok: true, currentVersion: '4.30.4', hasUpdate: false });
  for (const status of [403, 429]) {
    response = new Response(null, { status });
    assert.equal((await check()).reason, 'rateLimited');
  }
  response = new Response(null, { status: 500 });
  await assert.rejects(check());
});

test('browser download buttons use only matching direct assets, never a release page or supplied URL', async (t) => {
  const mac = 'HaulBot_4.30.10_macos_arm64.dmg';
  const windows = 'HaulBot_4.30.10_windows_x64_setup.exe';
  const prefix = 'https://github.com/Hzllo/HaulBot-desktop/releases/download/v4.30.10/';
  const assets = [mac, windows, 'HaulBot_4.30.10_test_macos_arm64.dmg', 'HaulBot_4.30.11_windows_x64_setup.exe']
    .map(name => ({ name, size: 100, browser_download_url: 'https://example.invalid' }));
  t.mock.method(globalThis, 'fetch', async () => Response.json({ ...latest, assets }));
  const check = (version = '4.30.4') => checkBrowserRelease(version, new AbortController().signal);
  let system;
  Object.defineProperty(navigator, 'userAgentData', {
    configurable: true, value: { getHighEntropyValues: async () => system },
  });
  t.after(() => { delete navigator.userAgentData; });
  const macDownload = { platform: 'macOS ARM64', url: prefix + mac };
  const windowsDownload = { platform: 'Windows x64', url: prefix + windows };
  assert.deepEqual((await check()).downloads, [macDownload, windowsDownload]);
  system = { platform: 'macOS', architecture: 'arm', bitness: '64' };
  assert.deepEqual((await check()).downloads, [macDownload]);
  system = { platform: 'Windows', architecture: 'x86', bitness: '64' };
  assert.deepEqual((await check()).downloads, [windowsDownload]);
  assert.deepEqual((await check('4.30.10')).downloads, []);
  system = { platform: 'macOS', architecture: 'x86', bitness: '64' };
  assert.deepEqual((await check()).downloads, []);
  assets.splice(0, 2);
  system = undefined;
  assert.deepEqual((await check()).downloads, []);
});

function updateDialog(bridge, browser) {
  const props = reactive({ modelValue: false, desktop: !!bridge });
  const { binding } = vueSetup('layouts/full/vertical-header/HaulBotUpdateDialog.vue', {
    watch, setTimeout, clearTimeout, AbortController, MarkdownIt,
    window: { astrbotAppUpdater: bridge },
    defineProps: () => props, defineEmits() {},
    useCommonStore: () => ({ astrbotVersion: '4.30.4', fetchAstrBotVersion: async () => '4.30.4' }),
    checkBrowserRelease: browser,
  });
  return { props, binding };
}

test('the browser dialog checks on open, can retry after failure and never starts a download', async () => {
  let calls = 0;
  const { props, binding } = updateDialog(undefined, async (current, signal) => {
    calls++;
    assert.equal(current, '4.30.4');
    assert.equal(signal.aborted, false);
    if (calls === 1) throw new Error('offline');
    return { ok: true, latestVersion: '4.30.10', hasUpdate: true };
  });
  assert.equal(calls, 0);
  props.modelValue = true;
  await setImmediate();
  assert.equal(binding.error.value, 'checkFailed');
  await binding.check();
  assert.equal(calls, 2);
  assert.equal(binding.error.value, '');
  assert.equal(binding.result.value.latestVersion, '4.30.10');
  assert.equal(binding.result.value.installerName, undefined);
});

test('desktop downloads only after confirmation, survives closing and reopening, and never installs', async () => {
  const calls = [];
  let complete;
  const { props, binding } = updateDialog({
    async checkForAppUpdate() {
      calls.push('check');
      return { ok: true, hasUpdate: true, latestVersion: '4.30.10', installerName: 'HaulBot_4.30.10_macos_arm64.dmg' };
    },
    async downloadAppUpdate(version, progress) {
      calls.push(version);
      progress(42);
      return new Promise(resolve => { complete = resolve; });
    },
    installAppUpdate() { calls.push('install'); },
  });
  assert.deepEqual(calls, []);
  props.modelValue = true;
  await setImmediate();
  assert.deepEqual(calls, ['check']);
  const pending = binding.download();
  await binding.download();
  assert.equal(binding.progress.value, 42);
  props.modelValue = false;
  await setImmediate();
  props.modelValue = true;
  await setImmediate();
  assert.equal(binding.downloading.value, true);
  complete({ ok: true, path: 'Downloads/HaulBot_4.30.10_macos_arm64.dmg' });
  await pending;
  assert.equal(binding.savedPath.value, 'Downloads/HaulBot_4.30.10_macos_arm64.dmg');
  assert.deepEqual(calls, ['check', '4.30.10']);
});

test('a failed background download remains visible on reopen until dismissed or retried', async () => {
  let complete;
  let checks = 0;
  const { props, binding } = updateDialog({
    checkForAppUpdate: async () => ++checks === 1
      ? { ok: true, hasUpdate: true, latestVersion: '4.30.10', installerName: 'HaulBot_4.30.10_windows_x64_setup.exe' }
      : { ok: false, reason: 'testBuild' },
    downloadAppUpdate: () => new Promise(resolve => { complete = resolve; }),
  });
  props.modelValue = true;
  await setImmediate();
  const pending = binding.download();
  props.modelValue = false;
  await setImmediate();
  complete({ ok: false, reason: 'checksum' });
  await pending;
  props.modelValue = true;
  await setImmediate();
  assert.equal(binding.error.value, 'checksum');
  assert.equal(binding.downloading.value, false);
  assert.equal(binding.savedPath.value, '');
  assert.equal(checks, 1);
  await binding.check();
  assert.equal(binding.error.value, 'testBuild');
  assert.equal(binding.result.value, undefined);
});
