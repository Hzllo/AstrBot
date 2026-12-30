import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import { setImmediate as settle } from 'node:timers/promises';

const root = new URL('../astrbot/builtin_stars/haulbot_browser/', import.meta.url);
const file = path => readFile(new URL(path, root), 'utf8');
const ready = { available: true, installed: true, installing: false, manual: false,
  url: 'https://orders.example/', title: 'Orders', error: '' };

async function open(context, initial = ready) {
  const html = await file('views/browser/index.html');
  const elements = Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(([, id]) =>
    [id, { value: '', style: {}, focus() {}, blur() {},
      hasAttribute(key) { return key in this; }, removeAttribute(key) { delete this[key]; } }]));
  const document = { documentElement: {}, getElementById: id => elements[id] };
  const calls = [], streams = [], closed = [];
  let state = initial;
  const update = ctx => { context = ctx; bridge.notify(ctx); };
  const bridge = {
    async ready() { return context; },
    onContext(fn) { this.notify = fn; fn(context); return () => {}; },
    t: key => context.locale + '/' + key,
    async subscribeSSE(path, handlers, params) {
      assert.equal(path, 'stream');
      streams.push({ ...handlers, ...params });
      handlers.onMessage({ parsed: { type: 'state', ...state } });
      return String(streams.length);
    },
    async unsubscribeSSE(id) { closed.push(id); },
    async apiPost(path, body) {
      assert.equal(path, 'action');
      calls.push(body);
      if (body.action === 'install') state = { ...state, installing: true };
      if (body.action === 'takeover' || body.action === 'release') state = { ...state, manual: body.action === 'takeover' };
      return state;
    },
  };
  const window = { AstrBotPluginView: bridge, addEventListener(name, handler) { this[name] = handler; } };
  const run = Object.getPrototypeOf(async () => {}).constructor;
  await new run('window', 'document', await file('views/browser/app.js'))(window, document);
  await settle();
  return { elements, calls, streams, closed, update, window, bridge };
}

