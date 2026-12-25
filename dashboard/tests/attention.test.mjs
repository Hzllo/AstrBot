import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setImmediate } from "node:timers/promises";
import test from "node:test";
import vm from "node:vm";
import * as pinia from "pinia";
import ts from "typescript";
import * as vue from "vue";
import { renderUi, vueSetup } from "./helpers/vueSetup.mjs";

function load(file, api, login = { id: "owner" }, storage = new Map()) {
  const source = readFileSync(new URL("../src/" + file + ".ts", import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  const modules = {
    pinia, vue, "@/api/v1": { attentionApi: api, chatApi: api },
    "@/api/http": { getAuthSession: () => login.id },
    "vue-router": { useRoute: () => api.route ?? {}, useRouter: () => ({ push: api.push }) },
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
const { inboxPresentation } = load("components/chat/inboxPresentation");
const question = { id: "question", kind: "task", title: "提货时间", status: "needs_you", version: 1, content: "private", suggestions: [] };
const orderQuery = {
  ...question, kind: "approval", title: "builtin__haulbot_tms__order_sheet_search",
  content: JSON.stringify({ body: {
    appointmentStatus: "PENDING", pickupLocalDateStart: "2026-12-25", pickupLocalDateEnd: "2026-12-25", pageNo: 1, pageSize: 50,
  } }),
};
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
  assert.equal(center.notice.id, question.id);
  assert.equal(center.needsYou.length, 1);
  const { inboxGroup } = load("stores/attention", api);
  for (const [status, expected] of Object.entries({
    unknown: "needs_you", failed: "done", archived: "done",
    done: "done", expired: "canceled", working: "working", waiting: "waiting",
  })) assert.equal(inboxGroup({ ...question, status }), expected);
  center.reset(null);
  assert.equal(storage.size, 0);
});

test("the open chat shows all its requests inline while other chats can still notify", async () => {
  const route = vue.reactive({ name: "ChatDetail", params: { conversationId: "here" } });
  const here = { ...question, session_id: "here" };
  const approval = { ...here, id: "permission", kind: "approval", expires: 120 };
  const urgent = { ...approval, id: "urgent", expires: 50 };
  const elsewhere = { ...question, id: "elsewhere", session_id: "other" };
  const working = { ...here, id: "active", status: "working" };
  let rows = [here, approval, urgent, { ...here, id: "old", status: "done" }, working,
    { ...working, id: "remote", session_id: "other" }, { ...approval, status: "working" }];
  const center = load("stores/attention", { route, inbox: () => ok(rows) }).useAttentionStore();
  center.reset("owner");
  await center.load("inbox");
  assert.deepEqual(Array.from(center.pendingHere, item => item.id), ["urgent", "permission", "question"]);
  assert.deepEqual(Array.from(center.workingHere, item => item.id), ["active"]);
  assert.deepEqual(Array.from(center.needsYou, item => item.id), ["question", "permission", "urgent"]);
  assert.equal(center.notice, null);
  rows = [{ ...here, version: 2 }, elsewhere];
  await center.load("inbox");
  assert.equal(center.workingHere.length, 0);
  assert.equal(center.notice.id, "elsewhere");
  route.params.conversationId = "other";
  await vue.nextTick();
  assert.equal(center.notice, null);
  assert.deepEqual(Array.from(center.pendingHere, item => item.id), ["elsewhere"]);
  route.name = "Inbox";
  rows = [{ ...here, version: 3 }];
  await center.load("inbox");
  assert.equal(center.notice, null);
  assert.equal(center.pendingHere.length, 0);
  center.group = "done";
  rows = [{ ...here, version: 4 }];
  await center.load("inbox");
  assert.equal(center.notice.version, 4);
});

test("order approvals describe the business criteria without changing or inventing arguments", () => {
  for (const locale of ["zh-CN", "en-US", "ja-JP", "ru-RU"]) {
    const file = new URL(`../src/i18n/locales/${locale}/features/chat.json`, import.meta.url);
    const messages = JSON.parse(readFileSync(file, "utf8").replace(/^\uFEFF/, ""));
    const tm = key => key.split(".").reduce((obj, part) => obj[part], messages);
    for (const title of [orderQuery.title, "builtin__haulbot_tms__order_appointment_orders_search"]) {
      const result = inboxPresentation({ ...orderQuery, title }, tm);
      assert.ok(result.title && result.fields.every(field => field.label && field.value));
      assert.equal(result.text, "");
      if (locale === "zh-CN") {
        assert.equal(result.title, "查询待预约订单");
        assert.deepEqual(Array.from(result.fields, f => [f.label, f.value]), [
          ["提货日期", "2026-12-25"], ["预约状态", "待预约"], ["页码", "1"], ["每页数量", "50"],
        ]);
      }
    }
  }
  const view = changes => inboxPresentation({ ...orderQuery, ...changes }, key => key);
  const range = view({ content: JSON.stringify({ pickupLocalDateStart: "a", pickupLocalDateEnd: "b", anotherFilter: true }) });
  assert.deepEqual(Array.from(range.fields, f => f.label), ["attention.business.pickupFrom", "attention.business.pickupTo"]);
  assert.equal(range.text, "attention.business.more");
  assert.equal(view({ content: '{"body":…' }).text, "attention.business.review");
  assert.equal(view({ title: "__proto__" }).title, "attention.business.other");
  assert.equal(view({ title: "plugin_action", operation_label: "导出运单" }).title, "导出运单");
  assert.equal(view({ title: "future_task", content: '{"action":"delete","job_id":"job"}' }).title, "attention.business.deleteSchedule");
  const scheduled = view({ title: "future_task", content: '{"action":"create","run_at":"2026-12-26T15:00:00+08:00"}' });
  assert.equal(scheduled.fields[0].value, "2026-12-26 15:00:00 UTC+08:00");
  const sent = view({ title: "send_message_to_user", target: "user", content: '{"messages":[]}' });
  assert.equal(sent.title, "attention.sendMessage");
  assert.equal(sent.text, '{"messages":[]}');
  assert.equal(inboxPresentation(question, key => key).text, question.content);
});

test("inline approvals and replies act on the displayed item without leaving chat", async () => {
  const decisions = [];
  const center = { state: vue.reactive({ inbox: { busy: "" } }), act: (id, data) => decisions.push({ id, ...data }) };
  function card(item) {
    const props = { item, inChat: true };
    return vueSetup("components/chat/InboxCard.vue", {
      ...props, inboxPresentation, defineProps: () => props, useAttentionStore: () => center,
      useMediaHandling: () => ({
        stagedFiles: vue.ref([]), activeUploadViews: vue.ref([]), failedUploadViews: vue.ref([]),
      }),
      useModuleI18n: () => ({ tm: key => key }), useRouter: () => ({ push: () => assert.fail("left chat") }),
    });
  }

  const approval = card({ ...orderQuery, session_id: "here", id: "tool", version: 5 });
  const html = await renderUi(approval);
  assert.match(html, /attention.reject/);
  assert.match(html, /attention.approve/);
  assert.doesNotMatch(html, /attention.source/);
  assert.match(html, /<h3>attention.business.pendingOrders<\/h3>/);
  assert.ok(!html.slice(0, html.indexOf("<details")).includes(orderQuery.title));
  assert.match(html, /<details[^>]*><summary[^>]*>attention.details<\/summary><pre[^>]*>builtin__haulbot_tms__/);
  assert.doesNotMatch(html, /<details[^>]*open/);
  approval.binding.decide("approve");

  const revised = card(orderQuery);
  assert.match(await renderUi(revised), /attention.custom/);
  revised.binding.custom.value = true;
  const editor = await renderUi(revised);
  assert.match(editor, /attention.reviseHint/);
  assert.match(editor, /aria-label="attention.reply"/);
  assert.doesNotMatch(editor, /attention.approve|attention.reject/);
  revised.binding.reply.value = "   ";
  revised.binding.decide("answer");
  revised.binding.reply.value = "只查询洛杉矶仓库";
  revised.binding.decide("answer");

  const options = card({ ...question, suggestions: ["上午", "下午"] });
  const buttons = await renderUi(options);
  assert.match(buttons, /上午.*下午.*attention.custom/);
  assert.doesNotMatch(buttons, /attention.recommended/);
  assert.doesNotMatch(buttons, /attention.approve|attention.reject|attention.answer/);
  options.binding.decide("answer", "上午");
  options.binding.custom.value = true;
  options.binding.reply.value = "改为明天";
  center.state.inbox.busy = question.id;
  options.binding.decide("answer");
  center.state.inbox.busy = "";
  options.binding.decide("answer");

  const reply = card({ ...question, kind: "task", session_id: "here" });
  assert.match(await renderUi(reply), /disabled[^>]*>attention.answer/);
  reply.binding.reply.value = "  下午  ";
  assert.doesNotMatch(await renderUi(reply), /disabled/);
  reply.binding.decide("answer");
  const outbound = card({ ...question, id: "reply", draft: "明天取货", target: "测试群" });
  const proposed = await renderUi(outbound);
  assert.match(proposed, /测试群.*明天取货.*attention.skipReply.*attention.instruct.*attention.sendSuggestion/);
  assert.doesNotMatch(proposed, /attention.approve|attention.rememberReply/);
  outbound.binding.decide("send");
  outbound.binding.custom.value = true;
  assert.equal(outbound.binding.reply.value, "");
  assert.match(await renderUi(outbound), /attention.instructionHint.*attention.submitInstruction/);
  outbound.binding.reply.value = "让对方明天上午取货";
  outbound.binding.decide("answer");
  const choices = card({ ...question, draft: "建议正文", suggestions: ["先对照日历", "先问参加人数"], recommendation: "时间可能冲突" });
  const suggested = await renderUi(choices);
  assert.match(suggested, /attention.chooseNext.*attention.recommended.*先对照日历.*时间可能冲突.*先问参加人数.*attention.instruct/);
  choices.binding.decide("answer", "先对照日历");
  choices.binding.custom.value = true;
  const attachment = { attachment_id: "uploaded", filename: "notes.pdf" };
  choices.binding.stagedFiles.value.push({ ...attachment, type: "file", original_name: "notes.pdf", url: "blob:local" });
  assert.match(await renderUi(choices), /type="file" multiple.*notes.pdf/);
  choices.binding.uploading.value = 1;
  choices.binding.decide("answer");
  choices.binding.uploading.value = 0;
  choices.binding.decide("answer");
  choices.binding.reply.value = "先看文件再决定";
  choices.binding.decide("answer");
  const empty = card({ ...question, id: "empty", draft: "" });
  assert.match(await renderUi(empty), /disabled[^>]*>attention.submitInstruction/);
  assert.doesNotMatch(await renderUi(empty), /attention.sendSuggestion/);
  empty.binding.decide("cancel");
  const unknown = card({ ...question, id: "lost", status: "unknown" });
  const uncertain = await renderUi(unknown);
  assert.match(uncertain, /attention.unknown.*attention.archive/);
  assert.doesNotMatch(uncertain, /attention.approve|attention.reject|attention.sendSuggestion|attention.answer/);
  unknown.binding.decide("archive");
  for (const status of ["failed", "archived", "done"]) {
    const result = await renderUi(card({ ...question, status }));
    assert.match(result, new RegExp("attention." + (status === "done" ? "succeeded" : status)));
    assert.doesNotMatch(result, /attention.approve|attention.reject|attention.sendSuggestion|attention.answer/);
  }
  assert.deepEqual(structuredClone(decisions), [
    { id: "tool", action: "approve", version: 5 },
    { id: "question", action: "answer", version: 1, answer: "只查询洛杉矶仓库" },
    { id: "question", action: "answer", version: 1, answer: "上午" },
    { id: "question", action: "answer", version: 1, answer: "改为明天" },
    { id: "question", action: "answer", version: 1, answer: "下午" },
    { id: "reply", action: "send", version: 1 },
    { id: "reply", action: "answer", version: 1, answer: "让对方明天上午取货" },
    { id: "question", action: "answer", version: 1, answer: "先对照日历" },
    { id: "question", action: "answer", version: 1, attachments: [attachment] },
    { id: "question", action: "answer", version: 1, answer: "先看文件再决定", attachments: [attachment] },
    { id: "empty", action: "cancel", version: 1 },
    { id: "lost", action: "archive", version: 1 },
  ]);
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

test("a failed resume remains visible in its chat even after canceling the old approval", async () => {
  const route = vue.reactive({ name: "ChatDetail", params: { conversationId: "here" } });
  let item = { ...orderQuery, session_id: "here" };
  const center = load("stores/attention", {
    route, inbox: () => ok([item]),
    decide: () => {
      item = { ...item, status: "canceled", version: 2 };
      throw new Error("Failed to enqueue reply");
    },
  }).useAttentionStore();
  center.reset("owner");
  await center.load("inbox");
  await center.act(item.id, { action: "answer", version: 1, answer: "换个时间" });
  await setImmediate();
  assert.equal(center.pendingHere.length, 0);
  assert.equal(center.failedHere, true);
  route.params.conversationId = "other";
  assert.equal(center.failedHere, false);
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
  assert.equal(center.state.reminders.failedActionId, reminder.id);
  assert.equal(center.state.inbox.failedActionId, "");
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
