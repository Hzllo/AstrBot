import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { task, status } from './fixtures/virtualPerson.mjs';
import * as state from './helpers/virtualPersonState.mjs';
import { renderUi, vueSetup } from './helpers/vueSetup.mjs';

async function card(t, data, locale = 'zh-CN', globals = {}) {
  const model = state.createVirtualPersonState({ status: async () => ({ data: { status: 'ok', data } }) });
  t.after(() => model.dispose());
  await model.load();
  return vueSetup('components/overview/VirtualPersonCard.vue', {
    ...state, createVirtualPersonState: () => model, virtualPersonApi: {},
    useTheme: () => ({ current: { value: { dark: false } } }),
    useToast: () => ({}),
    useConfirmDialog: () => ({}), askForConfirmationDialog: async () => false,
    ...globals,
  }, locale);
}

test('the Feishu page shows just one repair action, disabled while initialization runs', async t => {
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const component = await card(t, status(task({ status: 'partial', can_apply: false })), locale, {
      defineProps: () => ({ compact: true }),
    });
    const html = await renderUi(component);
    assert.equal((html.match(/<button/g) || []).length, 1);
    assert.ok(html.includes(component.messages.virtualPerson.startAgain));
    assert.doesNotMatch(html, /disabled|<select|<form/);
    component.binding.state.task.status = 'analyzing';
    component.binding.state.task.stage = 'analyzing';
    component.binding.state.task.progress.analysis = { completed: 3, failed: 0, total: 8 };
    const running = await renderUi(component);
    assert.match(running, /disabled/);
    assert.ok(running.includes(component.messages.virtualPerson.repair.running));
    assert.ok(running.includes(component.messages.virtualPerson.stages.analyzing));
    assert.match(running, /3\/8/);
    component.binding.state.error = 'load';
    assert.ok((await renderUi(component)).includes(component.messages.virtualPerson.errors.load));
  }
});

test('the repair result distinguishes restoring, rebinding and failed output or binding', async t => {
  const notifications = [];
  const component = await card(t, status(), 'zh-CN', {
    defineProps: () => ({ compact: true }),
    useToast: () => ({
      success: text => notifications.push(['success', text]),
      warning: text => notifications.push(['warning', text]),
      error: text => notifications.push(['error', text]),
    }),
  });
  const { binding } = component;
  const done = task({ status: 'completed', missing_outputs: ['persona'], employee_profiles: ['default'] });
  done.outputs.persona.status = done.outputs.knowledge_base.status = 'completed';
  binding.model.reinitialize = async () => { binding.state.task = done; return true; };
  await binding.reinitialize();
  assert.deepEqual(notifications.pop(), ['success', '已补建我的人格，已应用到默认助手。']);
  done.missing_outputs = [];
  await binding.reinitialize();
  assert.deepEqual(notifications.pop(), ['success', '人格和知识库已存在，已同步到默认助手。']);
  done.employee_profiles = [];
  await binding.reinitialize();
  assert.deepEqual(notifications.pop(), ['error', binding.issueText('EMPLOYEE_BINDING_FAILED')]);
  done.missing_outputs = ['knowledge_base'];
  done.outputs.knowledge_base.status = 'failed';
  done.status = 'partial';
  await binding.reinitialize();
  assert.deepEqual(notifications.pop(), ['error', '未能补建我的知识库。 未应用到默认助手。']);
  done.missing_outputs = ['persona', 'knowledge_base'];
  done.employee_profiles = ['default'];
  await binding.reinitialize();
  assert.deepEqual(notifications.pop(), ['error', '已补建我的人格，已应用到默认助手。 未能补建我的知识库。']);
  done.outputs.knowledge_base.status = 'completed';
  done.issues = [{ source: 'task', code: 'CATEGORIZATION_FAILED', count: 1 }];
  await binding.reinitialize();
  assert.deepEqual(notifications.pop(), ['warning', '已补建我的人格和我的知识库，已应用到默认助手。 部分资料未能处理。']);
  done.employee_profiles = [];
  await binding.reinitialize();
  assert.deepEqual(notifications.pop(), ['error', '已补建我的人格和我的知识库。 未应用到默认助手。']);
  binding.model.reinitialize = async () => undefined;
  await binding.reinitialize();
  assert.equal(notifications.length, 0);
});

