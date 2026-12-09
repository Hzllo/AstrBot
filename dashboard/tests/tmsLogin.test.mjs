import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { ref } from 'vue';
import { parse } from 'vue/compiler-sfc';

function runModule(source, modules, exposed = '') {
  const { outputText } = ts.transpileModule(`${source}\n${exposed}`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  const context = vm.createContext({
    module,
    exports: module.exports,
    require: (name) => {
      assert.ok(name in modules, `unexpected import ${name}`);
      return modules[name];
    },
    console,
    Promise,
    String,
    CustomEvent: class {},
  });
  vm.runInContext(outputText, context);
  return { exports: module.exports, context };
}

function loadAuthStore(loginResponse) {
  const storage = new Map();
  const requests = [];
  const { exports, context } = runModule(
    readFileSync(new URL('../src/stores/auth.ts', import.meta.url), 'utf8'),
    {
      pinia: { defineStore: (_id, options) => () => ({ ...options.state(), ...options.actions }) },
      '@/stores/customizer': { clampChatSidebarWidth: (value) => value, useCustomizerStore: () => ({}) },
      '@/utils/chatPreferences': { chatPreferences: () => ({ global: {} }) },
      '@/router': {
        router: { currentRoute: { value: { query: {} } }, push: () => {}, replace: () => {} },
      },
      '@/utils/pluginInstallLink.mjs': { getPluginInstallReturnUrl: () => null },
      '@/api/v1': {
        authApi: {
          login: async (payload) => {
            requests.push(payload);
            return { data: { status: 'ok', data: loginResponse } };
          },
        },
        providerApi: {},
        systemConfigApi: { get: async () => ({ data: { data: { config: {} } } }) },
      },
      '@/api/http': { httpClient: {} },
      '@/composables/useProviderModelSelection': { useProviderModelSelection: () => ({}) },
    },
  );
  context.localStorage = {
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  };
  return { store: exports.useAuthStore(), storage, requests };
}

test('TMS login sends source=tms and keeps the local owner as localStorage.user', async () => {
  const tmsUser = { userId: '100000000000000001', username: '测试用户', permissions: ['a'] };
  const { store, storage, requests } = loadAuthStore({
    token: 'haulbot-jwt',
    username: 'astrbot',
    tms_user: tmsUser,
  });

  await store.login('tms-user', 'fake-password');

  assert.equal(requests[0].source, 'tms');
  assert.equal(storage.get('user'), 'astrbot');
  assert.equal(storage.get('token'), 'haulbot-jwt');
  assert.equal(store.account.source, 'tms');
  assert.equal(store.account.tms_user.username, '测试用户');
});

test('local emergency login sends source=local', async () => {
  const { store, requests } = loadAuthStore({ token: 'jwt', username: 'astrbot' });

  await store.login('astrbot', 'fake-password', undefined, false, 'local');

  assert.equal(requests[0].source, 'local');
  assert.equal(store.account, null);
});

async function mountLoginForm(localLoginEnabled) {
  const { descriptor } = parse(
    readFileSync(new URL('../src/views/authentication/authForms/AuthLogin.vue', import.meta.url), 'utf8'),
  );
  const mounted = [];
  const { exports } = runModule(
    descriptor.scriptSetup.content,
    {
      vue: { ref, onMounted: (callback) => mounted.push(callback) },
      '@/api/v1': {
        authApi: {
          setupStatus: async () => ({ data: { data: { local_login_enabled: localLoginEnabled } } }),
        },
      },
      '@/stores/auth': { useAuthStore: () => ({}) },
      '@/i18n/composables': { useModuleI18n: () => ({ tm: (key) => key }) },
      './stages/AuthStageAccount.vue': {},
      './stages/AuthStageTotp.vue': {},
      './stages/AuthStageRecovery.vue': {},
    },
    'function defineExpose() {}\nmodule.exports.form = { localLoginEnabled, source, toggleSource };',
  );
  for (const callback of mounted) await callback();
  return { form: exports.form, template: descriptor.template.content };
}

test('the local emergency entry is hidden unless the core enables it', async () => {
  const closed = await mountLoginForm(false);
  assert.equal(closed.form.localLoginEnabled.value, false);
  assert.match(closed.template, /v-if="localLoginEnabled && stage === 'account'"/);

  const open = await mountLoginForm(true);
  assert.equal(open.form.localLoginEnabled.value, true);
  assert.equal(open.form.source.value, 'tms');
  open.form.toggleSource();
  assert.equal(open.form.source.value, 'local');
});
