import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import axios from 'axios';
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

function loadAuthStore(loginResponse, me = async () => ({ data: { status: 'ok', data: null } })) {
  const authSession = ref({});
  const storage = new Map();
  const requests = [];
  const events = [];
  const client = {};
  const api = {
    me,
    login: async (payload) => {
      requests.push(payload);
      return { data: { status: 'ok', data: loginResponse } };
    },
    logout: async () => {
      events.push(`logout:${storage.get('token')}`);
      return { data: { status: 'ok' } };
    },
  };
  const recoveryStorage = new Map();
  const { exports, context } = runModule(
    readFileSync(new URL('../src/stores/auth.ts', import.meta.url), 'utf8'),
    {
      pinia: { defineStore: (_id, options) => () => ({ ...options.state(), ...options.actions }) },
      '@/stores/customizer': { clampChatSidebarWidth: (value) => value, useCustomizerStore: () => ({}) },
      '@/utils/chatPreferences': {
        CHAT_PREFERENCES_KEY: 'astrbot.chat.preferences',
        chatPreferences: () => ({ global: {} }),
      },
      '@/router': {
        router: {
          currentRoute: { value: { query: {} } },
          push: (path) => events.push(`push:${path}`),
          replace: path => events.push(`replace:${JSON.stringify(path)}`),
        },
      },
      '@/utils/pluginInstallLink.mjs': { getPluginInstallReturnUrl: () => null },
      '@/api/v1': {
        authApi: api,
        UPGRADE_RECOVERY_EVENT: 'test-upgrade-event',
        UPGRADE_RECOVERY_TOKEN_KEY: 'test-upgrade-token',
        providerApi: {},
        systemConfigApi: { get: async () => ({ data: { data: { config: {} } } }) },
      },
      '@/api/http': {
        httpClient: client,
        authSession,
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
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
    clear: () => storage.clear(),
  };
  context.sessionStorage = {
    setItem: (key, value) => recoveryStorage.set(key, value),
    clear: () => recoveryStorage.clear(),
  };
  context.window = {
    dispatchEvent: () => events.push('upgrade-event'),
    history: { replaceState: (_state, _title, url) => events.push(`history:${url}`) },
    location: { reload: () => events.push('reload') },
  };
  return { store: exports.useAuthStore(), storage, requests, events, authSession, api, client, recoveryStorage };
}

function authenticatedHttp(app) {
  const requests = [];
  const { exports: http, context } = runModule(
    readFileSync(new URL('../src/api/http.ts', import.meta.url), 'utf8'),
    { axios: { default: axios.create(), CanceledError: axios.CanceledError }, vue: { ref: () => app.authSession } },
  );
  Object.assign(context, {
    URL, Headers, Request,
    localStorage: { getItem: key => app.storage.get(key) ?? null, removeItem: key => app.storage.delete(key) },
    window: {
      location: new URL('http://localhost/#/login-challenge'),
      fetch: async (input, init) => { requests.push({ input, init }); return new Response(); },
    },
  });
  http.setupHttpClient();
  return { client: http.httpClient, window: context.window, requests };
}

const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const settle = () => new Promise(resolve => setImmediate(resolve));
const authenticated = id => ({
  data: {
    status: 'ok', data: {
      token: `test-${id}-token`, username: 'astrbot', provider_notice: id,
      tms_user: { userId: id, permissions: [`${id}:read`], expires_at: '2030-01-01T00:00:00Z' },
    },
  },
});

test('login replaces the session even for the same local owner and logout invalidates it before its API resolves', async () => {
  const { store, authSession } = loadAuthStore({
    token: 'test-jwt', username: 'astrbot',
    tms_user: { userId: '1', expires_at: '2030-01-01T00:00:00Z' },
  });
  await store.login('first', 'fake-password');
  const first = authSession.value;
  assert.equal(first.expiresAt, '2030-01-01T00:00:00Z');
  await store.login('second', 'fake-password');
  assert.notEqual(authSession.value, first);
  const loggingOut = store.logout();
  assert.equal(authSession.value, null);
  await loggingOut;
});

test('an account response from before logout or account replacement cannot restore the old account', async () => {
  for (const signedOut of [true, false]) {
    let finish;
    const { store, authSession } = loadAuthStore({}, () => new Promise(resolve => { finish = resolve; }));
    const pending = store.loadAccount();
    store.account = signedOut ? null : { source: 'tms', tms_user: { userId: 'new' } };
    authSession.value = signedOut ? null : {};
    const current = authSession.value;
    finish({ data: { status: 'ok', data: { source: 'tms', tms_user: { userId: 'old' } } } });
    await pending;
    assert.equal(authSession.value, current);
    assert.equal(store.account?.tms_user?.userId, signedOut ? undefined : 'new');
  }
});

test('an old logout completion cannot clear a newer login whether that login is pending or already complete', async () => {
  for (const logoutFirst of [true, false]) {
    const { store, storage, authSession, api, events } = loadAuthStore(authenticated('initial').data.data);
    await store.login('initial', 'fake-password');
    events.length = 0;
    const logout = deferred();
    const login = deferred();
    api.logout = () => logout.promise;
    api.login = () => login.promise;
    const leaving = store.logout();
    const replacing = store.login('new', 'fake-password');
    if (logoutFirst) {
      logout.resolve({ data: { status: 'ok' } });
      await leaving;
      assert.deepEqual(events, []);
      assert.equal(authSession.value, null);
    }
    login.resolve(authenticated('new'));
    await replacing;
    if (!logoutFirst) {
      logout.resolve({ data: { status: 'ok' } });
      await leaving;
    }
    assert.equal(store.account.tms_user.userId, 'new');
    assert.equal(storage.get('token'), 'test-new-token');
    assert.ok(authSession.value);
    assert.deepEqual(events, ['push:/welcome']);
  }
});

test('logout clears the old credentials unless a replacement session succeeds, without interrupting a pending challenge', async t => {
  for (const logoutFirst of [true, false]) {
    for (const outcome of ['failure', 'challenge', 'success']) {
      for (const logoutStatus of [200, 401]) {
        await t.test(`${logoutFirst ? 'logout' : 'login'} responds first, login ${outcome}, logout ${logoutStatus}`, async () => {
          const app = loadAuthStore(authenticated('old').data.data);
          await app.store.login('old', 'fake-password');
          for (const key of ['change_pwd_hint', 'md5_pwd_hint', 'password_upgrade_required']) app.storage.set(key, 'true');
          app.events.length = 0;
          const http = authenticatedHttp(app);
          const logout = deferred();
          const login = deferred();
          const sentHeaders = [];
          app.api.logout = () => http.client.post('/api/v1/auth/logout', undefined, {
            adapter: async config => {
              sentHeaders.push(config.headers.get('Authorization'));
              await logout.promise;
              if (logoutStatus === 401) {
                const error = new Error('Logout rejected');
                error.config = config;
                error.response = { status: 401, data: {}, config };
                throw error;
              }
              return { status: 200, statusText: 'OK', headers: {}, data: { status: 'ok' }, config };
            },
          });
          app.api.login = () => login.promise;
          let meCalls = 0;
          app.api.me = async () => { meCalls++; return { data: { status: 'ok', data: null } }; };
          const leaving = app.store.logout();
          const replacing = app.store.login('new', 'fake-password').then(value => ({ value }), error => ({ error }));
          await settle();
          assert.deepEqual(sentHeaders, ['Bearer test-old-token']);
          assert.equal(await app.store.loadAccount(), null);
          assert.equal(meCalls, 0);
          if (logoutFirst) {
            logout.resolve();
            await leaving;
            assert.equal(app.store.username, '');
            assert.equal(app.storage.has('user'), false);
            assert.equal(app.storage.has('token'), false);
            assert.equal(app.store.has_token(), false);
            assert.deepEqual(app.events, []);
          }
          if (outcome === 'success') login.resolve(authenticated('new'));
          else if (outcome === 'challenge') login.reject({ response: { status: 401, data: { data: { totp_required: true } } } });
          else login.reject(new Error('New login failed'));
          const result = await replacing;
          if (!logoutFirst) {
            logout.resolve();
            await leaving;
          }
          const signedIn = outcome === 'success';
          assert.equal(app.storage.get('token'), signedIn ? 'test-new-token' : undefined);
          assert.equal(app.storage.get('user'), signedIn ? 'astrbot' : undefined);
          assert.equal(app.store.has_token(), signedIn);
          assert.equal(app.store.username, signedIn ? 'astrbot' : '');
          assert.equal(app.store.account?.tms_user.userId, signedIn ? 'new' : undefined);
          assert.equal(Boolean(app.authSession.value), signedIn);
          assert.equal(app.store.providerNotice?.notice, signedIn ? 'new' : undefined);
          for (const key of ['change_pwd_hint', 'md5_pwd_hint', 'password_upgrade_required']) assert.equal(app.storage.has(key), false);
          assert.deepEqual(app.events, signedIn ? ['push:/welcome'] : []);
          assert.equal(http.window.location.hash, '#/login-challenge');
          if (outcome === 'challenge') assert.equal(result.value, 'totp_required');
          if (outcome === 'failure') assert.equal(result.error.message, 'New login failed');
          const headers = await http.client.get('/api/v1/account-probe', {
            adapter: async config => ({ status: 200, statusText: 'OK', headers: {}, data: config.headers, config }),
          });
          assert.equal(headers.data.get('Authorization'), signedIn ? 'Bearer test-new-token' : undefined);
          await http.window.fetch('/api/v1/account-probe');
          assert.equal(new Headers(http.requests.at(-1).init?.headers).get('Authorization'), signedIn ? 'Bearer test-new-token' : null);
        });
      }
    }
  }
});

test('a rejected logout still clears its own session and navigates through the store', async () => {
  for (const path of ['/api/auth/logout', '/api/v1/auth/logout']) {
    const app = loadAuthStore(authenticated('old').data.data);
    await app.store.login('old', 'fake-password');
    app.events.length = 0;
    const http = authenticatedHttp(app);
    app.api.logout = () => http.client.post(path, undefined, {
      adapter: async config => {
        assert.equal(config.headers.get('Authorization'), 'Bearer test-old-token');
        const error = new Error('Logout rejected');
        error.config = config;
        error.response = { status: 401, data: {}, config };
        throw error;
      },
    });
    await app.store.logout();
    assert.equal(app.store.has_token(), false);
    assert.equal(app.storage.has('user'), false);
    assert.equal(app.store.username, '');
    assert.equal(app.store.account, null);
    assert.equal(app.authSession.value, null);
    assert.deepEqual(app.events, ['push:/auth/login']);
    assert.equal(http.window.location.hash, '#/login-challenge');
  }
});

test('account reads during logout are skipped and an earlier me response cannot refill the signed-out session', async () => {
  for (const resolveMeAfterLogout of [true, false]) {
    const { store, storage, authSession, api } = loadAuthStore(authenticated('old').data.data);
    await store.login('old', 'fake-password');
    const me = deferred();
    const logout = deferred();
    let meCalls = 0;
    api.me = () => { meCalls++; return me.promise; };
    api.logout = () => logout.promise;
    const reading = store.loadAccount();
    const leaving = store.logout();
    assert.equal(store.account, null);
    assert.equal(authSession.value, null);
    assert.equal(await store.loadAccount(), null);
    assert.equal(meCalls, 1);
    if (resolveMeAfterLogout) {
      logout.resolve({ data: { status: 'ok' } });
      await leaving;
    }
    me.resolve({ data: { status: 'ok', data: { source: 'tms', tms_user: { userId: 'old' } } } });
    await reading;
    assert.equal(store.account, null);
    assert.equal(authSession.value, null);
    if (!resolveMeAfterLogout) {
      logout.resolve({ data: { status: 'ok' } });
      await leaving;
    }
    assert.equal(storage.has('token'), false);
    assert.equal(await store.loadAccount(), null);
    assert.equal(meCalls, 1);
  }
});

test('the latest login wins regardless of the order in which login responses arrive', async () => {
  for (const olderFirst of [true, false]) {
    const { store, storage, authSession, api, events } = loadAuthStore({});
    const old = deferred();
    const latest = deferred();
    api.login = payload => payload.username === 'old' ? old.promise : latest.promise;
    const first = store.login('old', 'fake-password');
    const second = store.login('new', 'fake-password');
    if (olderFirst) {
      old.resolve(authenticated('old'));
      await first;
      assert.equal(storage.has('token'), false);
      assert.equal(store.account, null);
      assert.deepEqual(events, []);
    }
    latest.resolve(authenticated('new'));
    await second;
    const session = authSession.value;
    if (!olderFirst) {
      old.resolve(authenticated('old'));
      await first;
    }
    assert.equal(storage.get('token'), 'test-new-token');
    assert.equal(store.account.tms_user.userId, 'new');
    assert.equal(store.providerNotice.notice, 'new');
    assert.equal(authSession.value, session);
    assert.deepEqual(events, ['push:/welcome']);
  }
});

test('logout invalidates a pending login and stale login errors or challenges do not affect a newer login', async () => {
  const app = loadAuthStore({});
  const pending = deferred();
  app.api.login = () => pending.promise;
  const login = app.store.login('old', 'fake-password');
  await app.store.logout();
  pending.resolve(authenticated('old'));
  await login;
  assert.equal(app.storage.has('token'), false);
  assert.equal(app.authSession.value, null);
  assert.equal(app.store.account, null);
  assert.deepEqual(app.events.filter(event => event.startsWith('push:')), ['push:/auth/login']);

  for (const error of [new Error('old failure'), { response: { status: 401, data: { data: { totp_required: true } } } }]) {
    const app = loadAuthStore(authenticated('new').data.data);
    const old = deferred();
    app.api.login = payload => payload.username === 'old' ? old.promise : Promise.resolve(authenticated('new'));
    const first = app.store.login('old', 'fake-password');
    await app.store.login('new', 'fake-password');
    old.reject(error);
    assert.equal(await first, undefined);
    assert.equal(app.storage.get('token'), 'test-new-token');
    assert.equal(app.store.account.tms_user.userId, 'new');
    assert.deepEqual(app.events, ['push:/welcome']);
  }
});

test('an outdated login cannot redirect after a newer login or logout while onboarding is pending', async () => {
  for (const loggingOut of [true, false]) {
    const { store, api, events, storage } = loadAuthStore({});
    const onboarding = deferred();
    api.login = payload => Promise.resolve(authenticated(payload.username));
    store.checkOnboardingCompleted = () => onboarding.promise;
    const first = store.login('old', 'fake-password');
    await settle();
    assert.equal(storage.get('token'), 'test-old-token');
    if (loggingOut) {
      await store.logout();
    } else {
      store.checkOnboardingCompleted = async () => true;
      await store.login('new', 'fake-password');
    }
    onboarding.resolve(false);
    await first;
    assert.deepEqual(events.filter(event => event.startsWith('push:')),
      [loggingOut ? 'push:/auth/login' : 'push:/dashboard/default']);
    assert.equal(storage.get('token'), loggingOut ? undefined : 'test-new-token');
  }
});

test('late legacy recovery and setup responses cannot replace a newer login', async () => {
  const app = loadAuthStore({});
  const version = deferred();
  app.client.get = () => version.promise;
  app.api.login = payload => Promise.resolve({ ...authenticated(payload.username), legacyFallback: payload.username === 'old' });
  const old = app.store.login('old', 'fake-password');
  await settle();
  await app.store.login('new', 'fake-password');
  version.resolve({ status: 200, data: { data: { version: 'new-core', dashboard_version: 'old-dashboard' } } });
  await old;
  assert.equal(app.recoveryStorage.size, 0);
  assert.equal(app.store.account.tms_user.userId, 'new');
  assert.deepEqual(app.events, ['push:/welcome']);

  const setup = deferred();
  app.api.setup = () => setup.promise;
  const configuring = app.store.setup('setup-user', 'fake-password', 'fake-password');
  await app.store.login('latest', 'fake-password');
  setup.resolve(authenticated('setup-user'));
  await configuring;
  assert.equal(app.storage.get('token'), 'test-latest-token');
  assert.equal(app.store.account.tms_user.userId, 'latest');
  assert.deepEqual(app.events, ['push:/welcome', 'push:/welcome']);
});

test('current setup, account refresh and two-factor challenges retain their existing behavior', async () => {
  const app = loadAuthStore({});
  app.api.setup = async payload => {
    assert.equal(payload.confirm_password, 'fake-password');
    const result = authenticated('setup-user');
    result.data.data.onboarding_required = true;
    return result;
  };
  await app.store.setup('setup-user', 'fake-password', 'fake-password');
  assert.equal(app.storage.get('token'), 'test-setup-user-token');
  assert.deepEqual(app.events, ['replace:"/chat/onboarding"']);
  app.api.me = async () => ({ data: { status: 'ok', data: {
    source: 'tms', tms_user: { userId: 'setup-user', expires_at: '2031-01-01T00:00:00Z' },
  } } });
  await app.store.loadAccount();
  assert.equal(app.authSession.value.expiresAt, '2031-01-01T00:00:00Z');
  app.api.login = async () => { throw { response: { status: 401, data: { data: { totp_required: true } } } }; };
  assert.equal(await app.store.login('setup-user', 'fake-password'), 'totp_required');
  assert.equal(app.store.account.tms_user.userId, 'setup-user');
});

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
    local_data_id: 'first-install',
    provider_notice: 'no_config',
    provider_reason: 'NO_API_KEY',
  });

  await store.login('tms-user', 'fake-password');
  assert.deepEqual({ ...store.providerNotice }, { notice: 'no_config', reason: 'NO_API_KEY' });
  assert.deepEqual(events, ['push:/welcome']);

  await store.logout();
  assert.deepEqual(events.slice(-2), ['logout:haulbot-jwt', 'push:/auth/login']);
  assert.equal(storage.get('token'), undefined);
});

