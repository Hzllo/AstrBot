import assert from 'node:assert/strict';
import test from 'node:test';
import { renderUi, vueSetup } from './helpers/vueSetup.mjs';

const ok = data => ({ data: { status: 'ok', data } });
function welcome({ platforms = [], runtime, platformResponse, configResponse } = {}) {
  const calls = [];
  const errors = [];
  const component = vueSetup('views/WelcomePage.vue', {
    useToast: () => ({ success() {}, error: message => errors.push(message) }),
    console: { error: error => errors.push(error) },
    document: { hidden: false }, setInterval: () => 1, clearInterval() {},
    systemConfigApi: { runtime: async () => {
      calls.push('platforms');
      return platformResponse ? await platformResponse : ok({ metadata: {}, config: { platform: platforms } });
    } },
    configProfileApi: { get: async id => {
      calls.push(['config', id]);
      return configResponse || ok({ config: { provider_settings: { computer_use_runtime: runtime } } });
    } },
    statsApi: { get: async () => { calls.push('stats'); return ok({ daily_usage: { today: {}, yesterday: {} }, system: {} }); } },
  });
  return { ...component, calls, errors };
}

test('overview keeps bot health and three daily metrics without the system resource row', async () => {
  const component = welcome({ platforms: [{}], runtime: 'local' });
  await component.mounted[0]();
  assert.match(component.template, /<OverviewStatus\s*\/>/);
  const html = await renderUi(component);
  assert.equal((html.match(/class="metric-label"/g) || []).length, 3);
  assert.doesNotMatch(html, /system-status-bar|系统状态/);
});

test('quick onboarding stays hidden until both existing checks settle, then shows only platform and computer steps', async () => {
  let resolve;
  const platformResponse = new Promise(done => { resolve = done; });
  const component = welcome({ platformResponse });
  const loading = component.mounted[0]();
  assert.equal(component.binding.onboardingLoaded.value, false);
  assert.doesNotMatch(await renderUi(component), /快速引导/);
  resolve(ok({ metadata: {}, config: { platform: [] } }));
  await loading;
  const html = await renderUi(component);
  assert.match(html, /快速引导/);
  assert.match(html, /配置平台机器人/);
  assert.match(html, /允许 Agent 使用电脑/);
  assert.doesNotMatch(html, /配置 AI 模型/);
  assert.deepEqual(Array.from(component.binding.onboardingSteps.value, step => step.key), ['step2', 'step3']);
  assert.deepEqual(component.calls, ['stats', 'platforms', ['config', 'default']]);
});

test('completed steps hide automatically, including an explicitly denied computer permission', async () => {
  for (const runtime of ['local', 'none', 'sandbox']) {
    const component = welcome({ platforms: [{}], runtime });
    await component.mounted[0]();
    assert.equal(component.binding.onboardingLoaded.value, true);
    assert.doesNotMatch(await renderUi(component), /快速引导/);
  }
  const component = welcome();
  await component.mounted[0]();
  assert.match(await renderUi(component), /快速引导/);
  component.binding.platformStepState.value = 'completed';
  component.binding.computerAccessStepState.value = 'completed';
  assert.doesNotMatch(await renderUi(component), /快速引导/);
});

test('failed loading keeps the error and unfinished steps instead of treating them as completed', async () => {
  for (const failed of ['platform', 'computer']) {
    const response = { data: { status: 'error', message: 'Fixture load failure', data: {} } };
    const component = welcome({ platforms: [{}], runtime: 'local',
      ...(failed === 'platform' ? { platformResponse: response } : { configResponse: response }),
    });
    await component.mounted[0]();
    assert.equal(component.errors.length, 1);
    assert.equal(component.errors[0].message, 'Fixture load failure');
    assert.ok(component.binding.onboardingSteps.value.some(step => !step.completed));
    assert.match(await renderUi(component), /快速引导/);
  }
});

test('the removed AI step has no labels in any locale', () => {
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const component = vueSetup('views/WelcomePage.vue', { useToast: () => ({}) }, locale);
    assert.deepEqual(Object.keys(component.messages.onboard).filter(key => key.startsWith('step1')), []);
  }
});

test('welcome hero keeps the HaulGo brand and HaulBot product name', async () => {
  const component = vueSetup('views/WelcomePage.vue', { useToast: () => ({}) }, 'zh-CN');
  const html = await renderUi(component);
  assert.match(html, /HaulGo/);
  assert.match(html, /HaulBot/);
  assert.doesNotMatch(html, /Hugo/);
});
