import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const viewDir = new URL("../../astrbot/builtin_stars/haulbot_workbench/views/app/", import.meta.url);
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

test("the view shell uses the shared parsers for both bridge calls", () => {
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  assert.match(app, /parseApp\(appId, await bridge\.apiGet/);
  assert.match(app, /parseButtonResult\(\s*await post/);
  assert.doesNotMatch(app, /response\?\.data \?\? response/);
  assert.match(app, /return result\.output/);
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
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this.text = ""; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((node) => node.textContent).join(" "); }
  set innerHTML(_value) { throw new Error("Unsafe HTML rendering"); }
  get lastElementChild() { return this.children.at(-1); }
  querySelector(selector) { return this.all().find((node) => selector.startsWith(".") ? node.className.split(" ").includes(selector.slice(1)) : node.tag === selector) || null; }
  all() { return this.children.flatMap((node) => [node, ...node.all()]); }
  contains(node) { return this === node || this.all().includes(node); }
}

function presentation() {
  const nodes = new Map(["page", "run", "save-preview", "confirm", "confirm-body", "confirm-text", "confirm-action", "confirm-args", "confirm-ok", "confirm-cancel"].map((id) => [id, new Node()]));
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
  return { ...context, nodes, context };
}

function draftView() {
  const { context, nodes } = presentation();
  const calls = [], renders = [], replies = [];
  const data = {
    html: "<p>筛选</p>", draft_id: "private", manifest: { buttons: [{ id: "book", write: true }] },
    trial: { mode: "sample", ok: true, status: "passed",
      goals: [{ goal: "核对提交参数", button: "book", required: true, method: "sample", status: "passed" }],
      buttons: [{ button: "book", args: { warehouse: "A" }, ok: true, output: "模拟预约" }],
      steps: [{ button: "book", ok: true }],
      data: [{ value: { orders: 24, warehouse: "A" } }] },
  };
  Object.assign(context, {
    preview: null, pageCheck: null, saving: false, busy: false, saveAttempted: false,
    setTimeout() {}, clearTimeout() {},
    frame: nodes.get("page"), render: (...args) => renders.push(args), hostTheme: () => ({}),
    reply: message => replies.push(message), show: (_, text) => { context.notice = text; },
    bridge: { view: { action: async (action, input) => {
      calls.push([action, input]);
      const update = action === "page_trial" ? { page_trial: { ok: input.ok, error: input.error } }
        : action === "sync" ? {} : action === "save" ? { saved: { id: "app", name: "订单" } }
        : { last_action: { button: input.button, ok: true, output: "模拟预约", data: [{ value: 25 }] } };
      context.displayDraft({ revision: context.preview.revision + 1, data: { ...context.preview.data, ...update } });
    } } },
  });
  return { context, data, calls, renders, replies, root: nodes.get("save-preview") };
}

test("sample data and simulated writes stay in the draft until a trusted single save", async () => {
  const { context, data, calls, renders, replies, root } = draftView();
  context.displayDraft({ revision: 1, data });
  assert.deepEqual(renders[0][1], data.trial.data);
  assert.doesNotMatch(JSON.stringify(renders), /private/);
  assert.equal(root.querySelector("button"), null);
  await context.reportPage(true, "");
  assert.match(context.notice, /样例验证/);
  assert.doesNotMatch(root.textContent + context.notice, /实测|均为模拟/);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.shift())), ["page_trial", { draft_id: "private", ok: true, error: "" }]);
  await assert.rejects(context.simulate({ button: "save" }), /清单/);
  assert.equal(calls.length, 0);
  const args = { warehouse: "A" };
  assert.equal(await context.simulate({ button: "book", args }), "模拟预约");
  assert.equal(renders.length, 1);
  assert.equal(replies[0].data[0].value, 25);
  const save = root.querySelector("button");
  await save.onclick({ isTrusted: false });
  assert.equal(calls.length, 1);
  await Promise.all([save.onclick({ isTrusted: true }), save.onclick({ isTrusted: true })]);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    ["simulate", { button: "book", args }], ["save", { confirmed: true }],
  ]);
  assert.match(context.notice, /已保存/);
  assert.equal(root.querySelector("button"), null);
});