test('local emergency login sends source=local', async () => {
  const { store, requests, storage } = loadAuthStore({ token: 'jwt', username: 'astrbot' });
  storage.set('astrbot.chat.preferences', 'my draft');

  await store.login('astrbot', 'fake-password', undefined, false, 'local');

  assert.equal(requests[0].source, 'local');
  assert.equal(store.account, null);
  assert.equal(storage.get('astrbot.chat.preferences'), 'my draft');
});

async function mountLoginForm(localLoginEnabled, environmentOverridden = false, store = {}, bridge) {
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
      '@/stores/auth': { useAuthStore: () => store },
      '@/utils/desktopRuntime': {
        getDesktopRuntimeInfo: async () => ({ isDesktopRuntime: !!bridge, bridge }),
      },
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

test('TMS login clears old site data only when the local data identity changes', async () => {
  const login = { ...authenticated('first').data.data, local_data_id: 'data-one' };
  const { store, storage, recoveryStorage, events } = loadAuthStore(login);
  storage.set('astrbot.chat.preferences', 'legacy drafts');
  recoveryStorage.set('astrbot:last_chat_route', 'old');
  await store.login('first', 'fake-password');
  assert.equal(storage.has('astrbot.chat.preferences'), false);
  assert.equal(recoveryStorage.size, 0);
  assert.deepEqual(events, ['history:#/welcome', 'reload']);

  storage.set('astrbot.chat.preferences', 'my draft');
  await store.logout();
  await store.login('same-account-alias', 'fake-password');
  assert.equal(storage.get('astrbot.chat.preferences'), 'my draft');
  assert.equal(events.at(-1), 'push:/welcome');

  await store.logout();
  login.local_data_id = 'fresh-data';
  events.length = 0;
  store.checkOnboardingCompleted = async () => true;
  await store.login('first', 'fake-password');
  assert.equal(storage.has('astrbot.chat.preferences'), false);
  assert.deepEqual(events, ['history:#/dashboard/default', 'reload']);
});

function loginFacade(login, post) {
  return runModule(readFileSync(new URL('../src/api/v1.ts', import.meta.url), 'utf8'), {
    './generated/openapi-v1': { client: { setConfig() {} }, login },
    './http': { httpClient: { post } },
  }).exports.authApi.login;
}

const switchId = 'a'.repeat(32);
const switchResponse = () => ({
  status: 409,
  data: { status: 'error', message: 'Confirm the switch', data: { account_switch_id: switchId } },
});

test('the login API distinguishes a TMS switch from errors and still supports the legacy login endpoint', async () => {
  const response = switchResponse();
  const legacy = [];
  const login = loginFacade(async () => { throw { response }; }, async path => {
    legacy.push(path);
    return authenticated('old');
  });
  assert.equal((await login({ source: 'tms' })).accountSwitchId, switchId);
  await assert.rejects(login({ source: 'local' }));
  response.data.data = {};
  await assert.rejects(login({ source: 'tms' }));
  assert.deepEqual(legacy, []);
  response.status = 404;
  assert.equal((await login({ source: 'tms' })).legacyFallback, true);
  assert.deepEqual(legacy, ['/api/auth/login']);
});

test('account switching requires the desktop confirmation and retries the same login only once', async t => {
  for (const result of ['browser', 'cancelled', 'failed', 'ok', 'conflict']) {
    await t.test(result, async () => {
      const { store, storage, events, recoveryStorage, api, requests } = loadAuthStore({});
      storage.set('astrbot.chat.preferences', 'first account drafts');
      recoveryStorage.set('astrbot:last_chat_route', 'old');
      api.login = loginFacade(async ({ body }) => {
        requests.push({ ...body });
        if (requests.length === 1 || result === 'conflict') {
          throw { response: switchResponse() };
        }
        const response = authenticated('second');
        response.data.data.local_data_id = 'second-data';
        return response;
      });
      const approved = ['ok', 'conflict'].includes(result);
      const calls = [];
      const bridge = result === 'browser' ? undefined : {
        switchAccount: async (...args) => {
          calls.push(args);
          assert.equal(storage.get('astrbot.chat.preferences'), 'first account drafts');
          assert.equal(storage.has('token'), false);
          return { ok: approved, reason: approved ? null : result };
        },
      };
      const mounted = await mountLoginForm(false, false, store, bridge);
      const { form } = mounted;
      form.username.value = 'second';
      form.password.value = 'fake-password';
      await Promise.all([form.submitAccountStage(), form.submitAccountStage()]);
      assert.deepEqual(calls, bridge ? [[switchId]] : []);
      assert.equal(requests.length, approved ? 2 : 1);
      assert.equal(form.loading.value, false);
      assert.equal(storage.has('astrbot.chat.preferences'), !approved);
      assert.equal(recoveryStorage.has('astrbot:last_chat_route'), !approved);
      assert.equal(storage.has('token'), result === 'ok');
      if (approved) assert.deepEqual(requests[1], requests[0]);
      if (result === 'ok') {
        assert.deepEqual(events, ['history:#/welcome', 'reload']);
        assert.equal(store.account.tms_user.userId, 'second');
      } else {
        assert.deepEqual(events, []);
        assert.equal(store.account, null);
        if (result !== 'cancelled') {
          const key = result === 'browser' ? 'tms.switchInDesktop' : 'tms.switchFailed';
          assert.ok((await renderMountedLogin(mounted)).includes(key));
          form.t = key => `en:${key}`;
          assert.ok((await renderMountedLogin(mounted)).includes(`en:${key}`));
          assert.equal(form.username.value, 'second');
        } else {
          assert.equal(form.apiError.value, '');
        }
      }
    });
  }
});

async function renderLoginForm(localLoginEnabled, environmentOverridden = false) {
  return renderMountedLogin(await mountLoginForm(localLoginEnabled, environmentOverridden));
}

async function renderMountedLogin({ form, template }) {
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
