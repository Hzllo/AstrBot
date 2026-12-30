import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';

const root = new URL('../astrbot/builtin_stars/haulbot_browser/', import.meta.url);
test('the shipped CLI and page driver use a single locked Playwright release', async () => {
  const lock = JSON.parse(await readFile(new URL('package-lock.json', root)));
  const cli = lock.packages['node_modules/@playwright/cli'];
  assert.equal(cli.dependencies.playwright, lock.packages['node_modules/playwright'].version);
  assert.equal(cli.dependencies['playwright-core'], lock.packages['node_modules/playwright-core'].version);
});

const page = 'a'.repeat(64);
async function harness(installed = false) {
  const { BrowserService } = await import(new URL('browser.mjs', root));
  const events = [], visits = [];
  const runtime = {
    installed: async () => installed,
    install: async () => { installed = true; },
    launch: async key => {
      const tab = Object.assign(new EventEmitter(), {
        url: () => visits.at(-1)?.url || 'about:blank',
        title: async () => 'Orders',
        goto: async url => { visits.push({ key, url }); },
        screencast: { start: async () => {}, stop: async () => {} },
      });
      const pages = [tab];
      return Object.assign(new EventEmitter(), { pages: () => pages, close: async () => {} });
    },
  };
  const service = new BrowserService(runtime, (event, data) => events.push({event, data}));
  return {
    events, visits, service, runtime,
    send: (source, action, input = {}) => service.dispatch(source, { page, action, input }),
  };
}

test('a missing Chromium defers navigation until explicit installation', async () => {
  const { runtime, send, events, visits } = await harness();
  let startInstall, finishInstall;
  const install = runtime.install;
  runtime.install = () => new Promise(resolve => { startInstall = true; finishInstall = () => resolve(install()); });
  assert.equal((await send('watch', 'start')).installed, false);
  const url = 'https://carrier.example/orders';
  assert.equal((await send('agent','goto',{url})).installed, false);
  assert.equal(startInstall, undefined);
  assert.deepEqual(visits, []);
  await assert.rejects(send('agent', 'install'));
  assert.equal((await send('user', 'install')).installing, true);
  finishInstall();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(visits, [{ key: page, url }]);
  assert.ok(events.some(e => e.data.installed && !e.data.installing));
});

test('an existing Chromium goes straight to the page without any install step', async () => {
  const { send, visits, runtime } = await harness(true);
  runtime.install = () => assert.fail('unexpected installation');
  const url = 'https://carrier.example/';
  assert.equal((await send('user', 'goto', { url })).installed, true);
  assert.deepEqual(visits, [{key: page, url}]);
  for (const invalid of ['file:///tmp/local', 'ftp://example.org/file','javascript:void(0)']) {
    await assert.rejects(send('agent', 'goto', { url: invalid }));
  }
  assert.equal(visits.length, 1);
});

