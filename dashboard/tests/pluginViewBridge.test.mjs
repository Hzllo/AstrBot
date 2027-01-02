import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = await readFile(
  new URL("../../astrbot/dashboard/plugin_page_bridge.js", import.meta.url),
  "utf8",
);

function setupBridge(target = "chat_message") {
  const sent = [];
  const styles = new Map();
  const attributes = new Map();
  let receive;
  let resize;
  let bodyHeight = 410;
  let uuid = 0;
  const parent = { postMessage: (message) => sent.push(message) };
  const body = { getBoundingClientRect: () => ({ height: bodyHeight }) };
  const document = {
    readyState: "complete",
    body,
    documentElement: {
      setAttribute: (key, value) => attributes.set(key, value),
      style: { setProperty: (key, value) => styles.set(key, value) },
    },
  };
  const window = {
    location: { origin: "null" },
    parent,
    document,
    getComputedStyle: () => ({ marginTop: "0px", marginBottom: "8px" }),
    addEventListener: (_name, handler) => {
      receive = handler;
    },
    ResizeObserver: class {
      constructor(callback) {
        resize = callback;
      }
      observe(element) {
        assert.equal(element, body);
      }
    },
  };
  vm.runInNewContext(source, {
    window,
    document,
    structuredClone,
    console,
    crypto: { randomUUID: () => `click-${++uuid}` },
  });
  const context = {
    target,
    locale: "en-US",
    isDark: false,
    themeColors: {
      primary: "#336699",
      primaryText: "#111111",
      border: "#dddddd",
    },
    ...(target !== "plugin_page"
      ? { view: { id: "reading", revision: 1, data: { count: 0 } } }
      : {}),
  };
  return {
    bridge: window.AstrBotPluginView,
    window,
    parent,
    context,
    styles,
    attributes,
    sent,
    deliver(message, origin = "https://dashboard.test", sender = parent) {
      receive({
        source: sender,
        origin,
        data: {
          channel: "astrbot-plugin-page",
          ...(target !== "plugin_page" ? { session: "host-session" } : {}),
          ...message,
        },
      });
    },
    resize(height) {
      bodyHeight = height;
      resize();
    },
  };
}

for (const target of ["chat_message", "chat_workbench", "chat_workbench_with_launcher", "plugin_page"]) {
  test(`${target} shares context, automatic CSS tokens, and live theme updates`, async () => {
    const env = setupBridge(target);
    assert.equal(env.sent[0].kind, "ready");
    assert.equal(env.window.AstrBotPluginPage, env.bridge);
    assert.equal(env.window.astrbot, undefined);
    const ready = env.bridge.ready();
    env.deliver({ kind: "context", context: env.context });
    assert.equal((await ready).target, target);
    const revisions = [];
    if (target !== "plugin_page") {
      env.bridge.view.subscribe((view) => revisions.push(view.revision));
    }
    assert.equal(env.attributes.get("data-theme"), "light");
    assert.equal(env.styles.get("color-scheme"), "light");
    assert.equal(env.styles.get("--astrbot-color-primary"), "#336699");
    assert.equal(env.styles.get("--astrbot-color-text"), "#111111");
    assert.equal(env.styles.get("background"), undefined);
    const changes = [];
    const off = env.bridge.onContext((context) => changes.push(context.isDark));
    env.deliver({
      kind: "context",
      context: {
        isDark: true,
        themeColors: {
          primary: "#99bbdd",
          primaryText: "#eeeeee",
          border: "#333333",
          background: "#161616",
          surface: "#242424",
          "on-primary": "#000000",
        },
      },
    });
    assert.deepEqual(changes, [false, true]);
    assert.equal(env.attributes.get("data-theme"), "dark");
    assert.equal(env.styles.get("color-scheme"), "dark");
    assert.equal(env.styles.get("--astrbot-color-primary"), "#99bbdd");
    assert.equal(env.styles.get("--astrbot-color-text"), "#eeeeee");
    assert.equal(env.styles.get("--astrbot-color-background"), "#161616");
    assert.equal(env.styles.get("--astrbot-color-border"), "#333333");
    // A custom palette can change without changing light/dark mode.
    env.deliver({
      kind: "context",
      context: { themeColors: { primary: "#aabbcc" } },
    });
    assert.equal(env.styles.get("--astrbot-color-primary"), "#aabbcc");
    assert.equal(env.styles.get("--astrbot-color-text"), "#e8eaed");
    off();
    env.deliver({ kind: "context", context: { isDark: false } });
    assert.equal(env.styles.get("color-scheme"), "light");
    assert.deepEqual(changes, [false, true, true]);
    assert.deepEqual(revisions, target !== "plugin_page" ? [1] : []);
  });
}