test("a saved draft keeps its current page result when reopened from history", async () => {
  const current = draftView();
  current.context.displayDraft({ revision: 1, data: current.data });
  await current.context.reportPage(true, "");
  const heading = "脚本目标通过 · 页面通过";
  assert.equal(current.root.querySelector("h2").textContent, heading);
  await current.root.querySelector("button").onclick({ isTrusted: true });
  assert.equal(current.root.querySelector("h2").textContent, heading);

  const reopened = draftView();
  reopened.context.displayDraft(structuredClone(current.context.preview));
  assert.equal(reopened.context.notice, current.context.notice);
  assert.match(reopened.context.notice, /已保存到自定义工作台/);
  assert.equal(reopened.root.querySelector("h2").textContent, heading);
  assert.equal(reopened.context.pageCheck, null);
  assert.equal(reopened.context.readyToSave(reopened.context.preview.data), false);
  assert.equal(reopened.root.querySelector("button"), null);
  assert.equal(reopened.renders[0][3], null);
  assert.equal(reopened.calls.length, 0);
});

test("history uses the current page receipt independently of saved state and save readiness", () => {
  for (const saved of [false, { id: "app", name: "订单" }]) {
    for (const [page, status] of [[{ ok: true }, "通过"], [{ ok: false, error: "missing row" }, "失败"], [null, "未验证"]]) {
      const { context, data, root, calls } = draftView();
      data.saved = saved;
      data.page_trial = page;
      context.displayDraft({ revision: 4, data });
      assert.equal(root.querySelector("h2").textContent, "脚本目标通过 · 页面" + status);
      if (page?.ok === false) assert.equal(context.notice, "missing row");
      else if (saved) assert.match(context.notice, /已保存到自定义工作台/);
      else assert.equal(context.notice, page?.ok ? "样例验证 · 页面核对通过" : "正在检查草稿页面…");
      assert.equal(context.readyToSave(data), false);
      assert.equal(root.querySelector("button"), null);
      assert.equal(calls.length, 0);
    }
  }
});

test("local page failure or uncertainty overrides a successful server receipt", () => {
  for (const [check, status] of [[{ ok: false, error: "late error" }, "失败"], [{ ok: true, unknown: true }, "未验证"]]) {
    const { context, data, root } = draftView();
    data.page_trial = { ok: true };
    const snapshot = { revision: 2, data };
    context.displayDraft(snapshot);
    context.pageCheck = check;
    context.displayDraft(snapshot);
    assert.equal(root.querySelector("h2").textContent, "脚本目标通过 · 页面" + status);
    assert.equal(context.readyToSave(data), false);
    assert.equal(root.querySelector("button"), null);
  }
});

test("an old page result and its late completion cannot verify a revised draft", async () => {
  for (const change of [{ draft_id: "revised" }, { html: "<p>新版筛选</p>" }]) {
    const { context, data, root } = draftView();
    context.displayDraft({ revision: 1, data });
    let release;
    context.bridge.view.action = () => new Promise(resolve => { release = resolve; });
    const oldReport = context.reportPage(true, "");
    const oldCheck = context.pageCheck;
    const revised = { ...data, ...change, page_trial: null };
    context.displayDraft({ revision: 2, data: revised });
    release();
    await oldReport;
    assert.notEqual(context.pageCheck, oldCheck);
    assert.equal(context.pageCheck.ok, undefined);
    assert.equal(context.preview.data, revised);
    assert.equal(root.querySelector("h2").textContent, "脚本目标通过 · 页面未验证");
    assert.equal(context.readyToSave(revised), false);
    assert.equal(root.querySelector("button"), null);
  }
});

test("mixed goals show individual evidence, keeping optional checks out of mandatory page actions", async () => {
  const { context, data, root, renders } = draftView();
  data.trial.mode = "mixed";
  data.manifest.buttons.push({ id: "notify" });
  data.trial.goals.push(
    { goal: "读取", button: "book", required: true, method: "live", status: "passed" },
    { goal: "校验", button: "book", required: true, method: "dry_run", status: "passed" },
    { goal: "通知", button: "notify", required: false, method: "live", status: "unverified", reason: "缺少授权" },
  );
  data.trial.steps.push({ button: "notify", ok: false });
  context.displayDraft({ revision: 1, data });
  assert.deepEqual([...renders[0][3].buttons], ["book"]);
  assert.match(root.textContent, /样例验证 · 通过/);
  assert.match(root.textContent, /实测 · 通过/);
  assert.match(root.textContent, /官方试运行 · 通过/);
  assert.match(root.textContent, /未验证 · 缺少授权/);
  for (const handled of [false, true]) {
    const runtime = sandboxRuntime(data.trial.data, renders[0][3]);
    const { haulbot } = runtime.window;
    runtime.document.body.innerText = "Preview";
    haulbot.onTrial(async () => {
      await haulbot.run("book", { warehouse: "A" });
      const notification = haulbot.run("notify", {});
      if (!handled) return notification;
      await assert.rejects(notification, /未验证.*notify/);
    });
    await runtime.initialize();
    assert.equal(runtime.sent.length, 1);
    const [report] = runtime.sent;
    assert.equal(report.type, "page-trial");
    assert.equal(report.ok, handled);
    if (handled) await context.reportPage(report.ok, report.error);
    else assert.match(report.error, /未验证.*notify/);
  }
  assert.equal(root.querySelector("button").textContent, "确认保存");
});