test('the agent, frames and manual input use one page, with explicit takeover and release', async () => {
  const { runtime, send, events } = await harness(true);
  const calls = [];
  const launch = runtime.launch;
  runtime.launch = async key => {
    const browser = await launch(key);
    const [tab] = browser.pages();
    tab.ariaSnapshot = async () => 'button [ref=e4]';
    tab.getByRef = ref => ({
      click: async () => calls.push(['click', ref]),
      fill: async value => calls.push(['fill', ref, value]),
      selectOption: async value => calls.push(['select', ref, value]),
    });
    tab.viewportSize = () => ({ width: 1200, height: 800 });
    tab.screencast.start = async ({onFrame}) => onFrame({data:Buffer.from('jpeg')});
    tab.screencast.stop = async () => calls.push('stop');
    tab.mouse = {
      click: async (x,y) => calls.push([x,y]),
      move: async () => {},
      wheel: async (x,y) => calls.push(['wheel', x, y]),
    };
    tab.keyboard = { insertText: async value => calls.push(['text', value]) };
    browser.close = async () => calls.push('closed');
    return browser;
  };
  await send('agent', 'goto', {url:'https://carrier.example/login'});
  await send('watch','start');
  assert.ok(events.some(e => e.event === 'frame' && e.data.data === Buffer.from('jpeg').toString('base64')));
  assert.match((await send('agent', 'snapshot')).snapshot, /ref=e4/);
  await send('agent','click',{ref:'e4'});
  await send('agent','fill',{ref:'e2',value:'查询'});
  assert.equal((await send('user','takeover')).manual, true);
  assert.equal((await send('agent','click',{ref:'e4'})).manual, true);
  await assert.rejects(send('agent','release'));
  await send('user','click',{x:0.5,y:0.25});
  await send('user','insert',{text:'订单'});
  await send('user','scroll',{x:0.2,y:0.2,dx:0,dy:120});
  assert.equal((await send('user','release')).manual, false);
  await send('agent','select',{ref:'e8',value:'NY'});
  await send('watch','stop');
  await assert.rejects(send('agent', 'click',{ ref:'e4' }));
  await send('user', 'close');
  assert.deepEqual(calls,[['click','e4'], ['fill','e2','查询'], [600,200], ['text','订单'],
    ['wheel',0,120], ['select','e8','NY'], 'stop','closed']);
});

test('the sidebar and AI follow the same login popup and return to the opener on close', async () => {
  const { runtime, send, events } = await harness(true);
  const context = await runtime.launch(page);
  runtime.launch = async () => context;
  const [opener] = context.pages();
  opener.ariaSnapshot = async () => 'Orders';
  const frames = [];
  opener.screencast.start = async () => frames.push('orders');
  await send('watch', 'start');
  await send('agent', 'goto', {url: 'https://carrier.example/orders'});
  const popup = Object.assign(new EventEmitter(), {
    url: () => 'https://login.example/',
    title: async () => 'Login',
    ariaSnapshot: async () => 'Sign in',
    screencast: { start: async () => frames.push('login'), stop: async () => {} },
    close: async () => context.pages().pop().emit('close'),
  });
  context.pages().push(popup);
  context.emit('page', popup);
  assert.equal((await send('agent', 'snapshot')).snapshot, 'Sign in');
  assert.equal(events.at(-1).data.url, popup.url());
  await popup.close();
  assert.equal((await send('agent', 'snapshot')).snapshot, 'Orders');
  assert.equal(events.at(-1).data.url, opener.url());
  assert.deepEqual(frames, ['orders', 'login', 'orders']);
});

test('taking over cancels queued AI actions even after control is returned', {timeout: 2000}, async () => {
  const { runtime, send } = await harness(true);
  const calls = [];
  const launch = runtime.launch;
  let allowFirst, firstStarted;
  const started = new Promise(resolve => { firstStarted = resolve; });
  runtime.launch = async key => {
    const browser = await launch(key);
    browser.pages()[0].getByRef = ref => ({
      async click() {
        calls.push(ref);
        firstStarted();
        await new Promise(resolve => { allowFirst = resolve; });
      },
    });
    return browser;
  };
  await send('watch','start');
  await send('agent','goto',{url:'https://carrier.example/'});
  const first = send('agent','click',{ref:'e1'});
  await started;
  const second = send('agent','click',{ref:'e2'});
  const take = send('user','takeover');
  const release = send('user','release');
  allowFirst();
  await Promise.all([first,second,take,release]);
  assert.deepEqual(calls,['e1']);
});

test('failed downloads retain the requested link for an explicit retry', async () => {
  const { runtime, send, visits, events } = await harness();
  const install = runtime.install;
  runtime.install = async () => { throw new Error('unavailable'); };
  await send('watch','start');
  await send('user','goto',{url:'https://carrier.example/'});
  await send('user','install');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(events.at(-1).data.error,'INSTALL_FAILED');
  assert.equal(visits.length, 0);
  runtime.install = install;
  await send('user','install');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(visits.length, 1);
});
