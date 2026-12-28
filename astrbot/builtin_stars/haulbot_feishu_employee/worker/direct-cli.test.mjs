import assert from "node:assert/strict";
import { test } from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { FeishuWorker, REQUIRED_SCOPES } from "./transport.mjs";

const documentScopes = ["docx:document:readonly", "wiki:node:retrieve"];

test("bundled official CLI 1.0.100 accepts shared profile arguments for offline help and version", {
  skip: !process.env.HAULBOT_TEST_LARK_CLI,
}, async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "haulbot-cli-help-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  await mkdir(join(dir, "cli"), { mode: 0o700 });
  const worker = new FeishuWorker(() => {});
  worker.config = {
    cli_path: resolve(process.env.HAULBOT_TEST_LARK_CLI),
    data_dir: dir,
    profile: "haulbot-offline-fixture",
  };
  const commands = [
    [["--version"], /^lark-cli version 1\.0\.100\s*$/],
    [["--help"], /Usage:/],
    [["-h"], /Usage:/],
    [["help"], /Usage:/],
    [["base", "--help", "--as", "user"], /lark-cli base \[command\]/],
    [["base", "+url-resolve", "--help", "--as", "user"], /lark-cli base \+url-resolve \[flags\]/],
    [["base", "+record-list", "--help", "--as", "user"], /lark-cli base \+record-list \[flags\]/],
  ];
  for (const [argv, expected] of commands) {
    await t.test(argv.join(" "), async () => {
      const result = await worker.cli(argv, { passthrough: true });
      assert.equal(result.exit_code, 0, result.stderr);
      assert.equal(result.stderr, "");
      assert.match(result.stdout, expected);
    });
  }
});

const deferred = () => {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
};
async function until(predicate) {
  for (let i = 0; i < 40; i += 1) { if (predicate()) return; await nextTurn(); }
  assert.fail("Expected offline worker transition");
}

async function fixture(options = {}) {
  const s = { calls: [], events: [], open_id: "ou_fixture", tenant_key: "fixture_tenant",
    scopes: [...REQUIRED_SCOPES], authCompletion: deferred(), ...options };
  const values = new Map();
  const worker = new FeishuWorker((event, data) => s.events.push({ event, data }), async (program, argv, opts) => {
    assert.equal(program, "/bundled/lark-cli");
    assert.equal(opts.cwd, "/private/employee-fixture");
    assert.equal(opts.env.LARKSUITE_CLI_CONFIG_DIR, "/private/employee-fixture/cli");
    assert.equal(argv[0], "--profile=fixture");
    s.calls.push({ argv: structuredClone(argv), input: opts.input });
    if (s.onCall) await s.onCall(argv);
    if (argv[1] === "auth" && argv[2] === "status") return { stdout: JSON.stringify({ appId: "cli_fixture",
      identities: { user: { available: s.available !== false, openId: s.open_id, scope: s.scopes.join(" ") } } }) };
    if (argv.includes("/open-apis/authen/v1/user_info")) return { stdout: JSON.stringify({ ok: true, identity: "user",
      data: { open_id: s.open_id, tenant_key: s.tenant_key, name: "Fixture" } }) };
    if (argv[1] === "auth" && argv.includes("--no-wait")) return { stdout: JSON.stringify({
      device_code: "fixture_device", verification_url: "https://accounts.feishu.cn/verify", expires_in: 60 }) };
    if (argv[1] === "auth" && argv.includes("--device-code")) {
      await s.authCompletion.promise;
      return { stdout: "{}" };
    }
    if (s.execute) return s.execute(argv, opts);
    return { stdout: "official output\n", stderr: "official warning\n" };
  });
  worker.config = { cli_path: "/bundled/lark-cli", data_dir: "/private/employee-fixture", profile: "fixture", app_id: "cli_fixture", routes: [] };
  worker.appReady = true;
  worker.state = { get: (key, fallback = null) => values.has(key) ? structuredClone(values.get(key)) : fallback,
    set: (key, value) => values.set(key, structuredClone(value)), uncertain: () => 0 };
  await worker.checkAccount();
  s.worker = worker;
  s.values = values;
  s.request = (argv = ["im", "+chat-list"], stdin) => worker.dispatch("feishu.cli", {
    argv, ...(stdin !== undefined ? { stdin } : {}) });
  s.executions = () => s.calls.filter(({ argv }) => argv[1] !== "auth" && !argv.includes("/open-apis/authen/v1/user_info"));
  return s;
}