test('a single model has no dropdown, and every memory readiness state still allows starting', async t => {
  for (const memoryState of ['ready', 'no_identity', 'unreachable']) {
    const data = status(null);
    data.providers = [{ id: 'internal/model', name: 'gpt-6.1-sol', model: 'gpt-6.1-sol' }];
    data.memory.state = memoryState;
    const component = await card(t, data);
    const html = await renderUi(component);
    assert.match(html, /gpt-6.1-sol（已自动选择）|gpt-6.1-sol （已自动选择）/);
    assert.doesNotMatch(html, /name="provider_id"|internal\/model/);
    assert.match(html, /<select aria-label="时间范围" name="collection_range"[^>]*><option value="1m">1 个月<\/option><option value="3m" selected>3 个月<\/option><option value="6m">半年<\/option><option value="1y">1 年<\/option>/);
    // The range select shares the model row, so a single model uses the same row layout.
    assert.match(html, /<li class="virtual-person-model-check">/);
    assert.equal(Boolean(component.binding.canStart.value), true);
    assert.ok(html.includes(component.messages.virtualPerson.memoryStates[memoryState]));
    if (memoryState !== 'ready') assert.match(html, /不影响开始初始化/);
  }
});

test('multiple providers show deduplicated display labels, while zero models explains the next step', async t => {
  const data = status(null);
  data.providers = [
    { id: 'one', name: 'gpt-6.1-sol', model: 'gpt-6.1-sol' },
    { id: 'two', name: 'Work', model: 'other-model' },
  ];
  let component = await card(t, data);
  let html = await renderUi(component);
  assert.match(html, /<select/);
  assert.equal((html.match(/<li class="virtual-person-model-check">/g) || []).length, 1);
  assert.match(html, />gpt-6.1-sol<\/option>/);
  assert.match(html, />Work · other-model<\/option>/);
  data.providers = [];
  component = await card(t, data);
  html = await renderUi(component);
  assert.match(html, /当前没有可用的对话模型/);
  assert.equal(Boolean(component.binding.canStart.value), false);
});

test('the persisted task name and offline flag override a stale provider cache for retry', async t => {
  const current = task({ status: 'partial', can_apply: false, can_retry: true, provider_name: 'Original display name', provider_available: false });
  const component = await card(t, status(current));
  const html = await renderUi(component);
  assert.match(html, /本轮模型：Original display name/);
  assert.match(html, /已下线/);
  assert.match(html, /本轮模型已不可用，请重新初始化/);
  assert.equal(component.binding.canRetry.value, false);
  assert.doesNotMatch(html, /本轮模型：model-1|>补齐未完成部分<\/button>/);
});

test('running actions contain only stop, using the existing collected-data operation', async t => {
  for (const current of [
    task({ status: 'collecting', stage: 'messages', draft: null, can_apply: false }),
    task({ status: 'analyzing', stage: 'analyzing', draft: null, can_apply: false, can_use_collected: true }),
    task({ status: 'applying', stage: 'memory', draft: null, can_apply: false }),
    task({ status: 'paused', stage: 'waiting_employee', draft: null, can_apply: false }),
    task({ use_collected: true, draft: null, can_apply: false }),
  ]) {
    const component = await card(t, status(current));
    const html = await renderUi(component);
    assert.match(html, />停止<\/button>/);
    const buttons = Array.from(html.matchAll(/<button\b[^>]*>([\s\S]*?)<\/button>/g), match => match[1]);
    assert.deepEqual(buttons, ['刷新', '停止']);
    assert.equal(component.binding.cardStatus.value, 'running');
    assert.match(html, /aria-describedby="virtual-person-stop-hint"/);
    assert.match(html, /id="virtual-person-stop-hint"/);
    assert.ok(html.includes(component.messages.virtualPerson[current.can_use_collected ? 'stopGenerateHint' : 'cancelHint']));
    assert.doesNotMatch(html, /virtual-person-retry-hint/);
  }
});

