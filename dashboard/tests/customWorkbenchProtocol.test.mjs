import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const viewDir = new URL("../../astrbot/builtin_stars/haulbot_workbench/views/app/", import.meta.url);
const translations = Object.fromEntries(["zh-CN", "en-US", "ja-JP", "ru-RU"].map(locale => [
  locale, JSON.parse(readFileSync(new URL(`../../.astrbot-plugin/i18n/${locale}.json`, viewDir))).views.app,
]));
const source = readFileSync(new URL("protocol.js", viewDir), "utf8");
const { parseApp, parseButtonResult, continueRun } = await import(
  `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`
);
const frame = readFileSync(new URL("../src/components/plugins/PluginViewFrame.vue", import.meta.url), "utf8");

// What the plugin handlers return through json_response({"status", "data"}).
const getAppBody = {
  status: "ok",
  data: {
    app: { id: "a1", buttons: [{ id: "refresh", script: "collect.py", write: false }] },
    html: "<p>日报</p>",
    data: [],
  },
};
const actionBody = {
  status: "ok",
  data: { ok: true, output: { n: 1 }, error: "", data: [{ date: "2026-12-17", value: { n: 1 } }] },
};
// PluginViewFrame passes `response.data?.data ?? response.data` to the view.
const bridgeResult = (body) => body?.data ?? body;

test("the host bridge unwraps the plugin API envelope exactly once", () => {
  assert.match(frame, /sendBridgeResponse\(requestId, true, response\.data\?\.data \?\? response\.data\)/);
});

test("saved apps load from the bridge result without unwrapping it again", () => {
  const parsed = parseApp("a1", bridgeResult(getAppBody));
  assert.deepEqual(parsed.app, { id: "a1", buttons: getAppBody.data.app.buttons });
  assert.equal(parsed.html, "<p>日报</p>");
  assert.deepEqual(parsed.data, []);
  // Unwrapping a second time reaches the app's data records and must fail loudly.
  const twice = bridgeResult(getAppBody);
  assert.throws(() => parseApp("a1", twice?.data ?? twice), /应用数据无效/);
});

test("button results keep ok, output and refreshed data from the bridge result", () => {
  const parsed = parseButtonResult(bridgeResult(actionBody));
  assert.equal(parsed.ok, true);
  assert.deepEqual(parsed.output, { n: 1 });
  assert.equal(parsed.data.length, 1);
  assert.throws(() => parseButtonResult(bridgeResult(actionBody).data), /结果无效/);
});

test("background action acknowledgements retain their run identity", () => {
  const parsed = parseButtonResult({ accepted: true, run_id: "background-1", status: "running" });
  assert.deepEqual(parsed, { kind: "background_run", ok: true, run_id: "background-1", status: "running" });
  assert.throws(() => parseButtonResult({ accepted: true }), /结果无效/);
});