test("employee tools use the official command with partial scopes and keep identity checks", async () => {
  const s = await fixture();
  s.scopes = ["im:message"];
  const status = await s.worker.dispatch("auth.status");
  assert.equal(status.binding.open_id, s.open_id);
  assert.ok(status.missing_scopes.includes("contact:user:search"));
  s.execute = () => ({ stdout: JSON.stringify({ ok: true, identity: "user",
    data: { chats: [], users: [], messages: [], message_id: "om_fixture" } }) });
  const deliveries = [];
  Object.assign(s.worker.state, {
    outbound() {}, queueSend() {},
    finishSend(...args) { deliveries.push(args); },
  });
  const calls = [
    ["targets.search", { kind: "group", query: "Team" }],
    ["targets.search", { kind: "user", query: "Alex" }],
    ["tool.messages", { chat_id: "oc_fixture" }],
    ["tool.send", { chat_id: "oc_fixture", text: "Fixture", idempotency_key: "fixture" }],
  ];
  for (const [method, params] of calls) await s.worker.dispatch(method, params);
  assert.deepEqual(s.executions().map(({ argv }) => argv[2]),
    ["+chat-search", "+search-user", "+chat-messages-list", "+messages-send"]);
  assert.deepEqual(deliveries, [["fixture", "confirmed", "om_fixture"]]);
  await assert.rejects(s.worker.checkAccount(), { code: "MISSING_SCOPE" });
  s.execute = () => ({ stdout: JSON.stringify({ ok: false, error: { message: "permission denied" } }) });
  await assert.rejects(s.worker.dispatch("tool.messages", { chat_id: "oc_fixture" }), { code: "RESOURCE_DENIED" });
  s.available = false;
  for (const [method, params] of calls)
    await assert.rejects(s.worker.dispatch(method, params), { code: "AUTH_REQUIRED" });
  assert.equal(s.executions().length, 5);
});

test("employee tools keep a live listener during status checks and reads without send permission", async () => {
  const s = await fixture();
  s.worker.running = true;
  s.worker.currentStatus = "running";
  s.scopes = s.scopes.filter((scope) => scope !== "im:message.send_as_user");
  s.execute = () => ({ stdout: JSON.stringify({ ok: true, identity: "user", data: { messages: [] } }) });
  const before = await s.worker.dispatch("auth.status");
  assert.equal(before.status, "running");
  assert.deepEqual(before.missing_scopes, ["im:message.send_as_user"]);
  assert.deepEqual((await s.worker.dispatch("tool.messages", { chat_id: "oc_fixture" })).items, []);
  assert.equal(s.worker.running, true);
  const after = await s.worker.dispatch("auth.status");
  assert.equal(after.status, "running");
  assert.deepEqual(after.binding, before.binding);
  assert.equal(s.executions().length, 1);
});

test("employee tools isolate resource denial but stop a listener on expired credentials", async () => {
  for (const [detail, code] of [
    ["permission denied", "RESOURCE_DENIED"],
    ["Unauthorized: permission denied for this resource", "RESOURCE_DENIED"],
    ['{"error":{"subtype":"permission_denied","message":"unauthorized"}}', "RESOURCE_DENIED"],
    ["user access token expired", "AUTH_REQUIRED"],
  ]) {
    const s = await fixture();
    s.worker.running = true;
    s.worker.currentStatus = "running";
    const before = await s.worker.dispatch("auth.status");
    s.execute = () => { throw Object.assign(new Error("failed"), {
      code: "PROCESS_EXIT", exitCode: 1, stderr: detail + " PRIVATE_FIXTURE",
    }); };
    await assert.rejects(s.worker.dispatch("tool.messages", { chat_id: "oc_fixture" }),
      (err) => err.code === code && !err.message.includes("PRIVATE_FIXTURE"));
    assert.equal(s.executions().length, 1);
    assert.equal(s.worker.running, code === "RESOURCE_DENIED");
    if (code === "AUTH_REQUIRED") {
      assert.equal(s.worker.status().status, "unauthorized");
      s.available = false;
      assert.equal((await s.worker.dispatch("auth.status")).binding, null);
    } else {
      const after = await s.worker.dispatch("auth.status");
      assert.equal(after.status, "running");
      assert.deepEqual(after.binding, before.binding);
    }
  }
});