test("caught missing receipts still block required and undeclared buttons", async () => {
  for (const button of ["book", "unknown"]) {
    const { context, data, renders } = draftView();
    data.trial.goals.push({ button, required: false, method: "live", status: "unverified" });
    data.trial.buttons = [];
    context.displayDraft({ revision: 1, data });
    const runtime = sandboxRuntime([], renders[0][3]);
    runtime.document.body.innerText = "Preview";
    runtime.window.haulbot.onTrial(() => runtime.window.haulbot.run(button, {}).catch(() => {}));
    await runtime.initialize();
    assert.equal(runtime.sent[0].ok, false);
    assert.equal(runtime.sent[0].error, "缺少按钮试跑结果：" + button);
  }
});

test("required failures and unverified goals block save even with a successful sample and old page receipt", async () => {
  for (const status of ["failed", "unverified"]) {
    const { context, data, root, calls } = draftView();
    data.trial.goals.push({ goal: "检查回执", required: true, button: "book", method: "live", status, reason: "缺少回执" });
    data.page_trial = { ok: true };
    context.displayDraft({ revision: 1, data });
    assert.match(root.textContent, status === "failed" ? /失败 · 缺少回执/ : /未验证 · 缺少回执/);
    assert.equal(root.querySelector("button"), null);
    await assert.rejects(context.simulate({ button: "book" }), /不可试跑/);
    assert.equal(calls.length, 0);
  }
});

test("an unverified overall result cannot be saved from stale successful checks", () => {
  const { context, data, root } = draftView();
  data.trial.status = "unverified";
  data.page_trial = { ok: true };
  context.displayDraft({ revision: 1, data });
  assert.equal(root.querySelector("button"), null);
  assert.equal(context.pageCheck, null);
});

test("a failed page check cannot be replaced by a late success", async () => {
  const { context, data, root, calls } = draftView();
  context.displayDraft({ revision: 1, data });
  await context.reportPage(false, "warehouse missing");
  await context.reportPage(true, "");
  assert.equal(calls.length, 1);
  assert.equal(root.querySelector("button"), null);
  assert.equal(context.notice, "warehouse missing");
  assert.equal(root.querySelector("h2").textContent, "脚本目标通过 · 页面失败");
});

test("a late page failure waits for the success request and overrides its snapshot", async () => {
  for (const rejected of [false, true]) {
    const { context, data, root } = draftView();
    context.displayDraft({ revision: 1, data });
    const reports = [];
    const original = context.bridge.view.action;
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    let active = false;
    context.bridge.view.action = async (name, input) => {
      assert.equal(active, false);
      active = true;
      reports.push([name, input.ok, context.preview.revision]);
      try {
        if (input.ok) {
          await gate;
          if (rejected) throw new Error("lost response");
        }
        await original(name, input);
        assert.equal(root.querySelector("button"), null);
      } finally { active = false; }
    };
    const first = context.reportPage(true, "");
    const second = context.reportPage(false, "late error");
    assert.equal(reports.length, 1);
    release();
    await Promise.all([first, second]);
    assert.deepEqual(reports, [["page_trial", true, 1], ["page_trial", false, rejected ? 1 : 2]]);
    assert.equal(context.preview.data.page_trial.ok, false);
    assert.equal(context.notice, "late error");
    assert.equal(root.querySelector("button"), null);
  }
});

