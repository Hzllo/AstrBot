import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { effectScope, nextTick, reactive, ref, watch } from 'vue';

const source = readFileSync(new URL('../src/components/chat/ThreadPanel.vue', import.meta.url), 'utf8')
  .split('<script setup lang="ts">')[1].split('</script>')[0];
const ast = ts.createSourceFile('thread.ts', source, ts.ScriptTarget.Latest, true);
const registration = ast.statements.find(node => ts.isExpressionStatement(node) && ts.isCallExpression(node.expression) &&
  node.expression.expression.getText(ast) === 'provide' && node.expression.arguments[0].getText(ast) === 'viewActionKey');

function setup(t, busy = true) {
  const scope = effectScope();
  t.after(() => scope.stop());
  const calls = [];
  const props = reactive({ thread: { thread_id: 'original-thread' } });
  const messages = ref([{ content: { type: 'bot', message: [{ type: 'view', id: 'draft', revision: 3 }] } }]);
  const sending = ref(busy), activeBotRecord = ref(null);
  let action, payload, end;
  const context = vm.createContext({ props, messages, sending, activeBotRecord, ref, watch,
    viewActionKey: Symbol(), provide: (_key, handler) => { action = handler; },
    processPayload() {}, scrollToBottom() {},
    streamViewAction(id, input, onPayload, onEnd) {
      calls.push({ id, input }); payload = onPayload; end = onEnd;
      return Promise.resolve({ snapshot: { revision: 4, data: { count: 1 } } });
    },
  });
  scope.run(() => vm.runInContext(ts.transpile(registration.getText(ast), { target: ts.ScriptTarget.ES2022 }), context));
  const input = { action_id: 'other-plugin-action', interaction_id: 'once', expected_revision: 3, data: { amount: 1 } };
  return { props, messages, sending, calls, context, input,
    action: (...args) => scope.run(() => action(...args)), payload: (...args) => payload(...args), end: () => end() };
}

test('busy thread actions share the original rejection without a deferred queue or action exceptions', async t => {
  const unit = setup(t);
  for (const actionId of ['page_trial', 'sync', 'simulate', 'save', 'other-plugin-action']) {
    await assert.rejects(unit.action('draft', { ...unit.input, action_id: actionId }), {
      message: 'Wait for the current reply to finish.',
    });
  }
  unit.sending.value = false;
  await nextTick();
  assert.equal(unit.calls.length, 0);
});

test('idle thread actions use the shared stream once without workbench-specific handling', async t => {
  const unit = setup(t, false);
  for (const actionId of ['page_trial', 'sync', 'simulate', 'save', 'other-plugin-action']) {
    const input = { ...unit.input, action_id: actionId };
    assert.equal((await unit.action('draft', input)).snapshot.data.count, 1);
    assert.equal(unit.calls.at(-1).input, input);
    assert.equal(unit.sending.value, true);
    unit.end();
    assert.equal(unit.sending.value, false);
  }
  assert.equal(unit.calls.length, 5);
});

test('a dispatched unknown outcome is propagated once, and late payloads cannot move to another thread', async t => {
  const unit = setup(t, false);
  const failure = Object.assign(new Error('Lost receipt'), { code: 'ACTION_OUTCOME_UNKNOWN' });
  const stream = unit.context.streamViewAction;
  unit.context.streamViewAction = (...args) => { stream(...args); return Promise.reject(failure); };
  await assert.rejects(unit.action('draft', unit.input), error => error === failure);
  unit.props.thread = { thread_id: 'other-thread' };
  unit.props.thread = { thread_id: 'original-thread' };
  unit.payload({ type: 'plain', data: 'Old thread output' });
  unit.end();
  await nextTick();
  assert.equal(unit.messages.value.length, 1);
  assert.equal(unit.calls.length, 1);
});