test("workbench visibility reaches context subscribers while hidden snapshots stay current on reopen", async () => {
  const env = setupBridge("chat_workbench_with_launcher");
  const seen = [];
  env.bridge.onContext(context => seen.push([context.visible, context.view.revision, context.view.data.count]));
  env.deliver({ kind: "context", context: { ...env.context, visible: false } });
  assert.equal((await env.bridge.ready()).visible, false);
  env.deliver({ kind: "context", context: {
    visible: false, view: { id: "reading", revision: 2, data: { count: 24 } },
  } });
  env.deliver({ kind: "context", context: { visible: true } });
  env.deliver({ kind: "context", context: { visible: false } });
  env.deliver({ kind: "context", context: {
    visible: false, view: { id: "reading", revision: 3, data: { count: 25 } },
  } });
  env.deliver({ kind: "context", context: { visible: true } });
  assert.deepEqual(seen, [
    [false, 1, 0], [false, 2, 24], [true, 2, 24],
    [false, 2, 24], [false, 3, 25], [true, 3, 25],
  ]);
});

test("chat actions use the shared request protocol and apply snapshots before settling", async () => {
  const env = setupBridge();
  env.deliver({ kind: "context", context: env.context });
  await env.bridge.ready();
  const revisions = [];
  env.bridge.view.subscribe((view) => {
    revisions.push(view.revision);
    view.data.count = 999;
  });
  assert.equal(env.bridge.getContext().view.data.count, 0);
  const pending = env.bridge.view.action("demo:increment", { amount: 1 });
  await Promise.resolve();
  const request = env.sent.at(-1);
  assert.equal(request.action, "view:action");
  assert.equal(request.input.expected_revision, 1);
  assert.equal(request.session, "host-session");
  await assert.rejects(env.bridge.view.action("demo:increment"), {
    code: "ACTION_IN_PROGRESS",
  });
  for (const delivery of [
    () =>
      env.deliver(
        {
          kind: "response",
          requestId: request.requestId,
          ok: true,
          snapshot: { revision: 99, data: {} },
        },
        "https://evil.test",
      ),
    () =>
      env.deliver(
        { kind: "response", requestId: request.requestId, ok: true },
        "https://dashboard.test",
        {},
      ),
    () =>
      env.deliver({
        kind: "response",
        session: "wrong",
        requestId: request.requestId,
        ok: true,
      }),
  ])
    delivery();
  assert.deepEqual(revisions, [1]);
  env.deliver({
    kind: "response",
    requestId: request.requestId,
    ok: true,
    snapshot: { id: "reading", revision: 2, data: { count: 1 } },
  });
  await pending;
  assert.deepEqual(revisions, [1, 2]);
  env.deliver({
    kind: "context",
    context: { view: env.context.view, isDark: true },
  });
  assert.deepEqual(revisions, [1, 2]);
  assert.equal(env.attributes.get("data-theme"), "dark");
  const conflict = env.bridge.view.action("demo:increment");
  await Promise.resolve();
  env.deliver({
    kind: "response",
    requestId: env.sent.at(-1).requestId,
    ok: false,
    snapshot: { id: "reading", revision: 3, data: { count: 2 } },
    error: { code: "REVISION_CONFLICT", message: "Reloaded" },
  });
  await assert.rejects(conflict, { code: "REVISION_CONFLICT" });
  assert.deepEqual(revisions, [1, 2, 3]);
  await assert.rejects(env.bridge.apiGet("private"), {
    code: "UNSUPPORTED_CAPABILITY",
  });
});