test("the view shell uses the shared parsers for both bridge calls", () => {
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  assert.match(app, /parseApp\(appId, payload/);
  assert.match(app, /parseButtonResult\(\s*await post/);
  assert.doesNotMatch(app, /response\?\.data \?\? response/);
  assert.match(app, /return result\.output/);
  assert.match(app, /subscribeSSE\(/);
  assert.match(app, /background: true/);
  assert.match(app, /readData\(options\)/);
  assert.match(app, /apps\/\$\{app\.id\}\/data/);
  assert.match(app, /getSession\(\)/);
  assert.match(app, /storage:\s*\{/);
  assert.match(app, /cancel\(runId = activeRunId\)/);
  assert.match(app, /actions\/cancel/);
  assert.match(app, /actions\/ack/);
  assert.doesNotMatch(app, /Content-Security-Policy/);
  assert.doesNotMatch(app, /img-src data: blob:/);
  const runButton = app.slice(app.indexOf("async function runButton("), app.indexOf('window.addEventListener("message", async'));
  assert.doesNotMatch(runButton, /return result;|\.\.\.message|\.\.\.result/);
});

const event = { step: "A", item_key: "i1", input: { id: "i1" }, status: "running", output: null, reason: "资料齐全", next: "C" };
const flow = (overrides = {}) => ({
  kind: "workbench_flow", ok: true, data: [], run_id: "r1", ...event,
  error: "", next: null, events: [event], items: [{ item_key: "i1", status: overrides.status || "running", reason: "资料齐全" }],
  summary: { success: 0, skipped: 0, pending: 0 }, ...overrides,
});
const confirmation = {
  type: "confirm", cursor: "private-cursor", app_id: "target-app", action_id: "book",
  label: "预约", confirm: "确认预约？", input: { id: "i1" },
};

test("only a trusted business envelope can drive a flow, never ordinary output", () => {
  const parsed = parseButtonResult({ ok: true, output: flow({ next: confirmation }), data: [] });
  assert.equal(parsed.kind, undefined);
  assert.equal(parsed.output.next.cursor, "private-cursor");
  assert.equal(parseButtonResult(flow()).kind, "workbench_flow");
  assert.throws(() => parseButtonResult({ status: "ok", data: flow() }), /结果无效/);
  assert.throws(() => parseButtonResult(flow({ next: { type: "redirect", cursor: "x" } })), /去向无效/);
  assert.throws(() => parseButtonResult(flow({ status: "unknown" })), /运行结果无效/);
  assert.throws(() => parseButtonResult(flow({ next: { ...confirmation, input: undefined, action_id: "" } })), /去向无效/);
});

for (const decision of [true, false]) {
  test(`confirmation ${decision} consumes one cursor and posts only trusted continuation fields`, async () => {
    const posted = [], shown = [];
    let prompts = 0;
    const first = parseButtonResult(flow({ next: { type: "continue", cursor: "read-cursor" } }));
    const final = flow({ status: decision ? "success" : "skipped", output: decision ? { number: "X1" } : null });
    const result = await continueRun(first, {
      post: async (body) => {
        posted.push(body);
        return posted.length === 1 ? flow({ status: "confirm", next: confirmation }) : final;
      },
      confirm: async ({ next }) => {
        prompts += 1;
        assert.deepEqual(next.input, { id: "i1" });
        assert.equal(next.app_id, "target-app");
        return decision;
      },
      onStep: (result) => shown.push(result),
    });
    assert.deepEqual(posted, [
      { run_id: "r1", cursor: "read-cursor" },
      { run_id: "r1", cursor: "private-cursor", confirm: decision },
    ]);
    assert.equal(prompts, 1);
    assert.equal(shown.length, 3);
    assert.equal(result.output, final.output);
  });
}

test("terminal, lost, repeated and mismatched responses never cause a retry", async () => {
  let posts = 0;
  const options = {
    onStep() {}, confirm: async () => true,
    post: async () => { posts += 1; throw new Error("disconnected"); },
  };
  await continueRun(parseButtonResult(flow()), options);
  assert.equal(posts, 0);
  const first = parseButtonResult(flow({ next: confirmation }));
  await assert.rejects(continueRun(first, options), /disconnected/);
  assert.equal(posts, 1);
  posts = 0;
  await assert.rejects(continueRun(first, { ...options, post: async () => { posts += 1; return first; } }), /重复/);
  assert.equal(posts, 1);
  posts = 0;
  await assert.rejects(continueRun(first, { ...options, post: async () => { posts += 1; return flow({ run_id: "other-run" }); } }), /标识不一致/);
  assert.equal(posts, 1);
});

// A small DOM double exercises presentation functions only, without running an app.
class Node {
  constructor(tag = "div") { this.tag = tag; this.children = []; this.dataset = {}; this.className = ""; this.text = ""; this.isConnected = true; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this.text = ""; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((node) => node.textContent).join(" "); }
  set innerHTML(_value) { throw new Error("Unsafe HTML rendering"); }
  get lastElementChild() { return this.children.at(-1); }
  querySelector(selector) { return this.all().find((node) => node.className.split(" ").includes(selector.slice(1))) || null; }
  all() { return this.children.flatMap((node) => [node, ...node.all()]); }
  contains(node) { return this === node || this.all().includes(node); }
}

function presentation() {
  const nodes = new Map(["toolbar", "execute", "action", "save", "save-state", "page", "run", "save-preview", "confirm", "confirm-body", "confirm-text", "confirm-action", "confirm-args", "confirm-ok", "confirm-cancel"].map((id) => [id, new Node()]));
  let activeElement = null;
  for (const [id, node] of nodes) {
    node.id = id;
    node.focus = () => { activeElement = node; };
    node.classList = { add() {}, remove() {} };
  }
  nodes.get("confirm").append(nodes.get("confirm-body"), nodes.get("confirm-cancel"), nodes.get("confirm-ok"));
  nodes.get("confirm-body").append(nodes.get("confirm-text"), nodes.get("confirm-action"), nodes.get("confirm-args"));
  const document = {
    createElement: (tag) => new Node(tag),
    getElementById: (id) => nodes.get(id),
    get activeElement() { return activeElement; },
    hasFocus: () => true,
  };
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  const functions = app.slice(app.indexOf("function element("), app.indexOf("async function runButton("));
  const context = vm.createContext({ document });
  vm.runInContext(functions, context);
  return { ...context, nodes };
}

test("cumulative steps replace prior steps and final results use actual receipts and business ids", () => {
  const { renderRun, nodes } = presentation();
  const result = flow({
    events: [event, { ...event, step: "C", status: "success", reason: "<img src=x onerror=alert(1)>" }],
    items: [
      { item_key: "i1", status: "success", output: { number: "X1" }, business_id: "X1", reason: "已预约" },
      { item_key: "i2", status: "skipped", reason: "用户取消" },
      { item_key: "i3", status: "pending", reason: "资料缺失" },
    ],
    summary: { success: 1, skipped: 1, pending: 1 },
  });
  renderRun(result);
  renderRun(result);
  const root = nodes.get("run");
  assert.equal(root.all().filter((node) => node.className === "wb-run-step").length, 2);
  assert.deepEqual(root.all().filter((node) => node.className === "wb-run-result").map((node) => node.dataset.status), ["success", "skipped", "pending"]);
  assert.match(root.textContent, /业务号：X1/);
  assert.match(root.textContent, /资料缺失/);
  assert.match(root.textContent, /<img src=x onerror=alert\(1\)>/);
  assert.match(root.textContent, /成功 1 · 跳过 1 · 待处理 1/);
  assert.equal(root.all().some((node) => node.tag === "img"), false);
});

test("save preview renders ordered references, host write flags, mappings and full source as text", () => {
  const { renderPreview, nodes } = presentation();
  const source = "print('<script>untrusted</script>')";
  renderPreview({ manifest: { workflows: { run: { steps: [
    { alias: "A", app_id: "d1", action_id: "query", write: false, input_mapping: "args.filters", output_schema: { type: "array" }, join_key: "id", rules: ["first", "second"], ai: { criterion: "资料齐全" }, prepare_script: "prepare.py", receipt_field: "number" },
    { alias: "C", app_id: "d2", action_id: "book", write: true },
  ] } } }, script_sources: { "prepare.py": source } });
  const text = nodes.get("save-preview").textContent;
  for (const content of ["只读", "写操作", "args.filters", "array", "join_key", "first", "second", "资料齐全", source]) assert.ok(text.includes(content));
  assert.ok(text.indexOf("d1") < text.indexOf("d2"));
  renderPreview({ html: "<p>old preview</p>" });
  assert.equal(nodes.get("save-preview").hidden, true);
});

test("original confirmation buttons show actual parameters and settle once on cancel", async () => {
  const { confirmAction, nodes } = presentation();
  const promise = confirmAction("确认？", "预约（D / book）", { order: "<X1>" });
  const cancel = nodes.get("confirm-cancel").onclick;
  const accept = nodes.get("confirm-ok").onclick;
  cancel();
  accept();
  assert.equal(await promise, false);
  assert.equal(nodes.get("confirm-ok").onclick, null);
  assert.match(nodes.get("confirm-action").textContent, /D \/ book/);
  assert.match(nodes.get("confirm-args").textContent, /<X1>/);
  const html = readFileSync(new URL("index.html", viewDir), "utf8");
  assert.match(html, /href="\.\/workbench-run\.css"/);
  assert.match(html, /class="wb-run-confirm"/);
});

function actionUnit(savedApp, post, confirm = async () => true) {
  const view = presentation();
  const context = vm.createContext({
    app: savedApp, instance: savedApp.id, generation: 0,
    uncertainActions: new Set(),
    document: view.document, frame: view.nodes.get("page"),
    bridge: { apiPost: post }, parseButtonResult, continueRun,
    renderRun: view.renderRun, showUncertain: view.showUncertain,
    confirmAction: confirm, show() {}, reply() {},
  });
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  vm.runInContext(app.slice(app.indexOf("async function runButton("), app.indexOf('window.addEventListener("message", async')), context);
  return context;
}

test("a successful silent run does not republish history, empty arrays and explicit appends do", async () => {
  const history = [{ value: [1] }];
  const responses = [
    { ok: true, output: null, has_new_data: false, data: history },
    { ok: true, output: [], has_new_data: true, data: [...history, { value: [] }] },
    { ok: true, output: null, has_new_data: true, data: [...history, { value: null }] },
    { ok: false, error: "failed", data: history },
    { ok: true, output: "recovered", has_new_data: true, data: [...history, { value: "recovered" }] },
  ];
  const action = actionUnit({ id: "local", buttons: [{ id: "read", label: "刷新" }] }, async () => responses.shift());
  const updates = [], notices = [];
  action.reply = message => updates.push(message.data.at(-1).value);
  action.show = (_, text) => notices.push(text);
  const run = () => action.runButton({ button: "read" });
  assert.equal(await run(), null);
  assert.equal(notices.at(-1), "本次没有新数据");
  assert.deepEqual(updates, []);
  await run();
  await run();
  await assert.rejects(run(), /failed/);
  await run();
  assert.deepEqual(updates, [[], null, "recovered"]);
});

test("1120 read failures allow reuse despite page-supplied write or confirmation flags", async () => {
  let posts = 0;
  const action = actionUnit({ id: "D", buttons: [{ id: "read", write: false }] }, async (_endpoint, body) => {
    assert.equal(body.confirmed, false);
    posts += 1;
    if (posts === 1) throw new Error("read disconnected");
    return { ok: true, output: "read again", data: [] };
  });
  const message = { button: "read", args: {}, write: true, confirmed: true, confirm: true };
  await assert.rejects(action.runButton(message), /read disconnected/);
  assert.equal(action.uncertainActions.size, 0);
  assert.equal(await action.runButton(message), "read again");
  assert.equal(posts, 2);
});

test("1120 lost ordinary writes block only that app action and never resend", async () => {
  let posts = 0, prompts = 0;
  const buttons = [{ id: "write", write: true }, { id: "read", write: false }];
  const action = actionUnit({ id: "D", buttons }, async () => {
    posts += 1;
    if (posts === 1) throw new Error("write disconnected");
    return { ok: true, output: "other action", data: [] };
  }, async () => { prompts += 1; return true; });
  await assert.rejects(action.runButton({ button: "write" }), /状态未知/);
  assert.equal(posts, 1);
  await assert.rejects(action.runButton({ button: "write" }), /状态未知/);
  assert.equal(posts, 1);
  assert.equal(prompts, 1);
  assert.equal(await action.runButton({ button: "read" }), "other action");
  action.app = { id: "other-app", buttons };
  action.instance = "other-app";
  assert.equal(await action.runButton({ button: "write" }), "other action");
  assert.equal(posts, 3);
});

test("a confirmed write with an unreadable JSON receipt cannot be repeated", async () => {
  let calls = 0;
  const action = actionUnit({ id: "app", buttons: [{ id: "send", write: true }] }, async () => {
    calls++;
    return { ok: false, write_uncertain: true, error: "invalid JSON" };
  });
  await assert.rejects(action.runButton({ button: "send" }), /状态未知/);
  await assert.rejects(action.runButton({ button: "send" }), /状态未知/);
  assert.equal(calls, 1);
});

test("1120 workflow metadata comes from the host and startup cannot write", async () => {
  const workflows = { run: { steps: [{ write: true }] } };
  const saved = parseApp("D", {
    app: { buttons: [{ id: "run", write: true }], workflows }, html: "", data: [],
  });
  assert.equal(saved.app.workflows, workflows);
  let posts = 0;
  const action = actionUnit(saved.app, async () => { posts += 1; throw new Error("start disconnected"); });
  await assert.rejects(action.runButton({ button: "run" }), /start disconnected/);
  await assert.rejects(action.runButton({ button: "run" }), /start disconnected/);
  assert.equal(action.uncertainActions.size, 0);
  assert.equal(posts, 2);
});

for (const decision of [false, true]) {
  test(`1120 flow confirmation ${decision} protects only runs that may have written`, async () => {
    let posts = 0, prompts = 0;
    const saved = { id: "D", buttons: [{ id: "run", write: false }, { id: "read", write: false }], workflows: { run: {} } };
    const action = actionUnit(saved, async (_endpoint, body) => {
      posts += 1;
      if (body.button === "read") return { ok: true, output: "unaffected", data: [] };
      if (body.button) return flow({ next: confirmation });
      assert.equal(body.confirm, decision);
      throw new Error("continuation disconnected");
    }, async () => { prompts += 1; return decision; });
    await assert.rejects(action.runButton({ button: "run" }), decision ? /状态未知/ : /continuation disconnected/);
    assert.equal(action.uncertainActions.size, decision ? 1 : 0);
    assert.equal(posts, 2);
    assert.equal(await action.runButton({ button: "read" }), "unaffected");
    if (decision) {
      await assert.rejects(action.runButton({ button: "run" }), /状态未知/);
      assert.equal(posts, 3);
      assert.equal(prompts, 1);
    } else {
      await assert.rejects(action.runButton({ button: "run" }), /continuation disconnected/);
      assert.equal(posts, 5);
      assert.equal(prompts, 2);
    }
  });
}

test("1120 a read continuation before any write does not lock a workflow", async () => {
  let posts = 0;
  const action = actionUnit({ id: "D", buttons: [{ id: "run", write: false }], workflows: { run: {} } }, async (_endpoint, body) => {
    posts += 1;
    if (body.button) return flow({ next: { type: "continue", cursor: "read-cursor" } });
    throw new Error("read disconnected");
  });
  await assert.rejects(action.runButton({ button: "run" }), /read disconnected/);
  await assert.rejects(action.runButton({ button: "run" }), /read disconnected/);
  assert.equal(posts, 4);
  assert.equal(action.uncertainActions.size, 0);
});

test("1120 a flow that already wrote remains protected after a later interruption", async () => {
  let posts = 0;
  const action = actionUnit({ id: "D", buttons: [{ id: "run", write: false }], workflows: { run: {} } }, async () => {
    posts += 1;
    if (posts === 1) return flow({ next: confirmation });
    if (posts === 2) return flow({ status: "success", next: { type: "continue", cursor: "later-read" } });
    throw new Error("later read disconnected");
  });
  await assert.rejects(action.runButton({ button: "run" }), /状态未知/);
  await assert.rejects(action.runButton({ button: "run" }), /状态未知/);
  assert.equal(posts, 3);
});

test("1120 cancelling the original write confirmation sends nothing and allows later use", async () => {
  let decision = false, posts = 0;
  const action = actionUnit({ id: "D", buttons: [{ id: "write", write: true }] }, async () => {
    posts += 1;
    return { ok: true, output: "written", data: [] };
  }, async () => decision);
  await assert.rejects(action.runButton({ button: "write" }), /已取消/);
  assert.equal(posts, 0);
  assert.equal(action.uncertainActions.size, 0);
  decision = true;
  assert.equal(await action.runButton({ button: "write" }), "written");
  assert.equal(posts, 1);
});

test("1120 flow cursor duplicate protection remains after write confirmation", async () => {
  let posts = 0, prompts = 0;
  const action = actionUnit({ id: "D", buttons: [{ id: "run", write: false }], workflows: { run: {} } }, async () => {
    posts += 1;
    return flow({ next: confirmation });
  }, async () => { prompts += 1; return true; });
  await assert.rejects(action.runButton({ button: "run" }), /重复/);
  assert.equal(posts, 2);
  assert.equal(prompts, 1);
  await assert.rejects(action.runButton({ button: "run" }), /状态未知/);
  assert.equal(posts, 2);
});

test("1120 step sort preview preserves array priority, field, direction and safe text", () => {
  const { renderPreview, nodes } = presentation();
  const sort = [{ field: "quote", direction: "asc" }, { field: "<eta>", direction: "desc" }];
  renderPreview({ manifest: { workflows: { run: { steps: [{ alias: "B", app_id: "target", action_id: "query", write: false, sort }] } } } });
  const root = nodes.get("save-preview");
  const text = root.textContent;
  const first = "排序优先级 1 · field: quote · direction: asc";
  const second = "排序优先级 2 · field: <eta> · direction: desc";
  assert.ok(text.includes(first));
  assert.ok(text.includes(second));
  assert.ok(text.indexOf(first) < text.indexOf(second));
  assert.equal(root.all().some((node) => node.tag === "eta"), false);
  assert.deepEqual(sort.map((rule) => rule.field), ["quote", "<eta>"]);
});

test("1124 confirmation body is named and focusable with title and buttons outside", () => {
  const html = readFileSync(new URL("index.html", viewDir), "utf8");
  const match = html.match(/<div([^>]*class="wb-run-confirm"[^>]*)>([\s\S]*?)<\/div>/);
  assert.ok(match);
  assert.match(match[1], /id="confirm-body"/);
  assert.match(match[1], /tabindex="0"/);
  assert.match(match[1], /role="region"/);
  assert.match(match[1], /aria-label="[^"]+"/);
  for (const id of ["confirm-text", "confirm-action", "confirm-args"]) assert.ok(match[2].includes(`id="${id}"`));
  assert.doesNotMatch(match[2], /<h2|<button|tabindex/);
  assert.ok(html.indexOf('id="confirm-title"') < match.index);
  assert.ok(html.indexOf('id="confirm-cancel"') > match.index + match[0].length);
  assert.ok(html.indexOf('id="confirm-ok"') > match.index + match[0].length);
});

test("1124 Tab and Shift Tab cycle body, cancel and confirm in both directions", async () => {
  const { confirmAction, nodes, document } = presentation();
  const previous = nodes.get("save-preview");
  previous.focus();
  const pending = confirmAction("确认？", "预约", { id: "example" });
  const dialog = nodes.get("confirm");
  assert.equal(document.activeElement, nodes.get("confirm-cancel"));
  for (const [shiftKey, expected] of [
    [false, "confirm-ok"], [false, "confirm-body"], [false, "confirm-cancel"],
    [true, "confirm-body"], [true, "confirm-ok"], [true, "confirm-cancel"],
  ]) {
    let prevented = false;
    dialog.onkeydown({ key: "Tab", shiftKey, preventDefault() { prevented = true; } });
    assert.equal(prevented, true);
    assert.equal(document.activeElement, nodes.get(expected));
  }
  nodes.get("confirm-cancel").onclick();
  assert.equal(await pending, false);
  assert.equal(document.activeElement, previous);
});

test("1124 long confirmation retains native scrolling keys and resets scroll on every opening", async () => {
  const { confirmAction, nodes, document } = presentation();
  const body = nodes.get("confirm-body");
  const dialog = nodes.get("confirm");
  const description = "说明".repeat(99);
  const args = { rows: Array.from({ length: 100 }, (_, index) => `example-${index}`), end: "END-OF-PARAMETERS" };
  assert.equal(description.length, 198);
  for (let opening = 0; opening < 2; opening += 1) {
    body.scrollTop = 700;
    body.scrollLeft = 30;
    const pending = confirmAction(description, "实际动作", args);
    assert.equal(body.scrollTop, 0);
    assert.equal(body.scrollLeft, 0);
    assert.equal(nodes.get("confirm-text").textContent, description);
    assert.match(nodes.get("confirm-args").textContent, /END-OF-PARAMETERS/);
    body.focus();
    body.scrollTop = 120;
    for (const key of ["ArrowDown", "ArrowUp", "PageDown", "PageUp", "Home", "End", " ", "Enter"]) {
      let prevented = false;
      dialog.onkeydown({ key, preventDefault() { prevented = true; } });
      assert.equal(prevented, false, `${key} should retain browser behavior`);
      assert.equal(document.activeElement, body);
      assert.equal(body.scrollTop, 120);
    }
    nodes.get("confirm-cancel").onclick();
    assert.equal(await pending, false);
  }
});

test("1124 Escape and repeated confirmation events settle once and restore focus", async () => {
  for (const accept of [false, true]) {
    const { confirmAction, nodes, document } = presentation();
    const previous = nodes.get("save-preview");
    previous.focus();
    const pending = confirmAction("说明", "实际动作", {});
    const dialog = nodes.get("confirm");
    const cancel = nodes.get("confirm-cancel").onclick;
    const confirm = nodes.get("confirm-ok").onclick;
    if (accept) confirm();
    else {
      nodes.get("confirm-body").focus();
      let prevented = false;
      dialog.onkeydown({ key: "Escape", preventDefault() { prevented = true; } });
      assert.equal(prevented, true);
    }
    cancel();
    confirm();
    assert.equal(await pending, accept);
    assert.equal(document.activeElement, previous);
    assert.equal(dialog.onkeydown, null);
    assert.equal(nodes.get("confirm-cancel").onclick, null);
    assert.equal(nodes.get("confirm-ok").onclick, null);
  }
});

// Exercise only the generated sandbox runtime, without loading the host app.
function sandboxRuntime() {
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  const frame = {};
  vm.runInNewContext(app.slice(app.indexOf("function json("), app.indexOf("function reply(")) + '\nrender("", []);', {
    frame, generation: 0, CHANNEL: "haulbot-app",
    crypto: { randomUUID: () => "inner-click-token" },
  });
  const script = frame.srcdoc.match(/<script>([\s\S]*?)<\/script>/)[1];
  const sent = [], frames = [], observers = [], timers = [], navigated = [];
  const documentEvents = new Map(), windowEvents = new Map();
  const domListeners = new WeakMap();
  function eventTarget(node, callbacks = new Map()) {
    const listeners = new Map();
    domListeners.set(node, listeners);
    node.addEventListener = (name, handler, options) => {
      callbacks.set(name, handler);
      const list = listeners.get(name) || [];
      list.push({ handler, capture: options === true || options?.capture === true });
      listeners.set(name, list);
    };
    node.removeEventListener = (name, handler) => {
      listeners.set(name, (listeners.get(name) || []).filter((entry) => entry.handler !== handler));
    };
    return node;
  }
  function fire(node, event, capture) {
    event.currentTarget = node;
    for (const entry of [...(domListeners.get(node).get(event.type) || [])]) {
      if (entry.capture === capture) entry.handler(event);
    }
  }
  const body = eventTarget({}), root = eventTarget({ dataset: {}, style: {
    getPropertyValue(key) { return this[key] || ""; },
    setProperty(key, value) { this[key] = value; },
  } });
  let active = body, focused = true, scriptRemoved = false;
  const document = eventTarget({
    body, documentElement: root,
    currentScript: { remove() { scriptRemoved = true; } },
    get activeElement() { return active; },
    hasFocus: () => focused,
  }, documentEvents);
  const parent = { postMessage: (message) => sent.push(message) };
  const window = eventTarget({}, windowEvents);
  const activation = { isActive: true };
  vm.runInNewContext(script, {
    window, document, parent,
    URL, navigator: { userActivation: activation },
    setTimeout: (handler) => timers.push(handler),
    requestAnimationFrame: (handler) => frames.push(handler),
    MutationObserver: class {
      constructor(handler) { this.handler = handler; observers.push(this); }
      observe() { this.active = true; }
      disconnect() { this.active = false; }
    },
  });
  return {
    window, sent, document, activation, navigated,
    fireWindow(type, fields) { windowEvents.get(type)(fields); },
    initialize() { documentEvents.get("DOMContentLoaded")(); },
    get scriptRemoved() { return scriptRemoved; },
    click(href, fields = {}) {
      const anchor = eventTarget({ getAttribute: () => href, hasAttribute: () => fields.download === true });
      anchor.closest = selector => selector === "a[href]" ? anchor : null;
      const child = eventTarget({ closest: selector => selector === "a[href]" ? anchor : null }), row = eventTarget({ closest: () => null });
      const path = [...(fields.child ? [child] : []), anchor, row, body, root, document, window];
      const event = { type: "click", button: 0, isTrusted: true, ...fields,
        target: path[0], defaultPrevented: fields.defaultPrevented === true, cancelBubble: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this.cancelBubble = true; },
        composedPath: () => path,
      };
      for (const [node, handler] of [[child, fields.onChild], [anchor, fields.onAnchor], [row, fields.onRow]]) {
        if (handler) node.addEventListener(event.type, handler);
      }
      let reachedTarget = true;
      for (const node of [...path].reverse()) {
        fire(node, event, true);
        if (event.cancelBubble && node !== event.target) { reachedTarget = false; break; }
      }
      if (reachedTarget) for (const node of path) {
        fire(node, event, false);
        if (event.cancelBubble) break;
      }
      const destination = anchor.getAttribute("href");
      if (!event.defaultPrevented && destination !== null) navigated.push(destination);
      while (timers.length) timers.shift()();
      return event.defaultPrevented;
    },
    clickAction(actionId, fields = {}) {
      const control = eventTarget(this.button());
      control.getAttribute = name => name === "data-haulbot-action" ? actionId :
        name === "aria-disabled" && fields.ariaDisabled ? "true" : null;
      control.closest = selector => selector === "button[data-haulbot-action]" && actionId !== null ? control :
        selector === "[inert]" && fields.inert ? control : null;
      control.disabled = fields.disabled === true;
      const child = eventTarget({ closest: selector => control.closest(selector) });
      const path = [child, control, body, root, document, window];
      const event = { type: "click", button: 0, isTrusted: true, ...fields,
        target: child, defaultPrevented: false, cancelBubble: false,
        preventDefault() { this.defaultPrevented = true; },
        stopPropagation() { this.cancelBubble = true; },
        composedPath: () => path,
      };
      if (fields.handler) control.addEventListener("click", fields.handler);
      for (const node of [...path].reverse()) fire(node, event, true);
      for (const node of path) {
        fire(node, event, false);
        if (event.cancelBubble) break;
      }
      while (timers.length) timers.shift()();
      return control;
    },
    button() {
      const node = {
        isConnected: true, disabled: false, visible: true, inert: false, calls: 0,
        getClientRects() { return this.visible ? [{}] : []; },
        matches() { return this.disabled; },
        closest() { return this.inert ? {} : null; },
        focus() {
          if (this.disabled || !this.isConnected) return;
          this.calls += 1; active = this;
          documentEvents.get("focusin")({ target: this });
        },
      };
      return node;
    },
    returnToBody() { active = body; },
    pointerOnBody() { documentEvents.get("pointerdown")(); active = body; },
    blur() { focused = false; windowEvents.get("blur")(); },
    mutate() { for (const observer of observers) if (observer.active) observer.handler(); },
    flushFrames() { while (frames.length) frames.shift()(); },
    deliver(type, id, fields = {}, source = parent) {
      windowEvents.get("message")({ source, data: { channel: "haulbot-app", generation: 1, type, id, ...fields } });
    },
  };
}

test("existing page anchors open only from trusted primary, keyboard or middle clicks", () => {
  const runtime = sandboxRuntime();
  assert.equal(runtime.scriptRemoved, true);
  const first = "https://review.example/item?q=%E4%B8%AD%26%2F&next=a%3Db#part%202";
  assert.equal(runtime.sent.length, 0);
  assert.equal(runtime.click(first), true);
  assert.equal(runtime.click("http://review.example/second#details", { type: "auxclick", button: 1 }), true);
  assert.deepEqual(runtime.sent.map((message) => message.href), [first, "http://review.example/second#details"]);
  assert.deepEqual(runtime.sent.map((message) => message.id), [1, 2]);
  assert.equal(runtime.sent[0].token, "inner-click-token");
  for (const href of ["#details", "/inside", "javascript:void(0)", "mailto:a@example.test", "file:///tmp/a", "data:text/html,hi"]) {
    assert.equal(runtime.click(href), false);
  }
  runtime.click(first, { isTrusted: false });
  runtime.click(first, { defaultPrevented: true });
  runtime.click(first, { download: true });
  runtime.click(first, { type: "auxclick", button: 2 });
  assert.equal(runtime.sent.length, 2);
});

test("stopped bubbling at a child, link or table row still opens the trusted link once", () => {
  const href = "https://review.example/item?q=%E4%B8%AD%26%2F#part%202";
  for (const type of ["click", "auxclick"]) for (const stopAt of ["onChild", "onAnchor", "onRow"]) {
    const runtime = sandboxRuntime(), reached = [];
    const fields = { child: true, type, button: type === "click" ? 0 : 1 };
    for (const node of ["onChild", "onAnchor", "onRow"]) fields[node] = (event) => {
      reached.push(node);
      if (node === stopAt) event.stopPropagation();
    };
    assert.equal(runtime.click(href, fields), true);
    assert.equal(reached.at(-1), stopAt);
    assert.equal(runtime.sent.length, 1);
    assert.equal(runtime.sent[0].href, href);
    assert.deepEqual(runtime.navigated, []);
    assert.equal(runtime.click(href, { child: true }), true);
    assert.equal(runtime.sent.length, 2);
  }
});

test("normal link bubbling preserves page handlers and never opens twice", () => {
  const runtime = sandboxRuntime(), reached = [];
  const href = "https://review.example/normal";
  const record = (name) => (event) => { reached.push(name); assert.equal(event.defaultPrevented, false); };
  runtime.click(href, { child: true, onChild: record("child"), onAnchor: record("anchor"), onRow: record("row") });
  assert.deepEqual(reached, ["child", "anchor", "row"]);
  assert.equal(runtime.sent.length, 1);
  assert.deepEqual(runtime.navigated, []);
});

for (const cancel of [true, false]) {
  test(`pre-registered window handlers ${cancel ? "cancel without opening" : "finish before a single open"}`, () => {
    for (const type of ["click", "auxclick"]) {
      const runtime = sandboxRuntime(), href = "https://review.example/window?q=%2F#original";
      let calls = 0;
      runtime.window.addEventListener(type, (event) => {
        assert.equal(event.currentTarget, runtime.window);
        assert.equal(event.defaultPrevented, false);
        assert.equal(runtime.sent.length, cancel ? 0 : calls);
        calls += 1;
        if (cancel) event.preventDefault();
      });
      for (let click = 1; click <= 2; click += 1) {
        assert.equal(runtime.click(href, { child: true, type, button: type === "click" ? 0 : 1 }), true);
        assert.equal(calls, click);
        assert.equal(runtime.sent.length, cancel ? 0 : click);
        assert.deepEqual(runtime.navigated, []);
      }
      if (!cancel) assert.deepEqual(runtime.sent.map((message) => message.href), [href, href]);
    }
  });
}

test("explicit page cancellation and untrusted or inactive stopped clicks never open", () => {
  const href = "https://review.example/cancel";
  for (const stopAt of ["onChild", "onAnchor", "onRow"]) {
    const runtime = sandboxRuntime();
    runtime.click(href, { child: true, [stopAt]: (event) => {
      event.stopPropagation();
      event.preventDefault();
    } });
    assert.equal(runtime.sent.length, 0);
    assert.deepEqual(runtime.navigated, []);
  }
  const runtime = sandboxRuntime();
  runtime.click(href, { child: true, onChild: (event) => event.preventDefault() });
  runtime.click(href, { child: true, onAnchor: (event) => { event.currentTarget.getAttribute = () => null; } });
  runtime.click(href, { child: true, isTrusted: false, onAnchor: (event) => event.stopPropagation() });
  runtime.activation.isActive = false;
  runtime.click(href, { child: true, onRow: (event) => event.stopPropagation() });
  assert.equal(runtime.sent.length, 0);
  assert.deepEqual(runtime.navigated, []);
});

test("the shell rejects stale, foreign, inactive and duplicate link messages", async () => {
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  let receive;
  const sent = [], inner = {}, activation = { isActive: true };
  const context = vm.createContext({
    URL, Number, navigator: { userActivation: activation },
    window: { addEventListener: (_name, callback) => { receive = callback; } },
    parent: { postMessage: (message) => sent.push(message) }, frame: { contentWindow: inner },
    generation: 4, CHANNEL: "haulbot-app", lastLink: 0, linkSequence: 0, linkToken: "inner-click-token",
    app: { id: "saved" }, bridge: { getContext: () => ({ instance: "saved" }) },
  });
  vm.runInContext(app.slice(app.indexOf('window.addEventListener("message", async'), app.indexOf("const selection = document.getElementById")), context);
  const data = { channel: "haulbot-app", generation: 4, token: "inner-click-token", type: "open-link", id: 1, href: "https://review.example/a?x=%2f#ok" };
  const deliver = (fields = {}, overrides = {}) => receive({ source: inner, origin: "null", data: { ...data, ...fields }, ...overrides });
  await deliver({}, { source: {} });
  await deliver({}, { origin: "https://foreign.example" });
  await deliver({ generation: 3 });
  await deliver({ token: "forged" });
  await deliver({ href: "javascript:alert(1)" });
  activation.isActive = false; await deliver(); activation.isActive = true;
  context.app = { id: "old" }; await deliver(); context.app = { id: "saved" };
  assert.equal(sent.length, 0);
  await deliver(); await deliver();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].href, data.href);
  assert.equal(sent[0].instance, "saved");
  assert.equal(sent[0].kind, "workbench:open-link");
});

for (const exit of ["Escape", "cancel", "confirm"]) {
  test(`1126 ${exit} closes once and requests return to the recorded inner trigger`, async () => {
    const view = presentation();
    const previous = view.nodes.get("page");
    previous.focus();
    let returns = 0;
    const pending = view.confirmAction("说明", "动作", {}, (origin) => { assert.equal(origin, previous); returns += 1; origin.focus(); });
    const cancel = view.nodes.get("confirm-cancel").onclick;
    const confirm = view.nodes.get("confirm-ok").onclick;
    if (exit === "Escape") view.nodes.get("confirm").onkeydown({ key: "Escape", preventDefault() {} });
    else if (exit === "cancel") cancel();
    else confirm();
    cancel(); confirm();
    assert.equal(await pending, exit === "confirm");
    assert.equal(returns, 1);
    assert.equal(view.document.activeElement, previous);

    const runtime = sandboxRuntime();
    const trigger = runtime.button();
    trigger.focus();
    const result = runtime.window.haulbot.run("run", {}).catch((error) => error.message);
    runtime.returnToBody();
    runtime.deliver("focus", 1);
    assert.equal(runtime.document.activeElement, trigger);
    runtime.deliver("result", 1, { ok: exit === "confirm", result: "receipt", error: "cancelled" });
    await result;
    runtime.flushFrames();
    assert.equal(runtime.document.activeElement, trigger);
    assert.equal(runtime.sent.length, 1);
    if (exit === "Escape") {
      const reopened = runtime.window.haulbot.run("run", {});
      assert.equal(runtime.sent.at(-1).id, 2);
      runtime.deliver("result", 2, { ok: true, result: "reopened" });
      assert.equal(await reopened, "reopened");
    }
  });
}

test("1126 disabled trigger restores after asynchronous reply handlers reenable it", async () => {
  for (const delayed of [false, true]) {
    const runtime = sandboxRuntime();
    const trigger = runtime.button();
    trigger.focus();
    trigger.disabled = true;
    runtime.returnToBody();
    const pending = runtime.window.haulbot.run("run", {}).finally(() => { if (!delayed) trigger.disabled = false; });
    runtime.deliver("focus", 1);
    assert.equal(runtime.document.activeElement, runtime.document.body);
    runtime.deliver("result", 1, { ok: true, result: "receipt" });
    await pending;
    runtime.flushFrames();
    if (delayed) {
      assert.equal(runtime.document.activeElement, runtime.document.body);
      trigger.disabled = false;
    }
    runtime.mutate(); runtime.flushFrames();
    assert.equal(runtime.document.activeElement, trigger);
    assert.equal(runtime.sent.length, 1);
  }
});

test("1126 removed, hidden or inert trigger never restores or resends", async () => {
  for (const unavailable of ["removed", "hidden", "inert"]) {
    const runtime = sandboxRuntime(), trigger = runtime.button();
    trigger.focus();
    const pending = runtime.window.haulbot.run("run", {});
    runtime.returnToBody();
    if (unavailable === "removed") trigger.isConnected = false;
    if (unavailable === "hidden") trigger.visible = false;
    if (unavailable === "inert") trigger.inert = true;
    runtime.deliver("focus", 1);
    runtime.deliver("result", 1, { ok: true });
    await pending;
    runtime.flushFrames();
    assert.equal(trigger.calls, 1);
    assert.equal(runtime.sent.length, 1);
  }
});

test("1126 late replies do not steal a new focus, background click or departed page", async () => {
  for (const change of ["new-focus", "pointer", "blur"]) {
    const runtime = sandboxRuntime(), trigger = runtime.button(), other = runtime.button();
    trigger.focus();
    const pending = runtime.window.haulbot.run("run", {});
    runtime.returnToBody(); runtime.deliver("focus", 1);
    if (change === "new-focus") other.focus();
    if (change === "pointer") runtime.pointerOnBody();
    if (change === "blur") runtime.blur();
    const expected = runtime.document.activeElement, calls = trigger.calls;
    runtime.deliver("result", 1, { ok: true });
    await pending;
    runtime.flushFrames();
    runtime.deliver("focus", 1);
    assert.equal(runtime.document.activeElement, expected);
    assert.equal(trigger.calls, calls);
  }
});

test("1126 outdated calls, generations and non-parent messages cannot reclaim focus", async () => {
  const runtime = sandboxRuntime(), first = runtime.button(), second = runtime.button();
  first.focus();
  const old = runtime.window.haulbot.run("run", {});
  second.focus();
  const current = runtime.window.haulbot.run("run", {});
  runtime.returnToBody();
  runtime.deliver("focus", 2, {}, {});
  runtime.deliver("focus", 2, { generation: 0 });
  runtime.deliver("focus", 1);
  assert.equal(runtime.document.activeElement, runtime.document.body);
  runtime.deliver("focus", 2);
  assert.equal(runtime.document.activeElement, second);
  runtime.deliver("result", 1, { ok: true });
  await old;
  runtime.deliver("result", 2, { ok: true });
  await current;
  runtime.flushFrames();
  assert.equal(runtime.document.activeElement, second);
  assert.equal(first.calls, 1);
  assert.equal(runtime.sent.length, 2);
});

test("1126 host return callbacks ignore switched pages and preserve new outer focus", async () => {
  let restore;
  const action = actionUnit({ id: "D", buttons: [{ id: "write", write: true }] }, async () => { throw new Error("must not send"); },
    async (_text, _action, _args, callback) => { restore = callback; return false; });
  await assert.rejects(action.runButton({ id: 1, button: "write" }), /已取消/);
  let focused = 0;
  const origin = { focus() { focused += 1; } };
  action.generation = 1;
  restore(origin);
  action.generation = 0; action.instance = "other-app";
  restore(origin);
  assert.equal(focused, 0);
  action.instance = "D";
  const messages = [];
  action.reply = (message) => messages.push(message);
  restore(action.frame);
  assert.deepEqual(JSON.parse(JSON.stringify(messages)), [{ type: "focus", id: 1 }]);
  const view = presentation();
  view.nodes.get("page").focus();
  let returns = 0;
  const pending = view.confirmAction("说明", "动作", {}, () => { returns += 1; });
  const other = view.nodes.get("save-preview");
  other.focus();
  view.nodes.get("confirm-cancel").onclick();
  assert.equal(await pending, false);
  assert.equal(returns, 0);
  assert.equal(view.document.activeElement, other);
});

test("legacy inline and stylesheet neutrals use theme tokens without changing layout or accent colors", () => {
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  const style = props => ({
    ...props, getPropertyValue(key) { return this[key] || ""; },
    setProperty(key, value) { this[key] = value; }, getPropertyPriority() { return ""; },
  });
  const card = style({ "background-color": "var(--card)", width: "240px", color: "rgb(34, 34, 34)" });
  const field = style({ "border-left-color": "rgb(219, 220, 222)", color: "rgb(0, 120, 240)" });
  const heading = style({ color: "var(--ink)" });
  const caption = style({ color: "var(--muted)" });
  const warning = style({ color: "var(--danger)" });
  const root = {
    nodeType: 1, dataset: {}, style: style({}), hasAttribute: () => false,
    querySelectorAll: () => [{ style: card }, { style: caption },
      { tagName: "STYLE", sheet: { cssRules: [field, heading, warning].map(style => ({ style })) } }],
  };
  vm.runInNewContext(app.slice(app.indexOf("function installTheme("), app.indexOf("function hostTheme(")) +
    "\ninstallTheme({dark:true, colors:{}});", {
    document: { documentElement: root, addEventListener: (_, callback) => callback() },
    getComputedStyle: () => style({ "--card": "#fff", "--ink": "#1f2937", "--muted": "#777", "--danger": "#dc2626" }),
    MutationObserver: class { observe() {} },
  });
  assert.equal(card["background-color"], "var(--astrbot-color-surface)");
  assert.equal(card.color, "var(--astrbot-color-text)");
  assert.equal(card.width, "240px");
  assert.equal(field["border-left-color"], "var(--astrbot-color-border)");
  assert.equal(field.color, "rgb(0, 120, 240)");
  assert.equal(heading.color, "var(--astrbot-color-text)");
  assert.equal(caption.color, "var(--astrbot-color-text-secondary)");
  assert.equal(warning.color, "var(--danger)");
});

test("theme changes preserve page data and ignore messages from other windows", () => {
  const runtime = sandboxRuntime();
  const root = runtime.document.documentElement;
  const data = runtime.window.haulbot.data;
  const theme = { dark: true, colors: { background: "#1a1a1a", surface: "#242424" } };
  runtime.deliver("theme", 0, { theme }, {});
  assert.equal(root.dataset.theme, "light");
  runtime.deliver("theme", 0, { theme });
  assert.equal(root.style.colorScheme, "dark");
  assert.equal(root.style["--astrbot-color-surface"], "#242424");
  runtime.deliver("theme", 0, { theme: { dark: false, colors: { background: "#ffffff" } } });
  assert.equal(root.style["--astrbot-color-background"], "#ffffff");
  assert.equal(runtime.window.haulbot.data, data);
});


async function workbenchShell(context, initial = {}, onPost) {
  const { nodes } = presentation();
  nodes.set("notice", new Node());
  const page = nodes.get("page"), renders = [], api = [], actions = [], queries = [];
  let subscribe, receive, stream, params;
  const listeners = [];
  const timers = [];
  const sync = async next => {
    context = next;
    await Promise.all(listeners.map(listener => listener(context)));
  };
  page.addEventListener = () => {};
  page.contentWindow = { postMessage() {} };
  Object.defineProperty(page, "srcdoc", { set(value) { renders.push(value); } });
  const bridge = {
    ready: async () => context, getContext: () => context,
    t: key => translations[context.locale || "zh-CN"][key.split(".").at(-1)],
    onContext(callback) { listeners.push(callback); callback(context); },
    view: {
      subscribe(callback) { subscribe = callback; callback(initial); },
      action(...args) { actions.push(args); throw Error("Preview must not send actions"); },
    },
    async apiGet(path, query) { api.push(path); queries.push(query); return initial; },
    async apiPost(...args) { api.push(args); if (onPost) return onPost(...args); throw Error("Unexpected business call"); },
    async subscribeSSE(path, callbacks, query) { stream = callbacks; params = query; return {}; },
    async unsubscribeSSE() {},
  };
  const source = readFileSync(new URL("app.js", viewDir), "utf8").replace(/^import[^\n]+\n/, "");
  await vm.runInNewContext(`(async () => { ${source} })()`, {
    window: { AstrBotPluginView: bridge, addEventListener(type, handler) { if (type === "message") receive = handler; } },
    parent: { postMessage: message => actions.push(message) },
    document: {
      getElementById: id => nodes.get(id),
      createElement: tag => new Node(tag),
      documentElement: { dataset: { theme: "light" }, style: { getPropertyValue: () => "" } },
    },
    crypto: { randomUUID: () => "test-token" },
    setTimeout(callback) { return timers.push(callback); },
    clearTimeout(id) { timers[id - 1] = null; },
    parseApp, parseButtonResult, continueRun,
  });
  await Promise.resolve();
  return {
    nodes, renders, api, actions, queries, sync, bridge, timers, publish: snapshot => subscribe(snapshot),
    message: (data, source = page.contentWindow) => receive({ source, data }),
    event: parsed => stream.onMessage({ parsed }), get params() { return params; },
  };
}

test("the sandbox reports exceptions, rejected promises and failed data renders without their stacks", async () => {
  const runtime = sandboxRuntime();
  runtime.fireWindow("error", { message: "SyntaxError", lineno: 10, colno: 6 });
  runtime.fireWindow("unhandledrejection", { reason: new Error("async failure") });
  runtime.window.haulbot.onData(() => { throw Error("bad field"); });
  runtime.initialize();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(runtime.sent.map(item => item.kind), ["error", "unhandledrejection", "onData"]);
  assert.ok(runtime.sent.every(item => item.type === "page-error" && item.generation === 1 && !item.stack));
  assert.equal(runtime.sent[0].line, 10);
  assert.equal(runtime.sent[2].message, "bad field");
});

test("page errors use HTML coordinates, stay on the current render and clear on reload", async () => {
  const context = { sessionId: "chat", instance: "id" };
  const shell = await workbenchShell(context, { app: { buttons: [] }, page_id: "current", html: "FIRST_LINE" }, () => ({}));
  const line = shell.renders[0].split("FIRST_LINE")[0].split("\n").length;
  const error = {
    channel: "haulbot-app", type: "page-error", generation: 1, kind: "error",
    line, column: 9, message: "SyntaxError: invalid\nsecret trace",
  };
  await shell.message(error, {});
  await shell.message({ ...error, generation: 0 });
  assert.equal(shell.api.length, 1);
  await shell.message(error);
  shell.nodes.get("notice").textContent = "已完成";
  await shell.message(error);
  assert.equal(shell.api.length, 2);
  assert.equal(shell.api[1][0], "apps/id/page-error");
  assert.deepEqual({ ...shell.api[1][1] }, {
    session_id: "chat", page_id: "current", kind: "error", message: "SyntaxError: invalid", line: 1, column: 9,
  });
  assert.match(shell.nodes.get("notice").textContent, /第 1 行.*SyntaxError/);
  assert.equal(shell.nodes.get("save-state").textContent, "已保存");
  for (const locale of Object.keys(translations)) {
    await shell.sync({ ...context, locale });
    assert.deepEqual(Object.keys(translations[locale]), Object.keys(translations["zh-CN"]));
    assert.ok(shell.nodes.get("notice").textContent.includes(translations[locale].pageError));
    assert.equal(shell.nodes.get("save-state").textContent, translations[locale].saved);
  }
  assert.equal(shell.renders.length, 1);
  await shell.sync({ ...context, workbenchChange: { app_id: "id", change_id: "new", ok: true, saved: true } });
  assert.equal(shell.nodes.get("notice").textContent, "");
  await shell.message(error);
  assert.equal(shell.api.length, 3);
});

test("only consecutive page errors are combined and the latest one reaches the agent in order", async () => {
  const error = { channel: "haulbot-app", type: "page-error", kind: "onData", generation: 1 };
  const shell = await workbenchShell({ instance: "id", sessionId: "chat" }, {
    app: { buttons: [] }, html: "Ready", page_id: "current",
  }, () => ({ accepted: true }));
  for (const message of ["A", "A", "B", "A", "C", "D", "E", "F"]) {
    await shell.message({ ...error, message });
  }
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(shell.api.slice(1).map(([, body]) => body.message), ["A", "B", "A", "C", "D", "E", "F"]);
  assert.match(shell.nodes.get("notice").textContent, / F$/);
  const unbound = await workbenchShell({ instance: "id" }, { app: { buttons: [] }, html: "Ready" });
  await unbound.message({ ...error, message: "disconnected" });
  assert.match(unbound.nodes.get("notice").textContent, /disconnected.*未能.*Agent/);
  assert.equal(unbound.api.length, 1);
});

test("the shell redacts quoted credentials and warns when the report cannot reach the agent", async () => {
  const shell = await workbenchShell({ instance: "id", sessionId: "chat" }, {
    app: { buttons: [] }, html: "Ready", page_id: "current",
  }, () => { throw Error("internal detail"); });
  for (const key of ["token", "cookie", "api_key", "password", "authorization"]) {
    await shell.message({ channel: "haulbot-app", type: "page-error", kind: "error", generation: 1,
      message: key + " failed '/home/fixture-value/path' " + JSON.stringify({ [key]: "fixture-value" }) });
    await new Promise(resolve => setImmediate(resolve));
    const notice = shell.nodes.get("notice").textContent;
    assert.doesNotMatch(notice, /fixture-value|internal detail/);
    assert.match(notice, /未能.*Agent/);
    assert.doesNotMatch(shell.api.at(-1)[1].message, /fixture-value/);
  }
});

test("a written app reloads the saved buttons when a subsequent schedule update fails", async () => {
  const context = { instance: "id", sessionId: "chat",
    workbenchChange: { app_id: "id", change_id: "first", current: true, draft_id: "draft" } };
  const data = { app: { buttons: [] }, html: "OLD", draft: true };
  const shell = await workbenchShell(context, data);
  data.html = "SAVED";
  data.app.buttons = [{ id: "new", label: "new" }];
  data.draft = false;
  shell.event({ type: "tool_error", operation: "save", saved: true, error: "schedule failed" });
  await new Promise(resolve => setImmediate(resolve));
  assert.match(shell.renders.at(-1), /SAVED/);
  assert.equal(shell.nodes.get("execute").hidden, false);
  assert.equal(shell.nodes.get("save-state").textContent, "已保存");
  assert.equal(shell.nodes.get("notice").textContent, "schedule failed");
});

test("tool errors update the open workbench status without executing actions or altering drafts", async () => {
  const shell = await workbenchShell({ instance: "id", sessionId: "chat" }, { app: { buttons: [] }, html: "<p>Ready</p>" });
  assert.equal(shell.params.session_id, "chat");
  shell.event({ type: "tool_error", operation: "run", error: "run failed" });
  assert.equal(shell.nodes.get("notice").textContent, "run failed");
  assert.equal(shell.nodes.get("save-state").textContent, "已保存");
  shell.event({ type: "tool_error", operation: "save", saved: false, error: "missing script" });
  assert.equal(shell.nodes.get("notice").textContent, "missing script");
  assert.equal(shell.nodes.get("save-state").textContent, "保存失败");
  assert.equal(shell.renders.length, 1);
  assert.equal(shell.api.length, 1);
});

test("preview subscription replaces the same page HTML without trial, save or business actions", async () => {
  const first = { revision: 1, data: { title: "First", html: "<p>Actual query result A</p>" } };
  const shell = await workbenchShell({ view: { id: "preview", ...first } }, first);
  assert.equal(shell.renders.length, 1);
  assert.match(shell.renders[0], /Actual query result A/);
  shell.publish({ revision: 2, data: { title: "Latest", html: "<table><tr><td>Actual query result A</td></tr></table>" } });
  assert.equal(shell.renders.length, 2);
  assert.match(shell.renders[1], /<table><tr><td>Actual query result A/);
  assert.equal(shell.nodes.get("save-preview").hidden, true);
  assert.deepEqual(shell.nodes.get("save-preview").children, []);
  assert.deepEqual(shell.api, []);
  assert.deepEqual(shell.actions, []);
  assert.doesNotMatch(shell.renders[1], /page-trial|onTrial|trial-input/);
});

test("saved apps reopen through the original API and keep actual stored records", async () => {
  const stored = {
    app: { id: "saved-app", buttons: [] },
    html: '<div id="result">Stored page</div>',
    data: [{ date: "2026-12-21", at: "2026-12-21T10:00:00", value: { count: 8 } }],
  };
  const shell = await workbenchShell({ instance: "saved-app" }, stored);
  assert.deepEqual(shell.api, ["apps/saved-app"]);
  assert.equal(shell.renders.length, 1);
  assert.match(shell.renders[0], /Stored page/);
  assert.match(shell.renders[0], /"value":\{"count":8\}/);
  assert.deepEqual(shell.actions, []);
});

test("the card saves once and a failed refresh can rerun without a second save", async () => {
  let calls = 0;
  const shell = await workbenchShell({ instance: "id", sessionId: "chat-a", workbenchChange: {
    app_id: "id", current: true, change_id: "first", draft_id: "draft-a",
  } }, {
    app: { buttons: [{ id: "read", label: "Refresh", write: false }] },
    html: "<p>Current</p>", draft: true, data: { app_id: "id", current: true },
  }, path => {
    if (path.endsWith("/save")) return { saved: true };
    return ++calls === 1 ? { ok: false, error: "lookup failed" } : { ok: true, output: [], data: [] };
  });
  shell.nodes.get("action").value = "read";
  assert.deepEqual({ ...shell.queries[0] }, { session_id: "chat-a", draft_id: "draft-a" });
  await shell.nodes.get("save").onclick();
  assert.deepEqual(shell.api[1][1], shell.queries[0]);
  assert.equal(shell.actions[0].kind, "workbench:saved");
  await shell.nodes.get("execute").onclick();
  assert.equal(shell.nodes.get("notice").textContent, "lookup failed");
  assert.equal(shell.api[2][1].draft_id, undefined);
  assert.equal(shell.nodes.get("save-state").textContent, "已保存");
  await shell.nodes.get("execute").onclick();
  assert.equal(shell.nodes.get("notice").textContent, "Refresh已完成");
  assert.deepEqual(shell.api.map(item => typeof item === "string" ? item : item[0]),
    ["apps/id/current", "apps/id/save", "apps/id/actions", "apps/id/actions"]);
});

test("a rejected draft and an unchanged save never notify the host of a save", async () => {
  for (const draft of [true, false]) {
    const shell = await workbenchShell({ instance: "id", sessionId: "A", workbenchChange: {
      app_id: "id", current: draft, change_id: "first", draft_id: "stale",
    } }, { app: { buttons: [] }, html: "<p>Local</p>", draft }, () => {
      if (draft) throw new Error("当前草稿已失效，未保存。");
      return { saved: false, unchanged: true };
    });
    await shell.nodes.get("save").onclick();
    assert.equal(shell.nodes.get("save-state").textContent, draft ? "当前草稿已失效，未保存。" : "没有需要保存的改动");
    assert.deepEqual(shell.actions, []);
  }
});

test("manual save keeps post-save errors visible and drops the consumed draft", async () => {
  const shell = await workbenchShell({ instance: "id", sessionId: "chat", workbenchChange: {
    app_id: "id", current: true, change_id: "new", draft_id: "draft",
  } }, { app: { buttons: [] }, html: "local", draft: true }, () => ({ saved: true, error: "schedule failed" }));
  await shell.nodes.get("save").onclick();
  assert.equal(shell.nodes.get("save-state").textContent, "已保存");
  assert.equal(shell.nodes.get("notice").textContent, "schedule failed");
  assert.equal(shell.params.draft_id, undefined);
  assert.equal(shell.actions[0].kind, "workbench:saved");
});

test("losing the event stream after saving must reconnect without changing the save result", async () => {
  const shell = await workbenchShell({ instance: "id", sessionId: "chat", workbenchChange: {
    app_id: "id", current: true, change_id: "new", draft_id: "draft",
  } }, { app: { buttons: [] }, html: "local", draft: true }, () => ({ saved: true, error: "schedule failed" }));
  shell.bridge.subscribeSSE = async () => { throw Error("stream unavailable"); };
  await shell.nodes.get("save").onclick();
  assert.equal(shell.nodes.get("save-state").textContent, "已保存");
  assert.equal(shell.nodes.get("notice").textContent, "schedule failed");
  assert.equal(shell.actions[0].kind, "workbench:saved");
  assert.equal(shell.timers.length, 1);
});

test("an old reconnect timer cannot block retries on the next render", async () => {
  const shell = await workbenchShell({ instance: "first", sessionId: "chat" }, {
    app: { buttons: [] }, html: "local",
  });
  const attempts = [];
  shell.bridge.subscribeSSE = async path => {
    attempts.push(path);
    if (attempts.length < 3) throw Error("offline");
    return {};
  };
  await shell.sync({ instance: "second", sessionId: "chat" });
  await shell.sync({ instance: "third", sessionId: "chat" });
  for (const timer of shell.timers.slice()) timer?.();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(attempts, ["apps/second/events", "apps/third/events", "apps/third/events"]);
});

test("the same app in another chat runs without the previous draft", async () => {
  const shell = await workbenchShell({ instance: "id", sessionId: "A", workbenchChange: {
    app_id: "id", current: true, change_id: "first", draft_id: "abc",
  } }, { app: { buttons: [{ id: "read", write: false }] }, html: "<p>Draft</p>", draft: true },
  () => ({ ok: true, output: [], data: [] }));
  shell.nodes.get("action").value = "read";
  await shell.nodes.get("execute").onclick();
  assert.equal(shell.api[1][1].draft_id, "abc");
  assert.equal(shell.api[1][1].session_id, "A");
  await shell.sync({ instance: "id", sessionId: "B" });
  assert.equal(shell.api[2], "apps/id");
  await shell.nodes.get("execute").onclick();
  assert.equal(shell.api[3][1].draft_id, undefined);
});

test("only matching live changes load the working copy, reopening uses the saved app", async () => {
  const shell = await workbenchShell({ instance: "id" }, { app: { buttons: [] }, html: "<p>Page</p>" });
  const changed = { instance: "id", workbenchChange: { app_id: "id", current: true, change_id: "new" } };
  await shell.sync(changed);
  await shell.sync(changed);
  await shell.sync({ instance: "id", workbenchChange: { ...changed.workbenchChange, change_id:"next" } });
  await shell.sync({ instance: "id" });
  await shell.sync({ instance: "id", workbenchChange: { ...changed.workbenchChange, app_id:"other" } });
  assert.deepEqual(shell.api, ["apps/id", "apps/id/current", "apps/id/current", "apps/id"]);
});

test("saved data subscriptions receive initial records and late subscribers receive current data", async () => {
  const runtime = sandboxRuntime();
  const { haulbot } = runtime.window;
  const received = [];
  const callback = data => received.push(data);
  haulbot.onData(callback);
  haulbot.onData(callback);
  assert.equal(received.length, 0);
  runtime.initialize();
  await Promise.resolve();
  assert.equal(received.length, 1);
  assert.equal(received[0], haulbot.data);
  const latest = [{ value: { count: 9 } }];
  runtime.deliver("data", 0, { data: latest });
  await Promise.resolve();
  assert.equal(received.length, 2);
  const late = [];
  haulbot.onData(data => late.push(data));
  await Promise.resolve();
  assert.equal(late.length, 1);
  assert.equal(late[0], latest);
  assert.equal(runtime.sent.length, 0);
});

test("unknown execution labels the last receipt before counts and separates the remaining uncertainty", () => {
  const { renderRun, showUncertain, nodes } = presentation();
  renderRun(flow({ summary: { success: 1, skipped: 0, pending: 0 } }));
  showUncertain(new Error("connection lost"));
  const root = nodes.get("run");
  const counts = root.querySelector(".wb-run-counts");
  assert.match(counts.textContent, /^截至最后回执 成功 1 · 跳过 0 · 待处理 0/);
  assert.equal(counts.querySelector(".wb-run-uncertain").textContent, "后续执行状态未知，待核对");
  assert.match(root.textContent, /请勿重试/);
  assert.equal(root.querySelector("button"), null);
});


test("declared action clicks use the explicit manifest ID once and deliver output plus records", async () => {
  const runtime = sandboxRuntime();
  runtime.initialize();
  const seen = [], value = { textContent: "Initial authorized snapshot" };
  runtime.window.haulbot.onData(records => {
    seen.push(records);
    if (records.length) value.textContent = String(records.at(-1).value.total);
  });
  await Promise.resolve();
  assert.equal(value.textContent, "Initial authorized snapshot");
  runtime.clickAction("read", { handler: event => event.stopPropagation() });
  assert.equal(runtime.sent.length, 1);
  const message = runtime.sent[0];
  assert.equal(message.type, "run");
  assert.equal(message.button, "read");
  const records = [{ date: "2026-12-21", value: { total: 7 } }];
  const posts = [];
  const action = actionUnit({ id: "saved", buttons: [{ id: "read", write: false }] }, async (path, body) => {
    posts.push({ path, body });
    return { ok: true, output: { total: 7 }, data: records };
  });
  action.reply = message => runtime.deliver(message.type, message.id, message);
  const output = await action.runButton(message);
  runtime.deliver("result", message.id, { ok: true, result: output });
  await Promise.resolve();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].path, "apps/saved/actions");
  assert.equal(posts[0].body.button, "read");
  assert.equal(seen.at(-1), records);
  assert.equal(value.textContent, "7");
  assert.deepEqual(output, { total: 7 });
});