test('a link opens once, missing Chromium waits for consent, and each chat owns its stream', async () => {
  const link = { id: 'nav1', url: ready.url };
  const ctx = { sessionId: null, locale: 'zh-CN', browserNavigation: link };
  const { elements, calls, streams, closed, update, window } = await open(ctx, { ...ready, installed: false });
  assert.equal(streams[0].session_id, '');
  assert.equal(elements.install.hidden, false);
  update({ ...ctx, locale: 'ja-JP' });
  await settle();
  assert.equal(calls.filter(c => c.action === 'goto').length, 1);
  assert.ok(!calls.some(c => c.action === 'install'));
  assert.match(elements.install.textContent, /^ja-JP\//);
  elements.install.onclick();
  await settle();
  assert.deepEqual(calls.at(-1), { action: 'install', session_id: '' });
  streams[0].onMessage({ parsed: { type: 'state', ...ready } });
  assert.equal(elements.install.hidden, true);
  assert.equal(elements.control.hidden, true);
  update({ ...ctx, browserNavigation: { ...link, id: 'nav2' } });
  await settle();
  assert.deepEqual(calls.at(-1), { action: 'goto', url: ready.url, session_id: '' });
  update({ sessionId: 'other', locale: 'en-US' });
  await settle();
  assert.deepEqual(closed, ['1']);
  assert.equal(streams[1].session_id, 'other');
  streams[0].onMessage({ parsed: { type: 'frame', data: 'old' } });
  assert.ok(!elements.frame.src);
  window.pagehide();
  assert.deepEqual(closed, ['1', '2']);
  assert.ok(!calls.some(c => c.action === 'close'));
});

test('takeover forwards scaled clicks, wheel movement and committed IME text on the same page', async () => {
  const { elements, calls, streams, bridge } = await open({ sessionId: 'chat', locale: 'en-US' });
  const { frame, keyboard, control } = elements;
  streams[0].onMessage({ parsed: { type: 'frame', data: 'Zm9v' } });
  assert.equal(frame.src, 'data:image/jpeg;base64,Zm9v');
  frame.getBoundingClientRect = () => ({ left: 30, top: 100, width: 600, height: 400 });
  const point = { clientX: 180, clientY: 300, preventDefault() {} };
  control.onclick();
  await settle();
  frame.onclick(point);
  frame.onwheel({ ...point, deltaX: 0, deltaY: 80, deltaMode: 0 });
  keyboard.oncompositionstart();
  assert.ok(keyboard.className);
  keyboard.value = 'dan';
  keyboard.oninput({ isComposing: true });
  keyboard.onkeydown({ key: 'Enter', isComposing: true });
  keyboard.value = '单号';
  keyboard.oncompositionend();
  assert.equal(keyboard.className, '');
  keyboard.oninput({ isComposing: false });
  keyboard.onkeydown({ key: 'Enter', preventDefault() {} });
  await settle();
  control.onclick();
  await settle();
  assert.deepEqual(calls, [
    { action: 'takeover' }, { action: 'click', x: 0.25, y: 0.5 },
    { action: 'scroll', x: 0.25, y: 0.5, dx: 0, dy: 80 },
    { action: 'insert', text: '单号' }, { action: 'press', key: 'Enter' },
    { action: 'release' },
  ].map(body => ({ ...body, session_id: 'chat' })));
  bridge.apiPost = async () => ({ error: 'ACTION_FAILED' });
  elements.reload.onclick();
  await settle();
  assert.equal(frame.hidden, false);
  assert.equal(elements.problem.hidden, false);
  assert.match(elements.problem.textContent, /ACTION_FAILED$/);
  streams[0].onMessage({ parsed: { type: 'state', ...ready, url: '' } });
  streams[0].onMessage({ parsed: { type: 'frame', data: 'late' } });
  assert.equal(frame.hidden, true);
});

test('an initial worker failure offers reconnection rather than installing Chromium', async () => {
  const { elements, streams, closed, calls } = await open({ sessionId: 'test', locale: 'zh-CN' }, { error: 'ACTION_FAILED' });
  assert.match(elements.hint.textContent, /ACTION_FAILED$/);
  assert.equal(elements.install.hidden, true);
  assert.equal(elements.retry.hidden, false);
  elements.retry.onclick();
  await settle();
  assert.deepEqual(closed, ['1']);
  streams[1].onMessage({ parsed: { type: 'state', ...ready } });
  assert.equal(elements.retry.hidden, true);
  assert.deepEqual(calls, []);
  elements.address.value = 'carrier.example/orders';
  elements.navigation.onsubmit({ preventDefault() {} });
  await settle();
  assert.deepEqual(calls, [{ session_id: 'test', action: 'goto', url: 'https://carrier.example/orders' }]);
});

test('initial theme metadata and message snapshots never connect to the standalone browser', async () => {
  const { elements, streams, calls, update } = await open({ target: 'plugin_page', locale: 'en-US' });
  assert.equal(streams.length, 0);
  update({ sessionId: 'chat', locale: 'en-US', view: { id: 'message', revision: 1 } });
  assert.equal(streams.length, 0);
  assert.equal(elements.hint.textContent, 'en-US/views.browser.workbenchOnly');
  assert.equal(elements.install.hidden, true);
  assert.equal(elements.navigation.hidden, true);
  assert.equal(elements.retry.hidden, true);
  assert.deepEqual(calls, []);
});

test('bundled browser labels stay aligned in all four dashboard languages', async () => {
  let expected;
  for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
    const { metadata, views } = JSON.parse(await file(`.astrbot-plugin/i18n/${locale}.json`));
    assert.ok(metadata.display_name && metadata.desc);
    const labels = views.browser;
    assert.ok(labels.title && labels.description && Object.values(labels).every(value => value.trim()));
    expected ??= Object.keys(labels).sort();
    assert.deepEqual(Object.keys(labels).sort(), expected);
  }
});