test("existing plugin APIs, SSE, alias, and bootstrap context remain supported", async () => {
  const env = setupBridge("plugin_page");
  env.bridge.__setInitialContext(env.context);
  assert.equal((await env.bridge.ready()).target, "plugin_page");
  env.deliver({ kind: "context", context: env.context });
  const result = env.bridge.apiPost("settings/save", { enabled: true });
  assert.equal(env.sent.at(-1).action, "api:post");
  env.deliver({
    kind: "response",
    requestId: env.sent.at(-1).requestId,
    ok: true,
    data: { saved: true },
  });
  assert.equal((await result).saved, true);
  const failed = env.bridge.apiGet("fail");
  env.deliver({
    kind: "response",
    requestId: env.sent.at(-1).requestId,
    ok: false,
    error: "Old host error",
  });
  await assert.rejects(failed, { message: "Old host error" });
  const events = [];
  const subscription = env.bridge.subscribeSSE("events", {
    onMessage: (event) => events.push(event.parsed),
  });
  const request = env.sent.at(-1);
  env.deliver({ kind: "response", requestId: request.requestId, ok: true });
  const subscriptionId = await subscription;
  env.deliver({ kind: "sse_message", subscriptionId, data: '{"count":1}' });
  assert.deepEqual(JSON.parse(JSON.stringify(events)), [{ count: 1 }]);
  await assert.rejects(env.bridge.view.action("demo:increment"), {
    code: "UNSUPPORTED_CAPABILITY",
  });
});

test("chat views report growth and shrinkage without duplicate resize messages", async () => {
  const env = setupBridge();
  env.deliver({ kind: "context", context: env.context });
  await env.bridge.ready();
  env.resize(410);
  env.resize(410);
  env.resize(560);
  env.resize(200);
  assert.deepEqual(
    env.sent
      .filter((message) => message.kind === "resize")
      .map((message) => message.height),
    [418, 568, 208],
  );
});


test("launcher views receive session changes and use plugin APIs without a message snapshot", async () => {
  const harness = setupBridge("plugin_page");
  harness.context.target = "chat_workbench_with_launcher";
  harness.context.sessionId = "session-one";
  harness.deliver({kind: "context", context: harness.context});
  await harness.bridge.ready();
  assert.equal(harness.bridge.getContext().sessionId, "session-one");
  const result = harness.bridge.apiGet("usage", {session_id: "session-one"});
  const request = harness.sent.at(-1);
  assert.equal(request.action, "api:get");
  harness.deliver({kind: "response", requestId: request.requestId, ok: true, data: {count: 1}});
  assert.equal((await result).count, 1);
  await assert.rejects(harness.bridge.view.action("run"), {code: "UNSUPPORTED_CAPABILITY"});
  harness.deliver({kind: "context", context: {sessionId: "session-two"}});
  assert.equal(harness.bridge.getContext().sessionId, "session-two");
});