test("rejected simulation restores controls, unknown outcome requires explicit sync without replay", async () => {
  const { context, data, root, calls } = draftView();
  context.displayDraft({ revision: 1, data });
  await context.reportPage(true, "");
  const action = context.bridge.view.action;
  for (const code of ["INVALID_INPUT", "ACTION_OUTCOME_UNKNOWN"]) {
    context.bridge.view.action = async () => { throw Object.assign(new Error(code), { code }); };
    await assert.rejects(context.simulate({ button: "book" }), { code });
    const button = root.querySelector("button");
    if (code === "INVALID_INPUT") assert.equal(button.disabled, false);
    else {
      assert.equal(button.textContent, "重新同步");
      context.bridge.view.action = action;
      await button.onclick({ isTrusted: true });
      assert.equal(root.querySelector("button").textContent, "确认保存");
      assert.deepEqual(calls.map(([name]) => name), ["page_trial", "sync"]);
    }
  }
});

test("trial errors cannot become empty results or enable save", async () => {
  const { context, data, root, calls } = draftView();
  data.trial = { ok: false, error: "订单解析失败", data: [] };
  context.displayDraft({ revision: 1, data });
  assert.match(context.notice, /订单解析失败/);
  assert.equal(context.frame.hidden, true);
  assert.equal(root.querySelector("button"), null);
  await assert.rejects(context.simulate({ button: "book" }), /不可试跑/);
  assert.equal(calls.length, 0);
});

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
function sandboxRuntime(data = [], trial = null) {
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  const frame = {};
  vm.runInNewContext(app.slice(app.indexOf("function json("), app.indexOf("function reply(")) + '\nrender("", data, undefined, trial);', {
    data, trial,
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
  const body = eventTarget({}), root = eventTarget({ dataset: {}, style: { setProperty(key, value) { this[key] = value; } } });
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
    async initialize(interact) {
      body.getClientRects = () => [{}];
      body.querySelectorAll = () => [];
      const result = documentEvents.get("DOMContentLoaded")();
      await new Promise(resolve => setImmediate(resolve));
      while (timers.length || interact) {
        if (timers.length) timers.shift()();
        else {
          await interact();
          interact = null;
        }
        await new Promise(resolve => setImmediate(resolve));
      }
      await result;
    },
    get scriptRemoved() { return scriptRemoved; },
    click(href, fields = {}) {
      const anchor = eventTarget({ getAttribute: () => href, hasAttribute: () => fields.download === true });
      anchor.closest = () => anchor;
      const child = eventTarget({ closest: () => anchor }), row = eventTarget({ closest: () => null });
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

test("preview and saved pages receive initial data once, including late subscriptions", async () => {
  for (const trial of [null, { buttons: [], steps: [] }]) {
    const runtime = sandboxRuntime([{ value: 24 }], trial);
    runtime.document.body.innerText = "Orders";
    const seen = [];
    const listener = rows => seen.push(rows[0].value);
    runtime.window.haulbot.onData(listener);
    runtime.window.haulbot.onData(listener);
    await runtime.initialize();
    runtime.window.haulbot.onData(rows => seen.push(rows[0].value + 1));
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(seen, [24, 25]);
    assert.equal(runtime.sent.length, trial ? 1 : 0);
  }
});

test("blank pages, failed data callbacks and untested buttons report failure", async () => {
  for (const cause of ["blank", "parse", "button"]) {
    const runtime = sandboxRuntime([], { buttons: cause === "button" ? ["book"] : [], steps: [] });
    runtime.document.body.innerText = cause === "blank" ? "" : "Orders";
    if (cause === "parse") runtime.window.haulbot.onData(async () => { throw new Error("warehouse parse failed"); });
    await runtime.initialize();
    assert.equal(runtime.sent[0].ok, false);
    assert.match(runtime.sent[0].error, /没有可见内容|warehouse parse failed|缺少按钮交互试跑回调/);
  }
});

test("legacy workflow without onTrial waits for selection before checking the actual booking input", async () => {
  const { context, data, renders } = draftView();
  data.legacy_page = true;
  data.manifest.buttons[0].label = "预约";
  data.trial.steps = [{ button: "book:first", ok: true }, { button: "book:last", ok: true }];
  data.trial.buttons = [{ button: "book", args: { id: 17 }, ok: true, output: "simulated" }];
  context.displayDraft({ revision: 1, data });
  assert.equal(renders[0][0], data.html);
  for (const disabled of [true, false]) {
    const runtime = sandboxRuntime(renders[0][1], renders[0][3]);
    const body = runtime.document.body;
    body.innerText = "预约";
    const box = { value: "17", checked: false, click() { this.checked = true; book.disabled = false; } };
    const book = {
      disabled, dataset: {}, innerText: "预约", getClientRects: () => [{}],
      async click() {
        assert.equal(this.disabled, false);
        if (!box.checked) return;
        body.innerText = await runtime.window.haulbot.run("book", { id: Number(box.value) });
      },
    };
    runtime.document.querySelectorAll = () => [book];
    await runtime.initialize(async () => {
      assert.equal(runtime.sent.length, 1);
      assert.equal(runtime.sent[0].type, "trial-input");
      assert.equal(runtime.sent[0].button, "book");
      assert.equal(book.disabled, disabled);
      box.click();
      assert.equal(book.disabled, false);
      await book.click();
    });
    assert.equal(body.innerText, "simulated");
    assert.equal(runtime.sent.length, 2);
    assert.equal(runtime.sent[1].type, "page-trial");
    assert.equal(runtime.sent[1].ok, true, runtime.sent[1].error);
  }
});

test("wrong or missing arguments fail even if the page catches the error", async () => {
  for (const args of [{ id: 18 }, undefined, { id: "17" }, { id: 17, extra: true }]) {
    const runtime = sandboxRuntime([], {
      buttons: ["book"], receipts: [{ button: "book", args: { id: 17 }, ok: true, output: "Booked 17" }],
    });
    runtime.document.body.innerText = "17";
    runtime.window.haulbot.onTrial(async () => {
      await runtime.window.haulbot.run("book", args).catch(() => {});
    });
    await runtime.initialize();
    assert.equal(runtime.sent.length, 1);
    assert.equal(runtime.sent[0].ok, false);
    assert.match(runtime.sent[0].error, /参数/);
  }
});

test("the same count with different objects or time cannot reuse a passed receipt", async () => {
  const args = { items: [{ id: "A" }, { id: "B" }], at: "09:00" };
  for (const wrong of [{ ...args, items: [{ id: "A" }, { id: "C" }] }, { ...args, at: "10:00" }]) {
    const runtime = sandboxRuntime([], {
      buttons: ["submit"], receipts: [{ button: "submit", args, ok: true, output: "checked" }],
    });
    runtime.document.body.innerText = "Preview";
    runtime.window.haulbot.onTrial(() => runtime.window.haulbot.run("submit", { at: args.at, items: args.items }));
    await runtime.initialize();
    assert.equal(runtime.sent[0].ok, true);
    await assert.rejects(runtime.window.haulbot.run("submit", wrong), /参数/);
    assert.equal(runtime.sent[1].ok, false);
    assert.equal(runtime.sent.some(message => message.type === "run"), false);
  }
});

test("24 sample orders render warehouses, filter, select and show a simulated booking receipt", async () => {
  const orders = Array.from({ length: 24 }, (_, id) => ({ id, warehouse: "Warehouse " + id }));
  const runtime = sandboxRuntime([{ value: orders }], {
    buttons: ["book"], receipts: [{ button: "book", args: { id: 17 }, ok: true, output: "Booked 17 (sample)" }],
  });
  const { haulbot } = runtime.window;
  const table = new Node("table"), search = new Node("input"), book = new Node("button"), output = new Node("output");
  const page = new Node("main");
  page.append(search, table, book, output);
  Object.defineProperty(runtime.document.body, "innerText", { get: () => page.textContent });
  haulbot.onData(([{ value }]) => {
    search.oninput = () => table.replaceChildren(...value.filter(order => order.warehouse.includes(search.value)).map(order => {
      const row = new Node("tr"), box = new Node("input"), cell = new Node("td");
      box.type = "checkbox";
      box.value = order.id;
      cell.textContent = order.warehouse;
      row.append(box, cell);
      return row;
    }));
    search.value = "";
    search.oninput();
    book.onclick = async () => {
      const selected = table.all().find(node => node.checked);
      output.textContent = await haulbot.run("book", { id: selected.value });
    };
  });
  haulbot.onTrial(async () => {
    assert.equal(table.children.length, 24);
    for (const order of orders) assert.equal(table.children[order.id].children[1].textContent, order.warehouse);
    search.value = "Warehouse 17";
    search.oninput();
    assert.equal(table.children.length, 1);
    table.children[0].children[0].checked = true;
    await book.onclick();
    assert.equal(output.textContent, "Booked 17 (sample)");
  });
  await runtime.initialize();
  assert.equal(runtime.sent.length, 1);
  assert.equal(runtime.sent[0].type, "page-trial");
  assert.equal(runtime.sent[0].ok, true, runtime.sent[0].error);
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
  vm.runInContext(app.slice(app.indexOf('window.addEventListener("message", async'), app.indexOf("async function load(")), context);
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
