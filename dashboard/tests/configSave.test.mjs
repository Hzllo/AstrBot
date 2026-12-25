import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { parse } from 'vue/compiler-sfc';

const { descriptor } = parse(readFileSync(new URL('../src/views/ConfigPage.vue', import.meta.url), 'utf8'));
const program = ts.createSourceFile('ConfigPage.js', descriptor.script.content, ts.ScriptTarget.Latest, true);
const source = program.statements.filter(node => !ts.isImportDeclaration(node))
  .map(node => node.getText(program)).join('\n').replace('export default', 'globalThis.component =');
const ok = () => ({ status: 200, data: { status: 'ok' } });
const flush = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };

function setup(system = false) {
  const requests = [], loaded = [], routes = [];
  const update = (...args) => new Promise((resolve, reject) => requests.push({ args, resolve, reject }));
  const context = vm.createContext({
    configProfileApi: { update }, systemConfigApi: { update },
    ...Object.fromEntries(['AstrBotCoreConfigWrapper', 'SessionMappingsDialog', 'ConfigProfileMenu', 'StandaloneChat',
      'VueMonacoEditor', 'UnsavedChangesConfirmDialog', 'DashboardTwoFactorDialog'].map(name => [name, {}])),
  });
  vm.runInContext(source, context);
  const component = context.component;
  const app = { ...component.data(), fetched: true, isSystemConfig: system,
    selectedConfigID: 'default', currentConfigId: 'default', config_data: { value: 'draft' },
    originalConfigData: { value: 'saved' }, lastSavedConfigSnapshot: '{"value":"saved"}', hasUnsavedChanges: true,
    tm: key => key, tmMeta: key => key,
    $refs: { configForm: { validate: async () => ({ valid: true }) }, unsavedChangesDialog: { open: async () => true } },
    $router: { replace: path => routes.push(path) },
  };
  for (const [name, method] of Object.entries(component.methods)) app[name] = method.bind(app);
  Object.defineProperty(app, 'messages', { get: component.computed.messages.bind(app) });
  app.getConfig = id => loaded.push(id);
  return { app, requests, loaded, routes };
}

for (const system of [false, true]) {
  test(`pending ${system ? 'system' : 'profile'} saves allow one PUT across direct and shared entry points, then unlock`, async () => {
    const { app, requests } = setup(system);
    const first = app.updateConfig();
    const second = app.updateConfig();
    await flush();
    assert.equal(requests.length, 1);
    assert.equal(app.configSaving, true);
    assert.equal((await second).success, false);
    assert.equal((await app.saveAstrbotConfig({ conf_id: 'default', config: app.config_data })).success, false);
    requests[0].resolve(ok());
    assert.equal((await first).success, true);
    assert.equal(app.configSaving, false);
    const next = app.updateConfig();
    await flush();
    assert.equal(requests.length, 2);
    requests[1].resolve(ok());
    assert.equal((await next).success, true);
  });
}

test('disabling approval limits keeps the saved duration instead of a hidden draft', async () => {
  const { app, requests } = setup();
  app.originalConfigData.provider_settings = { approval_time_limited: true, approval_timeout_minutes: 45 };
  app.config_data.provider_settings = { approval_time_limited: false, approval_timeout_minutes: 1.5 };
  const saving = app.updateConfig();
  await flush();
  const settings = requests[0].args[1].provider_settings;
  assert.equal(settings.approval_time_limited, false);
  assert.equal(settings.approval_timeout_minutes, 45);
  requests[0].resolve(ok());
  assert.equal((await saving).success, true);
  assert.equal(app.config_data.provider_settings.approval_timeout_minutes, 45);
});

test('save button binds loading and disabled to the shared request state', () => {
  assert.match(descriptor.template.content, /<v-btn[^>]*:loading="configSaving"[^>]*:disabled="configSaving"[^>]*@click="updateConfig"/);
});