test('nonrunning tasks never expose stop or a dangling action hint, even with collected materials', async t => {
  const offline = status(task({ provider_available: false, can_use_collected: true }));
  offline.providers = [offline.providers[1], { id: 'model-3', name: 'Third provider', model: 'Third model' }];
  const single = { ...offline, providers: [offline.providers[0]] };
  const cases = [
    [single, 'model-2'], [offline, 'model-3'],
    [status(task({ can_use_collected: true })), 'model-1'],
    [status(task({ can_use_collected: true })), 'model-2'],
    ...['cancelled', 'failed', 'paused', 'partial', 'completed'].map(taskStatus => [
      status(task({ status: taskStatus, stage: taskStatus, can_apply: false, can_retry: true, can_use_collected: true })), 'model-1',
    ]),
  ];
  for (const [data, providerId] of cases) {
    const component = await card(t, data);
    if (data.providers.length === 1) assert.equal(component.binding.state.selectedProviderId, providerId);
    else component.binding.state.selectedProviderId = providerId;
    const html = await renderUi(component);
    assert.equal(component.binding.running.value, false);
    assert.doesNotMatch(html, />停止<\/button>|virtual-person-stop-hint/);
    assert.ok(!html.includes(component.messages.virtualPerson.stopGenerateHint));
    assert.equal(html.includes('aria-describedby="virtual-person-retry-hint"'), component.binding.canRetry.value);
    assert.equal(html.includes('id="virtual-person-retry-hint"'), component.binding.canRetry.value);
  }
});

test('empty memory counts only uncertain facts, preserves three result cards, and keeps coverage folded', async t => {
  const current = task({ status: 'partial', can_apply: false, can_retry: false, employee_profiles: ['Employee profile'] });
  current.draft.facts = [
    { ...current.draft.facts[0], id: 'uncertain-1', status: 'uncertain' },
    { ...current.draft.facts[1], id: 'uncertain-2', status: 'uncertain' },
    { ...current.draft.facts[1], id: 'current', status: 'current' },
    { ...current.draft.facts[1], id: 'historical', status: 'historical' },
  ];
  current.outputs.memory = { status: 'empty', completed: 0, failed: 0, id: null, error: 'MEMORY_ONLY_UNCERTAIN' };
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const component = await card(t, status(current), locale);
    const html = await renderUi(component);
    assert.equal((html.match(/<article /g) || []).length, 3);
    assert.match(html, /<details class="virtual-person-details mt-5"><summary>/);
    assert.ok(html.indexOf('<table ') > html.indexOf('<details '));
    assert.ok(component.binding.issueText('MEMORY_ONLY_UNCERTAIN').includes('2'));
    assert.equal(component.binding.canRetry.value, false);
    assert.doesNotMatch(html, /0 \/ 0|undefined|\{\w+\}/);
    assert.equal(component.messages.virtualPerson.issues.MEMORY_UNAVAILABLE, undefined);
    assert.equal(component.messages.virtualPerson.issues.MEMORY_DISABLED, undefined);
  }
});

test('all empty reasons are displayed and completion uses written memory receipts', async t => {
  for (const reason of ['MEMORY_NO_FACTS', 'MEMORY_ONLY_UNCERTAIN', 'MEMORY_NONE_SELECTED']) {
    const current = task({ status: 'completed', can_apply: false });
    current.outputs.memory = { status: 'empty', completed: 0, failed: 0, id: null, error: reason };
    const component = await card(t, status(current));
    const html = await renderUi(component);
    assert.match(html, reason === 'MEMORY_ONLY_UNCERTAIN' ? /没有写入记忆大脑/ : /没有可写入的记忆/);
    assert.ok(html.includes(component.binding.issueText(reason)));
    assert.doesNotMatch(html, /已完成 0|0 \/ 0/);
  }
  const current = task({ status: 'completed', can_apply: false });
  current.outputs.memory = { status: 'completed', completed: 7, failed: 0, id: null, error: null };
  current.progress.memory.completed = 1;
  const component = await card(t, status(current));
  assert.equal(component.binding.cardStatus.value, 'completed');
  assert.match(await renderUi(component), /已写入 7 条记忆/);
});

test('offline ready drafts expose restart and use the existing localized confirmation before discarding', async t => {
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const data = status(task({ provider_available: false, can_use_collected: true }));
    data.providers = [data.providers[1]];
    const messages = [];
    const component = await card(t, data, locale, {
      askForConfirmationDialog: async message => { messages.push(message); return false; },
    });
    const original = component.binding.state.task.id;
    assert.equal(component.binding.locked.value, false);
    assert.equal(Boolean(component.binding.canStart.value), true);
    await component.binding.startReviewed();
    assert.deepEqual(messages, [component.messages.virtualPerson.restartOfflineDraftConfirm]);
    assert.ok(messages[0].includes({ 'zh-CN': '建议先保存', 'en-US': 'We recommend saving them first', 'ja-JP': '先に保存', 'ru-RU': 'сначала сохранить' }[locale]));
    assert.ok(messages[0].endsWith({
      'zh-CN': '仍要重新初始化吗？', 'en-US': 'Initialize again anyway?',
      'ja-JP': 'それでも再初期化しますか？', 'ru-RU': 'Всё равно выполнить повторную инициализацию?',
    }[locale]));
    assert.equal(component.binding.state.task.id, original);
    assert.equal(component.binding.state.error, '');
    const html = await renderUi(component);
    assert.ok(html.includes(component.messages.virtualPerson.startAgain));
  }
});