test("saved app hosts send instance without view and unwrap API responses only once", async () => {
  const host = await readFile(new URL("../src/components/plugins/PluginViewFrame.vue", import.meta.url), "utf8");
  const messages = [], responses = [], calls = [];
  const payload = { app: { id: "saved-app" }, html: "<p>Saved result</p>", data: [{ value: 1 }], buttons: [] };
  const context = vm.createContext({
    plugin: { value: { name: "haulbot_workbench", i18n: {} } },
    page: { value: { name: "app" } },
    props: { target: "chat_workbench_with_launcher", instance: "saved-app", sessionId: "session" },
    pluginDisplayName: plugin => plugin.name,
    localizedPageTitle: { value: "Saved app" }, locale: { value: "en-US" },
    toPostMessageData: value => value,
    workbenchLinks: { token: "link-token" },
    theme: { global: { current: { value: { dark: false, colors: {} } } } },
    postToIframe: message => messages.push(message),
    sendBridgeResponse: (...args) => responses.push(args),
    buildPluginApiPath: endpoint => `/scoped/${endpoint}`,
    axios: Object.fromEntries(["get", "post"].map(method => [method, async (...args) => {
      calls.push([method, ...args]);
      return { data: { status: "ok", data: payload } };
    }])),
  });
  vm.runInContext(host.slice(host.indexOf("const sendIframeContext ="), host.indexOf("const handleWindowMessage =")) +
    "\nsendIframeContext();", context);
  assert.equal(messages[0].context.instance, "saved-app");
  assert.equal(messages[0].context.pageName, "app");
  assert.equal(Object.hasOwn(messages[0].context, "view"), false);
  assert.equal(Object.hasOwn(messages[0].context, "workbenchChange"), false);
  assert.equal(Object.hasOwn(messages[0].context, "workbenchHeaderStatus"), false);
  context.props.workbenchHeaderStatus = true;
  context.props.workbenchChange = { app_id: "saved-app", change_id: "edit", current: true };
  vm.runInContext("sendIframeContext()", context);
  assert.equal(messages[1].context.workbenchHeaderStatus, true);
  assert.deepEqual(messages[1].context.workbenchChange, context.props.workbenchChange);
  assert.equal(Object.hasOwn(messages[1].context, "view"), false);
  for (const action of ["api:get", "api:post"]) {
    context.request = { requestId: action, action, endpoint: "apps/saved-app", body: { confirmed: true } };
    await vm.runInContext("handleBridgeRequest(request)", context);
    assert.deepEqual(responses.at(-1), [action, true, payload]);
    assert.equal(responses.at(-1)[2].data, payload.data, "application data must not replace the response object");
  }
  assert.equal(calls[0][1], "/scoped/apps/saved-app");
  assert.equal(calls[1][2], context.request.body);
});


test("only the ready resident browser receives and consumes the transient workbench link", async () => {
  const host = await readFile(new URL("../src/components/plugins/PluginViewFrame.vue", import.meta.url), "utf8");
  const messages = [];
  const navigation = { id: "link", url: "https://orders.example/1" };
  const context = vm.createContext({
    plugin: { value: { name: "other" } }, page: { value: { name: "browser" } },
    props: { target: "chat_workbench_with_launcher", sessionId: "", browserNavigation: navigation },
    iframeMessageOrigin: "null", pluginDisplayName: plugin => plugin.name,
    localizedPageTitle: { value: "Browser" }, locale: { value: "en-US" },
    toPostMessageData: value => value, workbenchLinks: { token: "link-token" },
    theme: { global: { current: { value: { dark: false, colors: {} } } } },
    postToIframe: message => messages.push(message),
    emit: name => {
      assert.equal(name, "browser-navigation-sent");
      context.props.browserNavigation = undefined;
    },
  });
  const send = vm.runInContext(host.slice(host.indexOf("const sendIframeContext ="),
    host.indexOf("const handleBridgeRequest =")) + "\nsendIframeContext", context);
  send();
  assert.equal(messages.at(-1).context.browserNavigation, undefined);
  context.plugin.value.name = "haulbot_browser";
  context.iframeMessageOrigin = null;
  send();
  assert.equal(messages.at(-1).context.browserNavigation, undefined);
  context.iframeMessageOrigin = "null";
  send();
  assert.deepEqual(messages.at(-1).context.browserNavigation, navigation);
  assert.equal(messages.at(-1).context.sessionId, null);
  send();
  assert.equal(messages.at(-1).context.browserNavigation, undefined);
});