test("direct CLI uses only argv/stdin, the fixed program, private profile and employee identity", async () => {
  const s = await fixture();
  const argv = ["im", "+messages-send", "--chat-id", "oc_fixture", "--text", "-", "--idempotency-key", "fixture"];
  const result = await s.request(argv, "Fixture body");
  assert.deepEqual(result, { data: { stdout: "official output\n", stderr: "official warning\n", exit_code: 0 } });
  assert.deepEqual(s.executions()[0], { argv: ["--profile=fixture", ...argv, "--as", "user"], input: "Fixture body" });
  assert.equal(s.worker.employeeCli, undefined);
  assert.equal(s.worker.control, undefined);
  assert.equal(JSON.stringify([...s.values]).includes("Fixture body"), false);
  assert.equal(JSON.stringify([...s.values]).includes("official output"), false);
});

test("direct CLI keeps official help, skills, schema, links and business parameters without a command filter", async () => {
  const s = await fixture();
  const commands = [["--help"], ["skills", "list"], ["skills", "read", "lark-doc/references/lark-doc-fetch.md"],
    ["schema", "im.messages.reply"], ["docs", "+fetch", "--doc", "https://fixture.feishu.cn/wiki/fixture", "--doc-format", "markdown"],
    ["docs", "+fetch", "--doc=https://fixture.feishu.cn/docx/fixture"],
    ["new_official_domain", "+new-operation", "--data", '{"nested":{"custom":"fixture"}}'],
    ["base", "+run-sql", "--sql", "SELECT fixture"], ["drive", "+download", "--output", "fixture.txt"]];
  for (const argv of commands) {
    assert.equal((await s.request(argv)).data.exit_code, 0);
    assert.deepEqual(s.executions().at(-1).argv.slice(1, argv.length + 1), argv);
  }
  for (const call of s.executions().slice(0, 4)) assert.equal(call.argv.includes("--as"), false);
  for (const call of s.executions().slice(4)) assert.deepEqual(call.argv.slice(-2), ["--as", "user"]);
});

test("direct CLI preserves nonzero official stdout/stderr without business classification or scope parsing", async () => {
  const stdout = '{"ok":false,"error":{"message":"official failure","missing_scopes":["fixture:scope"]}}';
  const stderr = '{"error":{"type":"permission","subtype":"need_user_authorization","message":"Ask the user to authorize"}}';
  const s = await fixture({ execute: () => { throw Object.assign(new Error("fixture"), {
    code: "PROCESS_EXIT", exitCode: 4, stdout, stderr }); } });
  assert.deepEqual(await s.request(), { data: { stdout, stderr, exit_code: 4 } });
  assert.equal(s.executions().length, 1);
  assert.equal(s.worker.currentStatus, "authorized");
});

test("direct CLI redacts credentials on both complete-result paths and never persists output", async () => {
  for (const exitCode of [0, 4]) {
    const stdout = '{"data":{"message_id":"om_fixture","content":"ordinary body"},"access_token":"fake_access","appSecret":"fake_secret"}';
    const stderr = "Authorization: Bearer fake_header\nrefresh_token=fake_refresh\nordinary warning";
    const s = await fixture({ execute: () => {
      if (exitCode) throw Object.assign(new Error("fixture"), { code: "PROCESS_EXIT", exitCode, stdout, stderr });
      return { stdout, stderr };
    } });
    const result = await s.request();
    assert.equal(result.data.exit_code, exitCode);
    assert.deepEqual(JSON.parse(result.data.stdout), { data: { message_id: "om_fixture", content: "ordinary body" }, access_token: "<redacted>", appSecret: "<redacted>" });
    assert.ok(result.data.stderr.endsWith("ordinary warning"));
    assert.equal(JSON.stringify(result).includes("fake_"), false);
    assert.equal(JSON.stringify([...s.values]).includes("ordinary body"), false);
  }
});