test('uncertain memories show selection guidance only before saving, and frozen results explain what was not written', async t => {
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const current = task();
    current.draft.facts.push(
      { ...current.draft.facts[0], id: 'uncertain-supported', status: 'uncertain' },
      { ...current.draft.facts[1], id: 'historical-unselected', status: 'historical' },
    );
    const component = await card(t, status(current), locale);
    const { binding } = component;
    binding.state.reviewOpen = true;
    const selectionHint = binding.t('uncertainMemoryHint', { n: (2).toLocaleString(locale) });
    assert.equal(binding.uncertainMemoryCount.value, 2);
    assert.ok((await renderUi(component)).includes(selectionHint));

    binding.state.busy = 'apply';
    assert.ok(!(await renderUi(component)).includes(selectionHint));
    binding.state.busy = '';
    binding.state.task.review = { persona_prompt: current.draft.persona_prompt, memory_fact_ids: [], apply_to_employee: true };
    binding.state.task.outputs.memory = { status: 'empty', completed: 0, failed: 0, id: null, error: 'MEMORY_ONLY_UNCERTAIN' };
    for (const taskStatus of ['ready', 'applying', 'completed']) {
      binding.state.task.status = taskStatus;
      const html = await renderUi(component);
      assert.equal(binding.canReviewMemory.value, false);
      assert.ok(!html.includes(selectionHint));
      assert.ok(!html.includes(component.messages.virtualPerson.factsHint));
      assert.ok(html.includes(component.messages.virtualPerson.factsReadOnlyHint));
      assert.ok(html.includes(binding.issueText('MEMORY_ONLY_UNCERTAIN')));
      assert.equal(binding.outputSummary('memory'), component.messages.virtualPerson.memoryNotWritten);
    }
    if (locale === 'zh-CN') assert.equal(binding.issueText('MEMORY_ONLY_UNCERTAIN'), '只提炼出 2 条待确认的记忆，保存时没有勾选');
  }
});

test('review guidance is absent with no uncertain memories or when the selected model cannot save the draft', async t => {
  const component = await card(t, status(task()));
  const { binding } = component;
  binding.state.reviewOpen = true;
  binding.state.selectedProviderId = 'model-2';
  assert.equal(binding.canReviewMemory.value, false);
  assert.doesNotMatch(await renderUi(component), /有 1 条待确认的记忆默认不勾选/);
  binding.state.selectedProviderId = 'model-1';
  binding.state.task.draft.facts = binding.state.task.draft.facts.filter(fact => fact.status !== 'uncertain');
  assert.equal(binding.uncertainMemoryCount.value, 0);
  assert.equal(binding.canReviewMemory.value, true);
  assert.doesNotMatch(await renderUi(component), /有 0 条待确认的记忆默认不勾选/);
});

test('offline ready drafts expose both review-save and restart without asking for the removed model', async t => {
  for (const hasReplacement of [false, true]) {
    const data = status(task({ provider_available: false, can_use_collected: true }));
    data.providers = hasReplacement ? [data.providers[1]] : [];
    const component = await card(t, data);
    const { binding, messages } = component;
    let html = await renderUi(component);
    assert.equal(binding.canApply.value, true);
    assert.equal(binding.locked.value, false);
    assert.ok(html.includes(messages.virtualPerson.reviewApply));
    assert.ok(html.includes(messages.virtualPerson.startAgain));
    assert.ok(html.includes(messages.virtualPerson.providerOfflineDraftHint));
    assert.ok(!html.includes(messages.virtualPerson.providerOfflineHint));
    assert.ok(!html.includes(messages.virtualPerson.draftModelHint));
    binding.state.reviewOpen = true;
    html = await renderUi(component);
    const submit = html.match(/<button\b[^>]*form="virtual-person-review-form"[^>]*>[\s\S]*?<\/button>/)?.[0];
    assert.ok(submit?.includes(messages.virtualPerson.apply));
    assert.doesNotMatch(submit, /\bdisabled\b/);
    assert.equal(binding.state.task.provider_id, 'model-1');
  }
});

