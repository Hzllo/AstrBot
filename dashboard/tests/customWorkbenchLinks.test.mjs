import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { effectScope, nextTick, reactive, watch } from "vue";
import { vueSetup } from "./helpers/vueSetup.mjs";

const source = readFileSync(new URL("../src/utils/customWorkbenchLinks.js", import.meta.url), "utf8");
function setup(desktop = false, preview = false, cryptoOverride) {
  const opened = [], external = [];
  const frame = { contentWindow: {}, isConnected: true, getClientRects: () => [{}] };
  const document = { visibilityState: "visible", activeElement: frame };
  const navigator = { userActivation: { isActive: true } };
  const window = { location: { origin: "https://host.example" }, open: (...args) => external.push(args) };
  if (desktop) window.astrbotDesktop = { openExternalUrl: async href => external.push(href) };
  let sequence = 0;
  const context = vm.createContext({ window, document, navigator, URL,
    crypto: cryptoOverride || { randomUUID: () => `host-${++sequence}` } });
  vm.runInContext(source.replace("export function", "function") + "\nthis.links = createWorkbenchLinkHandler();", context);
  const view = { pluginName: "haulbot_workbench", pageName: "app", ...(preview ? { viewId: "preview" } : { instance: "saved" }) };
  const message = { channel: "astrbot-plugin-page", kind: "workbench:open-link", id: 1,
    href: "https://review.example/a?q=%E4%B8%AD%26%2f&next=a%3Db#part%202",
    token: context.links.token, instance: view.instance || null, viewId: view.viewId || null };
  return { opened, external, frame, document, navigator, view, message,
    reset: () => { vm.runInContext("links = createWorkbenchLinkHandler();", context); },
    deliver: (fields = {}, event = {}, current = view) => context.links.open({ source: frame.contentWindow, origin: "null", data: { ...message, ...fields }, ...event }, frame, current, navigation => opened.push(navigation)),
  };
}

test("without randomUUID both workbench tokens use secure random bytes", async () => {
  let calls = 0;
  const crypto = { getRandomValues(bytes) {
    assert.equal(bytes.length, 16);
    calls += 1;
    bytes.forEach((_byte, index) => { bytes[index] = index + calls; });
    return bytes;
  } };
  const env = setup(false, false, crypto);
  assert.equal(env.message.token, "0102030405060708090a0b0c0d0e0f10");
  await env.deliver();
  assert.equal(env.opened.length, 1);

  const app = readFileSync(new URL("../../astrbot/builtin_stars/haulbot_workbench/views/app/app.js", import.meta.url), "utf8");
  const context = vm.createContext({ crypto, frame: {}, generation: 0, CHANNEL: "haulbot-app" });
  vm.runInContext(app.slice(app.indexOf("function json("), app.indexOf("function reply(")) + '\nrender("<p>preview</p>", []);', context);
  assert.equal(context.linkToken, "02030405060708090a0b0c0d0e0f1011");
  assert.match(context.frame.srcdoc, /token: "02030405060708090a0b0c0d0e0f1011"/);
  assert.equal(calls, 2);
});

for (const desktop of [false, true]) for (const preview of [false, true]) {
  test(`${desktop ? "desktop" : "web"} ${preview ? "preview" : "saved"} opens both links once without changing their URL`, async () => {
    const env = setup(desktop, preview);
    await env.deliver(); await env.deliver();
    const second = "http://review.example/other?x=%2F#two";
    await env.deliver({ id: 2, href: second });
    assert.deepEqual(env.external, []);
    assert.deepEqual(env.opened.map(entry => entry.url), [env.message.href, second]);
    assert.equal(typeof env.opened[0].id, "string");
    assert.notEqual(env.opened[0].id, env.opened[1].id);
  });
}