for (const fields of [{ isTrusted: false }, { disabled: true }, { ariaDisabled: true }, { inert: true },
  { handler: event => event.preventDefault() }]) {
  test(`declared action default respects cancelled or unavailable controls ${JSON.stringify(fields)}`, () => {
    const runtime = sandboxRuntime();
    runtime.clickAction("read", fields);
    assert.equal(runtime.sent.length, 0);
  });
}

test("plain unbound buttons never infer an action from their displayed text", () => {
  const runtime = sandboxRuntime();
  runtime.clickAction(null, { innerText: "Read" });
  assert.equal(runtime.sent.length, 0);
});

test("an explicit page handler is not repeated by the declarative default", async () => {
  const runtime = sandboxRuntime();
  let pending;
  runtime.clickAction("read", { handler() { pending = runtime.window.haulbot.run("read", { filter: "current" }); } });
  assert.equal(runtime.sent.length, 1);
  assert.equal(runtime.sent[0].args.filter, "current");
  runtime.deliver("result", runtime.sent[0].id, { ok: true, result: { total: 3 } });
  assert.deepEqual(await pending, { total: 3 });
});

test("unregistered declared actions never POST and write actions retain one host confirmation", async () => {
  let posts = 0, confirmations = 0;
  const action = actionUnit({ id: "saved", buttons: [{ id: "write", label: "Write", write: true, confirm: "Confirm" }] },
    async () => { posts += 1; return { ok: true, output: { receipt: "one" }, data: [] }; },
    async () => { confirmations += 1; return false; });
  await assert.rejects(action.runButton({ button: "missing" }), /清单/);
  await assert.rejects(action.runButton({ button: "write" }), /取消/);
  assert.equal(posts, 0);
  assert.equal(confirmations, 1);
  action.confirmAction = async () => { confirmations += 1; return true; };
  assert.deepEqual(await action.runButton({ button: "write" }), { receipt: "one" });
  assert.equal(posts, 1);
  assert.equal(confirmations, 2);
});

test("an asynchronous custom handler cancels the default before awaiting", async () => {
  const runtime = sandboxRuntime();
  let pending;
  runtime.clickAction("read", { handler(event) {
    event.preventDefault();
    pending = Promise.resolve().then(() => runtime.window.haulbot.run("read", { filter: "delayed" }));
  } });
  await Promise.resolve();
  assert.equal(runtime.sent.length, 1);
  assert.equal(runtime.sent[0].args.filter, "delayed");
  runtime.deliver("result", runtime.sent[0].id, { ok: true, result: { count: 2 } });
  assert.deepEqual(await pending, { count: 2 });
});
