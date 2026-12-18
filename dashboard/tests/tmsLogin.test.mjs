import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { createSSRApp, h, ref } from 'vue';
import { parse } from 'vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';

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
  const events = [];
  const { exports, context } = runModule(
    readFileSync(new URL('../src/stores/auth.ts', import.meta.url), 'utf8'),
    {
      pinia: { defineStore: (_id, options) => () => ({ ...options.state(), ...options.actions }) },
      '@/stores/customizer': { clampChatSidebarWidth: (value) => value, useCustomizerStore: () => ({}) },
      '@/utils/chatPreferences': { chatPreferences: () => ({ global: {} }) },
      '@/router': {
        router: {
          currentRoute: { value: { query: {} } },
          push: (path) => events.push(`push:${path}`),
          replace: () => {},
        },
      },
      '@/utils/pluginInstallLink.mjs': { getPluginInstallReturnUrl: () => null },
      '@/api/v1': {
        authApi: {
          login: async (payload) => {
            requests.push(payload);
            return { data: { status: 'ok', data: loginResponse } };
          },
          logout: async () => {
            events.push(`logout:${storage.get('token')}`);
            return { data: { status: 'ok' } };
          },
        },
        providerApi: {},
        systemConfigApi: { get: async () => ({ data: { data: { config: {} } } }) },
      },
      '@/api/http': {
        httpClient: {},
        getAuthSession: () => storage.get('token') ?? null,
        setAuthToken: (token) => {
          if (token === null) storage.delete('token');
          else storage.set('token', token);
        },
      },
      '@/composables/useProviderModelSelection': {
        useProviderModelSelection: () => ({ resetSelection: () => {} }),
      },
    },
  );
  context.localStorage = {
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  };
  return { store: exports.useAuthStore(), storage, requests, events };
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

test('TMS login keeps the provider notice and logout calls the API before dropping the token', async () => {
  const { store, storage, events } = loadAuthStore({
    token: 'haulbot-jwt',
    username: 'astrbot',
    tms_user: { userId: '1', username: 'u', permissions: [] },
    provider_notice: 'no_config',
    provider_reason: 'NO_API_KEY',
  });

  await store.login('tms-user', 'fake-password');
  assert.deepEqual({ ...store.providerNotice }, { notice: 'no_config', reason: 'NO_API_KEY' });

  await store.logout();
  assert.deepEqual(events.slice(-2), ['logout:haulbot-jwt', 'push:/auth/login']);
  assert.equal(storage.get('token'), undefined);
});

test('local emergency login sends source=local', async () => {
  const { store, requests } = loadAuthStore({ token: 'jwt', username: 'astrbot' });

  await store.login('astrbot', 'fake-password', undefined, false, 'local');

  assert.equal(requests[0].source, 'local');
  assert.equal(store.account, null);
});

async function mountLoginForm(localLoginEnabled, environmentOverridden = false) {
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
          setupStatus: async () => ({
            data: {
              data: {
                local_login_enabled: localLoginEnabled,
                environment_overridden: environmentOverridden,
              },
            },
          }),
        },
      },
      '@/stores/auth': { useAuthStore: () => ({}) },
      '@/i18n/composables': { useModuleI18n: () => ({ tm: (key) => key }) },
      '@/utils/toast': { useToast: () => ({ warning: () => {} }) },
      './stages/AuthStageAccount.vue': {},
      './stages/AuthStageTotp.vue': {},
      './stages/AuthStageRecovery.vue': {},
    },
    'function defineExpose() {}\nmodule.exports.form = { t, username, password, totpCode, trustTotpDevice, recoveryCode, loading, apiError, stage, source, localLoginEnabled, environmentOverridden, toggleSource, goToAccountStage, goToTotpStage, goToRecoveryStage, submitAccountStage, submitTotpStage, submitRecoveryStage };',
  );
  for (const callback of mounted) await callback();
  return { form: exports.form, template: descriptor.template.content };
}

async function renderLoginForm(localLoginEnabled, environmentOverridden = false) {
  const { form, template } = await mountLoginForm(localLoginEnabled, environmentOverridden);
  const app = createSSRApp({ template, setup: () => form });
  for (const name of ['AuthStageAccount', 'AuthStageTotp', 'AuthStageRecovery']) {
    app.component(name, { render: () => h('section', name) });
  }
  app.config.compilerOptions.isCustomElement = (tag) => tag.startsWith('v-');
  return renderToString(app);
}

test('the account stage renders only the account form', async () => {
  const closed = await renderLoginForm(false);
  assert.match(closed, /AuthStageAccount/);
  assert.doesNotMatch(closed, /AuthStageTotp|AuthStageRecovery/);
  assert.doesNotMatch(closed, /tms\.useLocal/);

  const open = await renderLoginForm(true);
  assert.match(open, /AuthStageAccount/);
  assert.match(open, /tms\.useLocal/);
  assert.doesNotMatch(open, /AuthStageTotp|AuthStageRecovery/);
});

test('the local emergency entry is hidden unless the core enables it', async () => {
  const closed = await mountLoginForm(false);
  assert.equal(closed.form.localLoginEnabled.value, false);

  const open = await mountLoginForm(true);
  assert.equal(open.form.localLoginEnabled.value, true);
  assert.equal(open.form.source.value, 'tms');
  open.form.toggleSource();
  assert.equal(open.form.source.value, 'local');
});

test('the login form shows the test environment banner only for overridden addresses', async () => {
  assert.doesNotMatch(await renderLoginForm(false), /tms\.testEnvironment/);
  assert.match(await renderLoginForm(false, true), /tms\.testEnvironment/);
});


test('an old logout response cannot clear a session established in another tab', async () => {
  const { store, storage, events } = loadAuthStore({ token: 'session-a', username: 'owner-a' });
  await store.login('a', 'fake-password');
  const logout = store.logout();
  storage.set('token', 'session-b');
  storage.set('user', 'owner-b');
  await logout;
  assert.equal(storage.get('token'), 'session-b');
  assert.equal(storage.get('user'), 'owner-b');
  assert.equal(events.includes('push:/auth/login'), false);
});