test("host enforces protocol, source, current view and foreground user activation", async () => {
  const env = setup();
  for (const href of ["javascript:alert(1)", "file:///tmp/a", "data:text/html,a", "mailto:a@example.test", "/relative", "#local", "", null]) await env.deliver({ href });
  for (const fields of [{ channel: "wrong" }, { kind: "request" }, { token: "old" }, { instance: "stale" }, { viewId: "old" }, { id: 0 }, { id: 1.5 }]) await env.deliver(fields);
  await env.deliver({}, { source: {} });
  await env.deliver({}, { origin: "https://foreign.example" });
  await env.deliver({}, {}, { ...env.view, pluginName: "other" });
  await env.deliver({}, {}, { ...env.view, pageName: "other" });
  env.document.activeElement = {}; await env.deliver(); env.document.activeElement = env.frame;
  env.document.visibilityState = "hidden"; await env.deliver(); env.document.visibilityState = "visible";
  env.frame.isConnected = false; await env.deliver(); env.frame.isConnected = true;
  env.frame.getClientRects = () => []; await env.deliver(); env.frame.getClientRects = () => [{}];
  env.navigator.userActivation.isActive = false; await env.deliver(); env.navigator.userActivation.isActive = true;
  assert.equal(env.opened.length, 0);
  await env.deliver(); assert.equal(env.opened.length, 1);
  env.reset();
  await env.deliver({ id: 2 });
  assert.equal(env.opened.length, 1);
  await env.deliver({ token: "host-2" });
  assert.equal(env.opened.length, 2);
});

test("another click on the same link remains distinct when a new document resets its sequence", async () => {
  const env = setup(true);
  await env.deliver();
  env.reset();
  await env.deliver({ token: "host-2" });
  assert.deepEqual(env.external, []);
  assert.deepEqual(env.opened.map(entry => entry.url), [env.message.href, env.message.href]);
  assert.notEqual(env.opened[0].id, env.opened[1].id);
});

test("both iframe hosts use the restricted handler without granting sandbox permissions", () => {
  const page = readFileSync(new URL("../src/components/plugins/PluginViewFrame.vue", import.meta.url), "utf8");
  const card = readFileSync(new URL("../src/components/chat/message_list_comps/PluginViewCard.vue", import.meta.url), "utf8");
  for (const host of [page, card]) {
    assert.match(host, /createWorkbenchLinkHandler\(\)/);
    assert.match(host, /message.kind === "workbench:open-link"/);
    assert.match(host, /workbenchLinks.open\(event,[\s\S]*?}, openBrowser\)/);
    assert.match(host, /workbenchLinkToken: workbenchLinks.token/);
    assert.doesNotMatch(host, /sandbox="[^"]*(?:allow-popups|allow-top-navigation|allow-same-origin)/);
  }
});

test("standalone workbenches show the browser in the app and drop the link on departure", async t => {
  const scope = effectScope();
  t.after(() => scope.stop());
  const route = reactive({ path: "/custom-workbench/orders", fullPath: "/custom-workbench/orders", meta: {} });
  const workbenchBrowserKey = Symbol();
  let open;
  const { binding, template } = scope.run(() => vueSetup("layouts/full/FullLayout.vue", {
    useRoute: () => route, useCustomizerStore() {}, useCommonStore() {}, useRouterLoadingStore() {},
    useDisplay: () => ({}), useMobileDrawerStore: () => ({ SET() {} }),
    defineAsyncComponent() {}, onBeforeUnmount() {}, watch, workbenchBrowserKey,
    provide(key, handler) { if (key === workbenchBrowserKey) open = handler; },
  }));
  const navigation = { id: "one", url: "https://review.example/orders" };
  open(navigation);
  assert.equal(binding.browserOpen.value, true);
  assert.deepEqual(binding.browserNavigation.value, navigation);
  assert.match(template, /<v-navigation-drawer[\s\S]*?location="right"[\s\S]*?<PluginViewFrame[\s\S]*?plugin-id="haulbot_browser"[\s\S]*?view-name="browser"/);
  route.fullPath = "/chat";
  await nextTick();
  assert.equal(binding.browserOpen.value, false);
  assert.equal(binding.browserNavigation.value, undefined);
});