test('an online draft with a different selected model still requires its original model', async t => {
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const component = await card(t, status(task({ can_use_collected: true })), locale);
    const { binding, messages } = component;
    binding.state.selectedProviderId = 'model-2';
    binding.state.reviewOpen = true;
    const html = await renderUi(component);
    assert.equal(binding.canApply.value, false);
    assert.ok(html.includes(messages.virtualPerson.draftModelHint));
    assert.ok(messages.virtualPerson.draftModelHint.includes(messages.virtualPerson.startAgain));
    assert.ok(!messages.virtualPerson.draftModelHint.includes(messages.virtualPerson.stop));
    assert.doesNotMatch(html, /<button\b[^>]*form="virtual-person-review-form"/);
  }
});

test('empty-memory reasons omit repeated status prefixes and punctuation, and action references match the current labels', async t => {
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const current = task({ status: 'completed', can_apply: false });
    current.outputs.memory = { status: 'empty', completed: 0, failed: 0, id: null, error: 'MEMORY_ONLY_UNCERTAIN' };
    const component = await card(t, status(current), locale);
    const messages = component.messages.virtualPerson;
    const reason = component.binding.issueText('MEMORY_ONLY_UNCERTAIN');
    assert.ok(!reason.includes(messages.memoryNotWritten));
    assert.doesNotMatch(reason, /[.!?。？！]$/);
    const html = await renderUi(component);
    assert.equal(html.split(messages.memoryNotWritten).length - 1, 1);
    for (const code of ['ANALYSIS_STOPPED', 'CATEGORIZATION_FAILED']) assert.ok(messages.issues[code].includes(messages.retry));
    if (locale === 'en-US') assert.doesNotMatch(reason, /\b1 memories\b/);
    if (locale === 'ru-RU') for (const group of ['stages', 'issues']) assert.ok(messages[group].TASK_SUPERSEDED.includes(messages.startAgain));
  }
});

test('model hints retain the same grid and readable content when the selection is cleared', async t => {
  const source = readFileSync(new URL('../src/components/overview/VirtualPersonCard.vue', import.meta.url), 'utf8');
  const hintStyle = source.match(/\.virtual-person-model-check p\s*\{([^}]*)\}/)?.[1];
  assert.ok(hintStyle);
  assert.match(hintStyle, /contain:\s*inline-size\s*;/);
  assert.match(hintStyle, /grid-column:\s*2\s*\/\s*-1\s*;/);
  assert.doesNotMatch(hintStyle, /overflow:\s*(hidden|clip)|text-overflow/);
  const component = await card(t, status(null));
  for (const selected of ['model-1', '', 'model-2']) {
    component.binding.state.selectedProviderId = selected;
    const html = await renderUi(component);
    const row = html.match(/<li class="virtual-person-model-check">([\s\S]*?)<\/li>/)?.[1];
    assert.ok(row);
    assert.match(row, /<select/);
    assert.equal(row.includes(component.messages.virtualPerson.modelHint), !selected);
    if (!selected) assert.ok(row.includes(component.messages.virtualPerson.manageModels));
  }
});

test('dual-exit copy is restricted to an offline ready draft and other offline cases keep their original hint', async t => {
  const cases = [
    [task({ provider_available: false }), 'providerOfflineDraftHint'],
    [task({ status: 'partial', can_apply: false, provider_available: false }), 'providerOfflineHint'],
    [task({ status: 'paused', can_apply: false, provider_available: false }), 'providerOfflineHint'],
    [task({ draft: null, can_apply: false, provider_available: false }), 'providerOfflineHint'],
    [task({ provider_available: false, can_apply: false, review: { persona_prompt: 'Frozen', memory_fact_ids: [], apply_to_employee: true } }), 'providerOfflineHint'],
    [task(), null],
  ];
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) for (const [current, expected] of cases) {
    const component = await card(t, status(current), locale);
    const messages = component.messages.virtualPerson;
    const html = await renderUi(component);
    for (const key of ['providerOfflineDraftHint', 'providerOfflineHint']) assert.equal(html.includes(messages[key]), expected === key);
  }
});