test("direct CLI failures launch once and never automatically replay, cache or classify writes", async () => {
  const s = await fixture({ execute: () => { throw Object.assign(new Error("secret: fake_exception"), {
    code: "PROCESS_TIMEOUT", stdout: "secret: fake_stdout", stderr: "secret: fake_stderr" }); } });
  await assert.rejects(s.request(), (error) => error.code === "PROCESS_TIMEOUT" && error.safe && !error.message.includes("fake_"));
  assert.equal(s.executions().length, 1);
  const ordinary = await fixture();
  const argv = ["im", "+messages-send", "--text", "-", "--idempotency-key", "same_key"];
  await ordinary.request(argv, "Fixture");
  await ordinary.request(argv, "Fixture");
  assert.equal(ordinary.executions().length, 2);
  assert.equal([...ordinary.values.keys()].some((key) => /invocation|uncertain|authorization/.test(key)), false);
});

test("direct CLI freezes arguments and treats shell syntax as literal process arguments", async () => {
  const s = await fixture();
  const gate = deferred();
  s.onCall = async (argv) => { if (argv[1] === "auth") await gate.promise; };
  const argv = ["im", "--text", "--help", ";", "$(fixture)", "`fixture`"];
  const pending = s.request(argv, "Fixture body");
  argv[2] = "changed";
  gate.resolve();
  await pending;
  assert.deepEqual(s.executions()[0], { argv: ["--profile=fixture", "im", "--text", "--help", ";", "$(fixture)", "`fixture`", "--as", "user"], input: "Fixture body" });
});

test("direct CLI rejects invalid transport fields and identity/profile overrides only", async () => {
  const s = await fixture();
  for (const params of [{ argv: [] }, { argv: [1] }, { argv: ["im\0"] }, { argv: ["im"], stdin: 1 },
    { argv: ["im"], trusted: {} }, { argv: ["im"], effect: "read" }, { argv: ["im"], stdin: "x".repeat(1000001) }]) {
    await assert.rejects(s.worker.dispatch("feishu.cli", params), { code: "INVALID_ARGUMENTS" });
  }
  for (const argv of [["--profile=fixture", "--help"], ["--profile", "fixture", "--help"],
    ["im", "--profile=other"], ["im", "--profile", "other"], ["im", "--as=bot"], ["im", "--as", "bot"], ["im", "--"]]) {
    await assert.rejects(s.request(argv), { code: "IDENTITY_MISMATCH" });
  }
  assert.equal(s.executions().length, 0);
  assert.equal((await s.request(["im", "--as", "user"])).data.exit_code, 0);
});

test("direct CLI retains stable private status binding and rejects changed employee, tenant and app", async () => {
  const s = await fixture();
  const one = await s.worker.dispatch("auth.status"), two = await s.worker.dispatch("auth.status");
  assert.equal(one.app_id, "cli_fixture");
  assert.deepEqual(one.binding, two.binding);
  assert.deepEqual(Object.keys(one.binding).sort(), ["app_id", "open_id", "tenant_key", "version"]);
  for (const change of [{ open_id: "ou_other" }, { tenant_key: "other" }, { available: false }]) {
    const other = await fixture(); Object.assign(other, change);
    await assert.rejects(other.request(), (error) => ["ACCOUNT_CHANGED", "IDENTITY_MISMATCH"].includes(error.code));
    assert.equal(other.executions().length, 0);
  }
  const other = await fixture(); other.worker.config.app_id = "cli_other";
  await assert.rejects(other.request(), { code: "ACCOUNT_CHANGED" });
  assert.equal(other.executions().length, 0);
});

test("direct CLI discards late results and sends nothing after stop during identity preparation", async () => {
  const s = await fixture(), gate = deferred();
  s.onCall = async (argv) => { if (argv[1] === "auth") await gate.promise; };
  const pending = s.request();
  await s.worker.dispatch("stop");
  gate.resolve();
  await assert.rejects(pending, { code: "ACCOUNT_CHANGED" });
  assert.equal(s.executions().length, 0);
  const late = await fixture(), receipt = deferred();
  late.execute = async () => { await receipt.promise; return { stdout: "late private result" }; };
  const sending = late.request();
  await until(() => late.executions().length === 1);
  await late.worker.dispatch("shutdown");
  receipt.resolve();
  await assert.rejects(sending, { code: "ACCOUNT_CHANGED" });
});

