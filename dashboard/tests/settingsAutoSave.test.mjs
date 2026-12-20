import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, effectScope, nextTick, ref, watch } from 'vue';
import { parse } from 'vue/compiler-sfc';

const { descriptor } = parse(readFileSync(new URL('../src/views/Settings.vue', import.meta.url), 'utf8'));
const program = ts.createSourceFile('Settings.js', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const names = ['systemConfigData', 'systemConfigForm', 'systemConfigLoading', 'systemConfigSaving',
  'systemConfigSavingSnapshot', 'systemConfigLastSavedSnapshot', 'systemConfigRestartRequired',
  'configSave2faDialogVisible', 'configSave2faError', 'configSave2faRotationHint', 'configSavePendingData',
  'systemConfigAutoSaveTimer', 'serverUtcEpochMs', 'serverUtcOffsetMinutes', 'serverClockAnchorMs', 'serverClockTickMs',
  'systemConfigHasChanges', 'saveSystemConfig', 'scheduleSystemConfigAutoSave', 'getConfigSaveRotationHint'];
const declarations = program.statements.filter(node => ts.isVariableStatement(node) &&
  node.declarationList.declarations.some(declaration => names.includes(declaration.name.getText(program))));
assert.equal(declarations.length, names.length);
const watchers = program.statements.filter(node => ts.isExpressionStatement(node) && ts.isCallExpression(node.expression) &&
  node.expression.expression.getText(program) === 'watch' && node.expression.arguments[0].getText(program) === 'systemConfigData');
assert.equal(watchers.length, 1);
const source = [...declarations, ...watchers].map(node => node.getText(program)).join('\n');
const flush = async () => { await nextTick(); for (let i = 0; i < 6; i++) await Promise.resolve(); };
const ok = { status: 200, data: { status: 'ok' } };

async function setup(t) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const requests = [], notices = [];
  const context = vm.createContext({
    ref, computed, watch, setTimeout, clearTimeout, performance: { now: () => 0 },
    tm: key => key, tmMeta: key => key,
    showToast: (message, color) => notices.push({ message, color }),
    systemConfigApi: {
      update: payload => new Promise((resolve, reject) => requests.push({ payload, resolve, reject })),
      get: async () => ({ data: { status: 'ok', data: {} } }),
    },
  });
  const scope = effectScope();
  scope.run(() => vm.runInContext(`${source}\nglobalThis.state = { ${names.join(', ')} };`, context));
  t.after(() => scope.stop());
  const state = context.state;
  state.systemConfigData.value = { value: 0 };
  state.systemConfigLastSavedSnapshot.value = '{"value":0}';
  state.systemConfigForm.value = { validate: async () => ({ valid: true }) };
  await flush();
  const tick = async ms => { t.mock.timers.tick(ms); await flush(); };
  const edit = async value => { state.systemConfigData.value.value = value; await flush(); };
  const start = async () => {
    await edit(1);
    state.scheduleSystemConfigAutoSave(0);
    await tick(0);
    assert.equal(requests.length, 1);
    assert.equal(state.systemConfigSaving.value, true);
  };
  return { state, requests, notices, tick, edit, start };
}

for (const failure of ['http', 'business']) {
  test(`unchanged focusout during an 1800ms PUT does not retry after ${failure} failure; explicit retry still works`, async t => {
    const { state, requests, notices, tick, start } = await setup(t);
    await start();
    state.scheduleSystemConfigAutoSave(0);
    await tick(900);
    state.scheduleSystemConfigAutoSave(0);
    await tick(900);
    assert.equal(requests.length, 1);
    if (failure === 'http') requests[0].reject(new Error('HTTP 500'));
    else requests[0].resolve({ status: 200, data: { status: 'error' } });
    await flush();
    await tick(5000);
    assert.equal(requests.length, 1);
    assert.equal(state.systemConfigData.value.value, 1);
    assert.equal(state.systemConfigHasChanges.value, true);
    assert.equal(state.systemConfigSaving.value, false);
    assert.equal(notices.length, 1);
    state.scheduleSystemConfigAutoSave(0);
    await tick(0);
    assert.equal(requests.length, 2);
    assert.equal(requests[1].payload.value, 1);
    requests[1].resolve(ok);
    await flush();
    assert.equal(state.systemConfigHasChanges.value, false);
    await tick(5000);
    assert.equal(requests.length, 2);
  });
}

for (const succeeds of [false, true]) {
  test(`genuine new edits are retained and queued when the pending save ${succeeds ? 'succeeds' : 'fails'}`, async t => {
    const { state, requests, tick, edit, start } = await setup(t);
    await start();
    await edit(2);
    await tick(700);
    assert.equal(requests.length, 1);
    if (succeeds) requests[0].resolve(ok);
    else requests[0].reject(new Error('HTTP 500'));
    await flush();
    assert.equal(state.systemConfigData.value.value, 2);
    await tick(250);
    assert.equal(requests.length, 2);
    assert.equal(requests[1].payload.value, 2);
    requests[1].reject(new Error('HTTP 500'));
    await flush();
    await tick(5000);
    assert.equal(requests.length, 2, 'the queued edit must not turn into a retry loop after its own failure');
    assert.equal(state.systemConfigData.value.value, 2);
    assert.equal(state.systemConfigHasChanges.value, true);
  });
}

for (const succeeds of [false, true]) {
  test(`reverting to the old saved value during a PUT is preserved when that PUT ${succeeds ? 'succeeds' : 'fails'}`, async t => {
    const { state, requests, tick, edit, start } = await setup(t);
    await start();
    await edit(0);
    await tick(700);
    if (succeeds) requests[0].resolve(ok);
    else requests[0].reject(new Error('HTTP 500'));
    await flush();
    assert.equal(state.systemConfigData.value.value, 0);
    await tick(250);
    assert.equal(requests.length, succeeds ? 2 : 1);
    if (succeeds) {
      assert.equal(requests[1].payload.value, 0);
      requests[1].resolve(ok);
      await flush();
    }
    assert.equal(state.systemConfigHasChanges.value, false);
  });
}

test('editing and then reverting to the in-flight value clears the queued different draft', async t => {
  const { state, requests, tick, edit, start } = await setup(t);
  await start();
  await edit(2);
  await edit(1);
  requests[0].reject(new Error('HTTP 500'));
  await flush();
  await tick(5000);
  assert.equal(requests.length, 1);
  assert.equal(state.systemConfigHasChanges.value, true);
});

test('an unchanged focusout cannot repeat a two-factor challenge automatically', async t => {
  const { state, requests, tick, start } = await setup(t);
  await start();
  state.scheduleSystemConfigAutoSave(0);
  await tick(1800);
  requests[0].resolve({ status: 401, data: { data: { totp_required: true } } });
  await flush();
  await tick(5000);
  assert.equal(requests.length, 1);
  assert.equal(state.configSave2faDialogVisible.value, true);
  assert.equal(state.configSavePendingData.value.value, 1);
  assert.equal(state.systemConfigData.value.value, 1);
});
