import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setImmediate } from "node:timers/promises";
import test from "node:test";
import vm from "node:vm";
import * as pinia from "pinia";
import ts from "typescript";
import * as vue from "vue";

function load(file, api, login = { id: "owner" }, storage = new Map()) {
  const source = readFileSync(new URL("../src/" + file + ".ts", import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  const modules = {
    pinia, vue, "@/api/v1": { attentionApi: api, chatApi: api },
    "@/api/http": { getAuthSession: () => login.id },
    "vue-router": { useRouter: () => ({ push: api.push }) },
    "@/utils/chatConfigBinding": { getStoredSelectedChatConfigId: () => "default" },
  };
  vm.runInNewContext(outputText, {
    exports, require: id => modules[id], AbortController, document: { hidden: false },
    sessionStorage: {
      getItem: key => storage.get(key),
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
  });
  pinia.setActivePinia(pinia.createPinia());
  return exports;
}

const ok = data => ({ data: { status: "ok", data } });
const question = { id: "question", status: "needs_you", version: 1, content: "private" };
const reminder = { id: "meal", title: "记得吃饭", content: "今日记得吃饭" };

test("dismissal and refresh do not answer or repeat a question, but the next version gets a new notice", async () => {
  const storage = new Map();
  let rows = [question];
  const api = { inbox: () => ok(rows), reminders: () => ok([]) };
  function open() {
    const center = load("stores/attention", api, undefined, storage).useAttentionStore();
    center.reset("owner");
    return center;
  }
  let center = open();
  await center.refresh();
  assert.equal(center.notice.id, question.id);
  center.notice = null;
  await center.refresh();
  assert.equal(center.notice, null);
  assert.equal(center.needsYou.length, 1);
  assert.deepEqual([...storage.values()], ["question:1"]);
  center = open();
  await center.refresh();
  assert.equal(center.notice, null);
  rows = [{ ...question, version: 2 }];
  await center.refresh();
  assert.equal(center.notice.version, 2);
  rows = [{ ...question, status: "unknown", version: 3 }];
  await center.refresh();
  assert.equal(center.notice, null);
  assert.equal(center.needsYou.length, 0);
  center.reset(null);
  assert.equal(storage.size, 0);
});

test("acknowledgement and decisions load and mutate only their own tab, including concurrent actions", async () => {
  const calls = [];
  let finish;
  let reminders = [reminder, { id: "second" }];
  let items = [question];
  const center = load("stores/attention", {
    reminders: () => { calls.push("reminders"); return ok(reminders); },
    inbox: () => { calls.push("inbox"); return ok(items); },
    acknowledge: id => new Promise(resolve => {
      calls.push(id);
      finish = () => { reminders = reminders.slice(1); resolve(ok()); };
    }),
    decide: (id, { action }) => { calls.push([id, action]); items = []; return ok(); },
  }).useAttentionStore();
  center.reset("owner");
  await center.refresh();
  calls.length = 0;
  const ack = center.act(reminder.id);
  await center.act(reminder.id);
  assert.deepEqual(calls, ["meal"]);
  assert.equal(center.needsYou.length, 1);
  await center.act(question.id, { action: "cancel", version: 1 });
  assert.equal(center.reminders.length, 2);
  assert.equal(center.needsYou.length, 0);
  finish();
  await ack;
  assert.deepEqual(calls, ["meal", ["question", "cancel"], "inbox", "reminders"]);
  assert.equal(center.reminders.length, 1);
  assert.equal(center.reminders[0].id, "second");
});

test("a failed acknowledgement preserves the reminder and keeps the inbox usable", async () => {
  const center = load("stores/attention", {
    reminders: () => ok([reminder]), inbox: () => ok([question]),
    acknowledge: () => ({ data: { status: "error" } }),
  }).useAttentionStore();
  center.reset("owner");
  await center.refresh();
  await center.act("meal");
  await setImmediate();
  assert.equal(center.state.reminders.actionError, true);
  assert.equal(center.state.inbox.actionError, false);
  assert.equal(center.reminders.length, 1);
  assert.equal(center.needsYou.length, 1);
});

test("late list requests from another login cannot repopulate either tab", async () => {
  const login = { id: "first" };
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const center = load("stores/attention", {
    inbox: async () => login.id === "first" ? (await pending, ok([question])) : ok([]),
    reminders: async () => login.id === "first" ? (await pending, ok([reminder])) : ok([]),
  }, login).useAttentionStore();
  center.reset(login.id);
  const old = center.refresh();
  login.id = "next";
  center.reset(login.id);
  await center.refresh();
  finish();
  await old;
  assert.equal(center.items.length + center.reminders.length, 0);
  assert.equal(center.notice, null);
});

test("new chats default to full, local choices persist, and failed saves block sending", async () => {
  const permission = load("stores/sessionPermission", {
    permission: () => ok({ mode: "ask", version: 7 }),
    setPermission: (id, payload) => {
      assert.equal(id, "first");
      assert.equal(payload.version, 7);
      assert.equal(payload.mode, "auto");
      throw new Error("conflict");
    },
  }).useSessionPermission();
  permission.open("");
  assert.equal(permission.mode, "full");
  permission.select("ask");
  assert.equal(permission.mode, "ask");
  permission.open("first");
  assert.equal(await permission.canSend("first"), true);
  permission.select("auto");
  assert.equal(await permission.canSend("first"), false);
  assert.equal(permission.failed, true);
  permission.open("");
  assert.equal(permission.mode, "full");
});

test("late permission loads cannot overwrite another conversation or bypass a login change", async () => {
  let resolve;
  const login = { id: "first" };
  const permission = load("stores/sessionPermission", {
    permission: id => id === "old" ? new Promise(done => { resolve = done; }) : ok({ mode: "ask", version: 1 }),
  }, login).useSessionPermission();
  permission.open("old");
  const first = permission.canSend("old");
  permission.open("new");
  resolve(ok({ mode: "full", version: 0 }));
  assert.equal(await first, false);
  assert.equal(await permission.canSend("new"), true);
  assert.equal(permission.mode, "ask");
  permission.open("old");
  login.id = "other";
  resolve(ok({ mode: "full", version: 0 }));
  assert.equal(await permission.canSend("old"), false);
});

test("the first message requires server confirmation of the chosen restriction", async () => {
  let saved;
  const routes = [];
  const sessions = load("composables/useSessions", {
    push: route => routes.push(route),
    createSession: (_, mode) => {
      assert.equal(mode, "ask");
      return ok({ session_id: "new", permission: saved });
    },
  }).useSessions();
  await assert.rejects(sessions.newSession("ask"), /not saved/);
  assert.equal(sessions.currSessionId.value, "");
  assert.deepEqual(routes, []);
  saved = { mode: "ask" };
  assert.equal(await sessions.newSession("ask"), "new");
  assert.deepEqual(routes, ["/chat/new"]);
});
