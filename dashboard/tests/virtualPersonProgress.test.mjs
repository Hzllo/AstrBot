import assert from 'node:assert/strict';
import test from 'node:test';
import { task } from './fixtures/virtualPerson.mjs';
import { renderUi, vueSetup } from './helpers/vueSetup.mjs';

import { virtualPersonRunning } from './helpers/virtualPersonState.mjs';

function progress(currentTask, memoryReason = '', locale = 'zh-CN', collectionRange = '3m') {
  return vueSetup('components/overview/VirtualPersonProgress.vue', {
    defineProps: () => ({ task: currentTask, memoryReason, collectionRange }),
    virtualPersonRunning,
  }, locale);
}

test('an idle card shows four waiting steps and no invented percentage', async () => {
  const component = progress(null);
  assert.deepEqual(Array.from(component.binding.steps.value, step => step.status), ['pending', 'pending', 'pending', 'pending']);
  const html = await renderUi(component);
  assert.equal((html.match(/<li /g) || []).length, 4);
  assert.doesNotMatch(html, /<progress|0 \/ 0|NaN|Infinity/);
});

test('the idle collection step names the selected time range', async () => {
  assert.match(await renderUi(progress(null)), /读取近三个月的飞书消息/);
  assert.match(await renderUi(progress(null, '', 'zh-CN', '3m')), /读取近三个月的飞书消息/);
  assert.match(await renderUi(progress(null, '', 'en-US', '6m')), /from the past 6 months/);
});

test('analysis shows a labelled percentage while collection shows source counts', async () => {
  const current = task({ status: 'analyzing', stage: 'analyzing', draft: null, can_apply: false });
  current.progress.analysis = { completed: 45, failed: 1, total: 100 };
  const component = progress(current);
  const html = await renderUi(component);
  assert.match(html, /消息 2 · 文档 2 · 会议纪要 2/);
  assert.match(html, /已完成 45%/);
  assert.match(html, /<progress[^>]*aria-label="理解整理"[^>]*aria-valuetext="已完成 45%"[^>]*value="45"[^>]*max="100"/);
  assert.doesNotMatch(html, /批|45 \/ 100/);
  assert.equal(component.binding.steps.value[1].status, 'processing');
});

test('unknown and zero analysis totals never invent a percentage or an invalid progress bar', async () => {
  for (const total of [null, 0]) {
    const current = task({ status: 'analyzing', stage: 'analyzing', draft: null, can_apply: false });
    current.progress.analysis = { completed: 0, failed: 0, total };
    const html = await renderUi(progress(current));
    assert.match(html, /正在计算进度/);
    assert.doesNotMatch(html, /<progress|NaN|Infinity|%|批/);
  }
});

test('failed analysis stays partial after saved outputs and does not become 100 percent', async () => {
  const current = task({ status: 'partial', stage: 'finished', can_apply: false });
  current.progress.analysis = { completed: 54, failed: 46, total: 100 };
  current.outputs.persona.status = 'completed';
  current.outputs.knowledge_base.status = 'completed';
  current.outputs.memory = { status: 'empty', id: null, completed: 0, failed: 0, error: 'MEMORY_ONLY_UNCERTAIN' };
  const component = progress(current, '只提炼出 1 条待确认的记忆，保存时没有勾选');
  const html = await renderUi(component);
  assert.match(html, /已完成 54%/);
  assert.match(html, /没有写入记忆大脑/);
  assert.match(html, /只提炼出 1 条待确认的记忆，保存时没有勾选/);
  assert.equal(html.split('没有写入记忆大脑').length - 1, 1);
  assert.deepEqual(Array.from(component.binding.steps.value, step => step.status), ['completed', 'partial', 'completed', 'empty']);
  assert.doesNotMatch(html, /<progress|0 \/ 0|100%|批/);
});

test('independent persona and knowledge failures are kept in the generation step', () => {
  const current = task({ status: 'partial', can_apply: false });
  current.outputs.persona.status = 'completed';
  current.outputs.knowledge_base.status = 'conflict';
  assert.equal(progress(current).binding.steps.value[2].status, 'partial');
});

test('memory completion uses output receipts and localized memories in all four languages', async () => {
  const current = task({ status: 'completed', can_apply: false });
  current.outputs.memory = { status: 'completed', completed: 1234, failed: 0, error: null, id: null };
  current.progress.memory = { completed: 2, failed: 0, total: 2 };
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const component = progress(current, '', locale);
    const html = await renderUi(component);
    assert.ok(html.includes((1234).toLocaleString(locale)));
    assert.doesNotMatch(html, /virtualPerson\.|undefined|\{\w+\}/);
  }
  assert.match(await renderUi(progress(current)), /已写入 1,234 条记忆/);
});