test('validation failure sends nothing and permits a later valid save', async () => {
  const { app, requests } = setup();
  app.$refs.configForm.validate = async () => ({ valid: false });
  assert.equal((await app.updateConfig()).success, false);
  assert.equal(requests.length, 0);
  assert.equal(app.configSaving, false);
  app.$refs.configForm.validate = async () => ({ valid: true });
  const pending = app.updateConfig();
  await flush();
  requests[0].resolve(ok());
  assert.equal((await pending).success, true);
});

for (const failure of ['http', 'business']) {
  test(`${failure} save failure keeps the draft and snapshot, unlocks and allows retry`, async () => {
    const { app, requests } = setup();
    const draft = app.config_data;
    const pending = app.updateConfig();
    await flush();
    if (failure === 'http') requests[0].reject(new Error('HTTP 500'));
    else requests[0].resolve({ status: 200, data: { status: 'error', message: 'Rejected' } });
    assert.equal((await pending).success, false);
    assert.equal(app.config_data, draft);
    assert.equal(app.lastSavedConfigSnapshot, '{"value":"saved"}');
    assert.equal(app.hasUnsavedChanges, true);
    assert.equal(app.save_message_success, 'error');
    assert.equal(app.configSaving, false);
    const retry = app.updateConfig();
    await flush();
    assert.equal(requests.length, 2);
    requests[1].resolve(ok());
    assert.equal((await retry).success, true);
  });
}

test('save and switch retains the original profile on failure and switches only after success', async () => {
  const { app, requests, loaded } = setup();
  const first = app.onConfigSelect('next-profile');
  await flush();
  assert.equal(requests[0].args[0], 'default');
  assert.equal(loaded.length, 0);
  assert.equal(app.selectedConfigID, 'default');
  requests[0].reject(new Error('HTTP 500'));
  await first;
  assert.equal(loaded.length, 0);
  assert.equal(app.selectedConfigID, 'default');
  assert.equal(app.config_data.value, 'draft');
  const retry = app.onConfigSelect('next-profile');
  await flush();
  assert.equal(loaded.length, 0);
  requests[1].resolve(ok());
  await retry;
  assert.deepEqual(loaded, ['next-profile']);
  assert.equal(app.selectedConfigID, 'next-profile');
});

test('a concurrent save-and-switch cannot bypass a pending save', async () => {
  const { app, requests, loaded } = setup();
  const saving = app.updateConfig();
  await flush();
  await app.onConfigSelect('next-profile');
  assert.equal(requests.length, 1);
  assert.equal(loaded.length, 0);
  assert.equal(app.selectedConfigID, 'default');
  requests[0].resolve(ok());
  await saving;
});

test('configuration type stays unchanged when saving fails', async () => {
  const { app, requests, loaded, routes } = setup();
  app.configType = 'system';
  const switching = app.onConfigTypeToggle();
  await flush();
  assert.equal(loaded.length, 0);
  requests[0].reject(new Error('HTTP 500'));
  await switching;
  assert.equal(app.isSystemConfig, false);
  assert.equal(app.configType, 'normal');
  assert.deepEqual(routes, ['/config#normal']);
  assert.equal(loaded.length, 0);
});

test('two-factor challenge releases the lock and confirmed saves share the same protection', async () => {
  const { app, requests } = setup(true);
  const initial = app.updateConfig();
  await flush();
  requests[0].resolve({ status: 401, data: { data: { totp_required: true } } });
  assert.equal((await initial).requires2fa, true);
  assert.equal(app.configSaving, false);
  assert.equal(app.configSave2faDialogVisible, true);
  const confirmed = app.handleConfigSave2faConfirm('123456');
  await app.handleConfigSave2faConfirm('123456');
  await app.updateConfig();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].args[1].headers['X-2FA-Code'], '123456');
  assert.equal(app.configSaving, true);
  requests[1].resolve(ok());
  await confirmed;
  assert.equal(app.configSave2faDialogVisible, false);
  assert.equal(app.configSave2faSaving, false);
  assert.equal(app.configSaving, false);
});