test("save and status notifications are scoped to the connected built-in frame, current token and app", async () => {
  const host = await readFile(new URL("../src/components/plugins/PluginViewFrame.vue", import.meta.url), "utf8");
  const frame = { contentWindow: {}, isConnected: true };
  let saves = 0;
  const events = [];
  const env = vm.createContext({
    BRIDGE_CHANNEL: "astrbot-plugin-page", BRIDGE_TARGET_ORIGIN: "https://host.test",
    iframeMessageOrigin: "null", getIframeWindow: () => frame.contentWindow, iframeRef: { value: frame },
    loading: { value: false }, errorMessage: { value: "" }, workbenchLinks: { token: "active" },
    pluginName: { value: "haulbot_workbench" }, plugin: { value: { name: "haulbot_workbench" } },
    pageName: { value: "app" }, page: { value: { name: "app" } },
    props: { target: "chat_workbench_with_launcher", instance: "a" },
    notifyWorkbenchSaved: () => saves++,
    emit: (...args) => events.push(args),
  });
  const receive = vm.runInContext(host.slice(host.indexOf("const handleWindowMessage ="),
    host.indexOf("const handleIframeLoad =")) + "\nhandleWindowMessage", env);
  const send = (fields = {}, event = {}) => receive({
    source: frame.contentWindow, origin: "null", ...event,
    data: { channel: "astrbot-plugin-page", kind: "workbench:saved", app_id: "a", token: "active", ...fields },
  });
  send({}, { source: {} });
  send({}, { origin: "https://foreign.test" });
  send({}, { origin: env.BRIDGE_TARGET_ORIGIN });
  send({ channel: "other" });
  send({ app_id: "b" });
  send({ token: "previous" });
  frame.isConnected = false;
  send();
  frame.isConnected = true;
  env.plugin.value.name = "other";
  send();
  env.plugin.value.name = "haulbot_workbench";
  env.workbenchLinks.token = "rotated";
  send();
  assert.equal(saves, 0);
  send({ token: "rotated" });
  assert.equal(saves, 1);
  const status = { kind: "running", label: "Refresh" };
  const update = { kind: "workbench:status", token: "rotated", status };
  send(update);
  env.props.workbenchHeaderStatus = true;
  send({ ...update, app_id: "b" });
  send({ ...update, token: "active" });
  send({ ...update, status: { kind: "error", label: "Failure" } });
  send({ ...update, status: { kind: "running", label: 12 } });
  assert.deepEqual(events, []);
  send(update);
  send({ ...update, status: null });
  assert.deepEqual(events, [["workbench-status", status], ["workbench-status", null]]);
  assert.equal(saves, 1);
});

test("with-launcher views use actions only when opened with a message snapshot", async () => {
  const message = setupBridge("chat_workbench_with_launcher");
  message.deliver({ kind: "context", context: message.context });
  await message.bridge.ready();
  const action = message.bridge.view.action("demo:increment", { amount: 1 });
  await Promise.resolve();
  const request = message.sent.at(-1);
  assert.equal(request.action, "view:action");
  message.deliver({ kind: "response", requestId: request.requestId, ok: true });
  await action;
  await assert.rejects(message.bridge.apiGet("usage"), { code: "UNSUPPORTED_CAPABILITY" });
  await assert.rejects(message.bridge.chat.send("hello"), { code: "UNSUPPORTED_CAPABILITY" });

  const resident = setupBridge("plugin_page");
  resident.context.target = "chat_workbench_with_launcher";
  resident.context.sessionId = "session-one";
  resident.deliver({ kind: "context", context: resident.context });
  await resident.bridge.ready();
  for (const method of ["fill", "send"]) {
    const result = resident.bridge.chat[method]("hello");
    await Promise.resolve();
    const request = resident.sent.at(-1);
    assert.equal(request.action, `chat:${method}`);
    assert.equal(request.sessionId, "session-one");
    resident.deliver({ kind: "response", requestId: request.requestId, ok: true, data: {sessionId: "session-one"} });
    assert.equal((await result).sessionId, "session-one");
  }
});