test("direct CLI removes private bind, before-send, preview and old business protocols entirely", async () => {
  const s = await fixture();
  for (const method of ["feishu.bind", "feishu_discover", "feishu_describe", "feishu_execute"]) {
    await assert.rejects(s.worker.dispatch(method), { code: "UNKNOWN_METHOD" });
  }
  const main = await readFile(new URL("./main.mjs", import.meta.url), "utf8");
  assert.equal(/before_send|employeeCli|trusted/.test(main), false);
});

test("direct CLI scan keeps first authorization scopes unchanged and document scopes out of chat requirements", async () => {
  const s = await fixture();
  const before = (await s.worker.dispatch("auth.status")).binding.version;
  await s.worker.dispatch("auth.start");
  const login = s.calls.find(({ argv }) => argv.includes("--no-wait"));
  assert.deepEqual(new Set(login.argv[login.argv.indexOf("--scope") + 1].split(" ")), new Set(REQUIRED_SCOPES));
  for (const scope of documentScopes) assert.equal(REQUIRED_SCOPES.includes(scope), false);
  await assert.rejects(s.request(), { code: "BUSY" });
  s.authCompletion.resolve();
  await until(() => !s.worker.authTask);
  const status = await s.worker.dispatch("auth.status");
  assert.notEqual(status.binding.version, before);
  assert.equal(status.status, "authorized");
  assert.deepEqual(status.missing_scopes, []);
});

test("direct CLI optional document scan retains actual existing and base scopes without replaying business", async () => {
  const s = await fixture({ scopes: [...REQUIRED_SCOPES, "calendar:calendar:readonly"] });
  await s.worker.dispatch("auth.start", { scopes: documentScopes });
  const login = s.calls.find(({ argv }) => argv.includes("--no-wait"));
  assert.deepEqual(new Set(login.argv[login.argv.indexOf("--scope") + 1].split(" ")),
    new Set([...REQUIRED_SCOPES, "calendar:calendar:readonly", ...documentScopes]));
  s.authCompletion.resolve();
  await until(() => !s.worker.authTask);
  const status = await s.worker.dispatch("auth.status");
  assert.equal(status.status, "authorized");
  assert.deepEqual(status.missing_scopes, []);
  assert.equal(s.executions().length, 0);
  assert.equal(s.worker.scope.includes("docx:document:readonly"), false);
});

test("direct CLI optional scopes require a verified employee and reject invalid transport data", async () => {
  const s = await fixture();
  for (const params of [{ scopes: "fixture" }, { scopes: [1] }, { scopes: ["fixture scope"] }, { extra_scopes: documentScopes }, { trusted: {} }]) {
    await assert.rejects(s.worker.dispatch("auth.start", params), { code: "INVALID_AUTHORIZATION" });
  }
  s.available = false;
  await assert.rejects(s.worker.dispatch("auth.start", { scopes: documentScopes }), { code: "AUTH_REQUIRED" });
  assert.equal(s.calls.some(({ argv }) => argv.includes("--no-wait")), false);
});

test("direct CLI scan discards late verification URLs after stop", async () => {
  const s = await fixture(), gate = deferred();
  s.onCall = async (argv) => { if (argv.includes("--no-wait")) await gate.promise; };
  const pending = s.worker.dispatch("auth.start");
  await until(() => s.calls.some(({ argv }) => argv.includes("--no-wait")));
  await s.worker.dispatch("stop");
  gate.resolve();
  await assert.rejects(pending, { code: "ACCOUNT_CHANGED" });
  assert.equal(s.calls.some(({ argv }) => argv.includes("--device-code")), false);
  assert.equal(s.worker.currentStatus, "stopped");
});


test("direct CLI never gets a chance to turn an attachment into a fallback link", async () => {
  const s = await fixture();
  for (const flag of ["--image=https://example.invalid/p", "--file", "--markdown", "--content"]) {
    await assert.rejects(s.request(["im", "+messages-reply", flag, "https://example.invalid/private"]), { code: "INVALID_SEND" });
  }
  assert.equal(s.executions().length, 0);
  assert.equal((await s.request(["im", "+messages-send", "--help"])).data.exit_code, 0);
});
