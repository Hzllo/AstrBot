const initializationStart = "2000-01-01T00:00:00.000Z";
const initializationEnd = "2030-01-01T00:00:00.000Z";
// Raw Wiki node listings carry unix-second edit times; this one is inside the test window.
const editedInWindow = "1136160000";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import {
  mkdtemp,
  mkdir,
  writeFile,
  readFile,
  rm,
  chmod,
  symlink,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import { DatabaseSync } from "node:sqlite";
import { FeishuWorker, REQUIRED_SCOPES } from "./transport.mjs";
import {
  activateHumanTakeover,
  evaluateHumanTakeover,
  takeoverReplaysHeldMessages,
} from "./human-takeover.mjs";

const main = fileURLToPath(new URL("./main.mjs", import.meta.url));
const scopes =
  "offline_access search:message im:message im:message.send_as_user im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user im:resource im:chat:read contact:user:search";
const defaultRoutes = [
  {
    bot_id: "bot_test",
    group_chat_ids: ["oc_allowed"],
    private_user_ids: ["ou_friend"],
  },
];

async function pollingSession(t) {
  const dir = await mkdtemp(join(tmpdir(), "haulbot-poll-delay-"));
  const cli = join(dir, "fake-cli");
  await writeFile(cli, "fake CLI is implemented by the injected runner");
  await mkdir(join(dir, "cli"));
  await writeFile(
    join(dir, "cli", "config.json"),
    JSON.stringify({
      apps: [
        {
          name: "employee-test",
          appId: "cli_1234567890abcdef",
          appSecret: "fake-secret",
        },
      ],
    }),
  );
  const state = {
    now: Date.parse("2026-12-02T06:13:12.501Z"),
    messages: [],
    calls: [],
    searches: [],
    events: [],
    onSearch: () => {},
  };
  const worker = new FeishuWorker(
    (event, data) => state.events.push({ event, data, at: Date.now() }),
    async (_command, args) => {
      state.calls.push(args);
      const value = (flag) => args[args.indexOf(flag) + 1];
      const ok = (data) => ({ ok: true, identity: "user", data });
      let result;
      if (args.includes("status")) {
        result = {
          appId: "cli_1234567890abcdef",
          identities: {
            user: {
              available: true,
              openId: "ou_owner",
              scope: REQUIRED_SCOPES.join(" "),
            },
          },
        };
      } else if (args.includes("/open-apis/authen/v1/user_info")) {
        result = ok({
          open_id: "ou_owner",
          tenant_key: "tenant_test",
          name: "Employee",
        });
      } else if (args.includes("+chat-messages-list") || args.includes("+threads-messages-list")) {
        const chat = args.includes("--chat-id") ? value("--chat-id") : "";
        const thread = args.includes("--thread") ? value("--thread") : "";
        const start = args.includes("--start") ? Date.parse(value("--start")) : 0;
        const end = args.includes("--end") ? Date.parse(value("--end")) : Infinity;
        const page = args.includes("--page-token") ? value("--page-token") : "";
        const messages = state.messages.filter((m) => (thread ? m.thread_id === thread : m.chat_id === chat) &&
          Number(m.create_time) >= start && Number(m.create_time) < end)
          .sort((a, b) => (a.create_time - b.create_time) * (value("--order") === "asc" ? 1 : -1))
          .map(m => ({ ...m, content: JSON.parse(m.body.content).text }));
        result = ok(await state.onHistory?.({ chat, thread, start, end, page, messages }) ??
          { messages, has_more: false });
      } else if (args.includes("+messages-reply") || args.includes("+messages-send")) {
        result = ok({ message_id: "om_reply" });
      } else if (args.includes("+messages-search")) {
        const start = Date.parse(value("--start"));
        const end = Date.parse(value("--end"));
        state.searches.push({ start, end, at: Date.now() });
        await state.onSearch();
        result = ok({
          messages: state.messages.filter((message) => {
            const created = Number(message.create_time);
            return (
              created <= Date.now() &&
              created >= start &&
              created < end &&
              message.chat_type === value("--chat-type") &&
              (args.includes("--chat-id")
                ? value("--chat-id").split(",").includes(message.chat_id)
                : value("--sender").split(",").includes(message.sender.id))
            );
          }),
          has_more: false,
        });
      } else {
        const path = args.find((arg) =>
          arg.startsWith("/open-apis/im/v1/messages/"),
        );
        assert.ok(
          path,
          `Unexpected fake CLI arguments: ${JSON.stringify(args)}`,
        );
        result = ok({
          items: state.messages.filter(
            (message) => message.message_id === path.split("/").pop(),
          ),
        });
      }
      return { stdout: JSON.stringify(result), stderr: "" };
    },
  );
  t.after(async () => {
    await worker.dispatch("stop");
    worker.state?.close();
    t.mock.timers.reset();
    await rm(dir, { recursive: true, force: true });
  });
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: state.now });
  t.mock.method(Math, "random", () => 0);
  await worker.configure({
    cli_path: cli,
    data_dir: dir,
    profile: "employee-test",
    routes: [
      {
        bot_id: "bot_private",
        group_chat_ids: [],
        private_user_ids: ["ou_friend"],
      },
    ],
    poll_interval_ms: 30_000,
  });
  worker.state.set("initialized", true);
  worker.state.set("cursor", state.now);
  state.worker = worker;
  state.tick = async (elapsedMs = 0) => {
    t.mock.timers.tick(elapsedMs);
    await nextTurn();
    for (let turns = 0; turns < 150; turns += 1) {
      const calls = state.calls.length;
      t.mock.timers.tick(0);
      await nextTurn();
      if (state.calls.length === calls) return;
    }
    assert.fail("Polling did not settle within the supported catchup window");
  };
  return state;
}

function pollingMessage(messageId, createdAt, peerId = "ou_friend") {
  return {
    message_id: messageId,
    chat_id: `oc_${peerId.slice(3)}`,
    chat_type: "p2p",
    msg_type: "text",
    create_time: String(createdAt),
    sender: { id: peerId, sender_type: "user" },
    body: { content: JSON.stringify({ text: messageId }) },
  };
}

function groupMessage(id, time, chat = "oc_group", sender = "ou_friend", senderType = "user") {
  return { ...pollingMessage(id, time, sender), chat_id: chat, chat_type: "group",
    sender: { id: sender, sender_type: senderType },
    mentions: [{ id: "ou_owner", name: "Employee" }] };
}

async function groupSession(t, ...groups) {
  const s = await pollingSession(t);
  s.worker.configureRoutes({ routes: [
    { bot_id: "bot_group", group_chat_ids: groups, private_user_ids: [] },
  ] });
  await s.worker.start();
  return s;
}

test("group history repairs a delayed real mention without relying on search or replaying a review", async t => {
  const s = await groupSession(t, "oc_group");
  // It appears 185s late, just after the last incremental window that includes it.
  const delayed = groupMessage("om_delayed", s.now + 29000);
  delete delayed.chat_type;
  s.messages = [delayed, { ...groupMessage("om_chatter", s.now + 2000), mentions: [] }];
  s.onHistory = ({ messages }) => ({ messages: Date.now() >= s.now + 214_000 ? messages : [] });
  for (let i = 0; i < 9; i++) await s.tick(30_000);
  assert.equal(s.worker.state.inboundStatus("om_delayed"), undefined);
  await s.tick(30_000);
  const inbound = () => s.events.filter(e => e.event === "inbound").map(e => e.data.message_id);
  assert.deepEqual(inbound(), ["om_delayed"]);
  assert.equal(s.searches.length, 0);
  assert.equal(s.worker.state.inboundStatus("om_chatter"), "completed");
  const stats = s.events.filter(e => e.event === "intake").map(e => e.data);
  assert.deepEqual(stats, [{
    source: "backfill", scanned: 2, queued: 1, window_ms: 900000,
    duplicate: 0, unmentioned: 1, manual: 0, merged: 0,
  }]);
  await s.worker.dispatch("complete", { bot_id: "bot_group", message_id: "om_delayed", outcome: "pending_reply" });
  await s.tick(60_000);
  const check = { bot_id: "bot_group", chat_id: "oc_group", tenant_key: "tenant_test", self_id: "ou_owner" };
  const result = await s.worker.dispatch("group.reconcile", check);
  assert.equal(result.queued, 0);
  assert.equal(s.worker.state.inboundStatus("om_delayed"), "pending_reply");
  assert.deepEqual(inbound(), ["om_delayed"]);
  for (const changed of [{ bot_id: "other" }, { chat_id: "oc_other" }, { self_id: "ou_other" }, { tenant_key: "other" }])
    await assert.rejects(s.worker.dispatch("group.reconcile", { ...check, ...changed }), { code: "CHAT_NOT_ALLOWED" });
});

test("a missing history page retains only that group's cursor and a retry consumes both pages once", async t => {
  const s = await groupSession(t, "oc_group", "oc_other");
  s.messages = [groupMessage("om_first", s.now + 1), groupMessage("om_second", s.now + 25000),
    groupMessage("om_other", s.now + 2000, "oc_other")];
  s.onHistory = ({ chat, page, messages }) => chat === "oc_group" ?
    (page ? { messages: messages.slice(1) } :
      { messages: messages.slice(0, 1), has_more: true, page_token: "" }) : undefined;
  await s.tick(30_000);
  assert.equal(s.worker.state.inboundStatus("om_first"), undefined);
  assert.equal(s.worker.state.inboundStatus("om_other"), "dispatched");
  assert.equal(s.worker.state.get("group:oc_group").cursor, s.now);
  assert.equal(s.worker.state.get("group:oc_other").cursor, s.now + 30000);
  s.onHistory = ({ chat, page, messages }) => chat === "oc_group" ?
    (page ? { messages: messages.slice(1) } :
      { messages: messages.slice(0, 1), has_more: true, page_token: "next" }) : undefined;
  await s.tick(30_000);
  assert.equal(s.worker.state.inboundStatus("om_first"), "dispatched");
  assert.equal(s.worker.state.inboundStatus("om_second"), "pending");
  assert.equal(s.worker.state.get("group:oc_group").cursor, Date.now());
});

test("a failed first scan keeps the original cutoff while another group starts normally", async t => {
  const s = await pollingSession(t);
  s.worker.state.set("initialized", false);
  s.worker.configureRoutes({ routes: [
    { bot_id: "bot_group", group_chat_ids: ["oc_group", "oc_other"], private_user_ids: [] },
  ] });
  t.mock.timers.tick(60000);
  const started = Date.now();
  s.messages = [groupMessage("om_old", started - 1000)];
  s.onHistory = ({ chat }) => chat === "oc_group" ? { messages: [], has_more: true } : undefined;
  await s.worker.start();
  assert.equal(s.worker.state.get("group:oc_group").since, started);
  assert.equal(s.worker.state.get("group:oc_group").cursor, undefined);
  s.onHistory = null;
  s.messages.push(groupMessage("om_new", started + 1000));
  await s.tick(30000);
  assert.equal(s.worker.state.inboundStatus("om_old"), "completed");
  assert.equal(s.worker.state.inboundStatus("om_new"), "dispatched");
  assert.deepEqual(s.events.filter(e => e.event === "inbound").map(e => e.data.message_id), ["om_new"]);
});

test("a failed group upgrade retains the shared starting point across private catchup and restart", async t => {
  const s = await pollingSession(t);
  const cursor = s.now - 3 * 3600000;
  const config = { ...s.worker.config, routes: defaultRoutes };
  const route = { bot_id: "bot_test", reply_mode: "smart", activated_at: cursor - 60000 };
  s.worker.state.set("route_activations", { oc_allowed: route, ou_friend: route });
  s.worker.state.set("cursor", cursor);
  s.messages = [groupMessage("om_waiting", cursor + 1000, "oc_allowed")];
  s.onHistory = () => ({ messages: [], has_more: true });
  await s.worker.configure(config);
  await s.worker.start();
  await s.tick();
  assert.equal(s.worker.state.get("cursor"), s.now);
  assert.equal(s.worker.state.inboundStatus("om_waiting"), undefined);
  await s.worker.dispatch("stop");
  s.onHistory = null;
  await s.worker.configure(config);
  await s.worker.start();
  await s.tick();
  assert.equal(s.worker.state.inboundStatus("om_waiting"), "dispatched");
  assert.equal(s.events.filter(e => e.event === "inbound").length, 1);
});

test("scheduled and periodic group reads share the same failure backoff", async t => {
  const s = await groupSession(t, "oc_group");
  const check = { bot_id: "bot_group", chat_id: "oc_group", tenant_key: "tenant_test", self_id: "ou_owner" };
  const reconcile = () => s.worker.dispatch("group.reconcile", check);
  const attempts = [];
  s.onHistory = () => {
    attempts.push(Date.now());
    return { messages: [], has_more: true };
  };
  t.mock.timers.setTime(s.now + 31000);
  await assert.rejects(reconcile(), { code: "INCOMPLETE_SEARCH" });
  await assert.rejects(reconcile(), { code: "RETRY_LATER" });
  await s.worker.poll(s.worker.generation);
  assert.equal(attempts.length, 1);
  s.onHistory = null;
  t.mock.timers.setTime(Date.now() + 30000);
  assert.equal((await reconcile()).scanned, 0);
  assert.equal(s.worker.pollDelays.size, 0);
});

test("a scheduled check and polling serialize, merge short consecutive mentions and skip unmentioned chatter", async t => {
  const s = await groupSession(t, "oc_group");
  s.messages = [
    groupMessage("om_part1", s.now + 100),
    groupMessage("om_part2", s.now + 2000),
    { ...groupMessage("om_chatter", s.now + 2100), mentions: [] },
    groupMessage("om_part3", s.now + 2300),
  ];
  const check = { bot_id: "bot_group", chat_id: "oc_group", tenant_key: "tenant_test", self_id: "ou_owner" };
  t.mock.timers.tick(30000);
  const results = await Promise.all([s.worker.dispatch("group.reconcile", check), s.worker.dispatch("group.reconcile", check)]);
  await s.tick();
  assert.equal(results[1].reused, true);
  const incoming = () => s.events.filter(e => e.event === "inbound").map(e => e.data);
  assert.deepEqual(incoming().map(m => m.message_id), ["om_part2"]);
  assert.deepEqual(incoming()[0].preceding, [s.messages[0].body.content]);
  assert.equal(s.worker.state.inboundStatus("om_part1"), "completed");
  await s.worker.dispatch("complete", { bot_id: "bot_group", message_id: "om_part2", outcome: "completed" });
  assert.deepEqual(incoming().map(m => m.message_id), ["om_part2", "om_part3"]);
  assert.equal(incoming()[1].preceding, undefined);
  assert.equal(s.worker.state.inboundStatus("om_chatter"), "completed");
});

test("a configured quiet window batches one conversation and resets on new messages", async t => {
  const s = await pollingSession(t);
  s.worker.configureRoutes({ routes: [{
    bot_id: "bot_group", group_chat_ids: ["oc_group"], private_user_ids: [],
    reply_delay_seconds: 60,
  }] });
  await s.worker.start();
  s.messages = [groupMessage("om_a1", s.now + 1000, "oc_group", "ou_a")];
  await s.tick(30_000);
  assert.deepEqual(s.events.filter(e => e.event === "inbound"), []);
  s.messages.push(
    groupMessage("om_b1", s.now + 31_000, "oc_group", "ou_b"),
    groupMessage("om_a2", s.now + 32_000, "oc_group", "ou_a"),
  );
  await s.tick(30_000);
  assert.deepEqual(s.events.filter(e => e.event === "inbound"), []);
  await s.tick(59_999);
  assert.deepEqual(s.events.filter(e => e.event === "inbound"), []);
  await s.tick(1);
  const inbound = s.events.filter(e => e.event === "inbound").map(e => e.data);
  assert.deepEqual(inbound.map(item => item.message_id), ["om_a2"]);
  assert.deepEqual(inbound[0].batch_message_ids, ["om_a1", "om_b1", "om_a2"]);
  for (const id of inbound[0].batch_message_ids)
    assert.equal(s.worker.state.inboundStatus(id), "dispatched");
  await s.worker.dispatch("complete", {
    bot_id: "bot_group", message_id: "om_a2", outcome: "completed",
  });
  for (const id of inbound[0].batch_message_ids)
    assert.equal(s.worker.state.inboundStatus(id), "completed");
});

test("unmentioned messages require a smart route's own group", async t => {
  const s = await pollingSession(t);
  const route = { ...defaultRoutes[0], unmentioned_group_ids: ["oc_allowed"] };
  for (const change of [
    { reply_mode: "auto" }, { reply_mode: "off" },
    { unmentioned_group_ids: "oc_allowed" },
    { unmentioned_group_ids: ["oc_other"] },
    { unmentioned_group_ids: ["ou_friend"] },
    { unmentioned_group_ids: ["oc_allowed", "oc_allowed"] },
  ]) {
    await assert.rejects(
      s.worker.dispatch("routes.configure", { routes: [{ ...route, ...change }] }),
      { code: "INVALID_CONFIG" },
    );
  }
  await s.worker.configure({ ...s.worker.config, routes: [route] });
  await s.worker.start();
  s.messages = [{ ...groupMessage("om_plain", s.now + 1000, "oc_allowed"), mentions: [] }];
  await s.tick(30000);
  assert.equal(s.worker.state.inboundStatus("om_plain"), "dispatched");
  const receipt = await s.worker.dispatch("send", {
    bot_id: "bot_test", chat_id: "oc_allowed", thread_id: "", kind: "text",
    reply_to: "om_plain", inbound_id: "om_plain", text: "answer", idempotency_key: "test",
  });
  assert.equal(receipt.message_id, "om_reply");
  assert.equal(s.calls.filter(args => args.includes("+messages-reply")).length, 1);
});

test("external Feishu bot messages use the same inbound path as user messages", async t => {
  const s = await groupSession(t, "oc_group");
  s.messages = [
    groupMessage("om_bot", s.now + 1000, "oc_group", "cli_other", "bot"),
    { ...groupMessage("om_system", s.now + 2000, "oc_group", "system", "system") },
  ];
  await s.tick(30000);
  await s.tick(0);
  const incoming = s.events.filter(e => e.event === "inbound").map(e => e.data);
  assert.deepEqual(incoming.map(message => message.message_id), ["om_bot"]);
  assert.equal(incoming[0].sender_type, "bot");
  assert.equal(s.worker.state.inboundStatus("om_system"), "completed");
});

test("unmentioned intake starts at opt-in, stays separate from mentions and stops on removal", async t => {
  const s = await groupSession(t, "oc_group", "oc_other");
  const route = s.worker.config.routes[0];
  const select = ids => s.worker.dispatch("routes.configure", {
    routes: [{ ...route, unmentioned_group_ids: ids }],
  });
  const plain = (id, time, chat) => ({ ...groupMessage(id, s.now + time, chat), mentions: [] });
  const complete = message_id => s.worker.dispatch("complete", {
    bot_id: "bot_group", message_id, outcome: "completed",
  });
  const incoming = () => s.events.filter(e => e.event === "inbound").map(e => e.data);
  await s.tick(5000);
  await select(["oc_group"]);
  s.messages = [
    plain("om_old", 1000), groupMessage("om_first", s.now + 4500),
    plain("om_plain", 5100), groupMessage("om_last", s.now + 5200),
    plain("om_other", 5300, "oc_other"),
    { ...plain("om_file", 5400), msg_type: "file" },
    { ...plain("om_addressed", 5500), mentions: [{ id: "ou_else" }] },
    plain("om_pending", 5600),
  ];
  await s.tick(5000);
  await select(["oc_group"]);
  await s.tick(20000);
  assert.deepEqual(incoming().map(m => m.message_id), ["om_first"]);
  await complete("om_first");
  assert.equal(incoming()[1]?.message_id, "om_plain");
  assert.deepEqual(incoming()[1].mentions, []);
  await complete("om_plain");
  assert.equal(incoming()[2]?.message_id, "om_last");
  assert.ok(incoming().every(m => !m.preceding));
  assert.equal(s.worker.state.inboundStatus("om_pending"), "pending");
  await select([]);
  assert.equal(s.worker.state.inboundStatus("om_pending"), "cancelled");
  await complete("om_last");
  s.messages.push(plain("om_revoked", 31000), groupMessage("om_after", s.now + 32000));
  await s.tick(30000);
  assert.deepEqual(incoming().map(m => m.message_id), ["om_first", "om_plain", "om_last", "om_after"]);
  for (const id of ["om_old", "om_file", "om_addressed", "om_other", "om_revoked"])
    assert.equal(s.worker.state.inboundStatus(id), "completed");
});

for (const change of ["owner reply", "rule removal"]) {
  test("unmentioned reply stops at the final check on " + change, async t => {
    const s = await groupSession(t, "oc_group");
    const route = s.worker.config.routes[0];
    s.worker.configureRoutes({ routes: [{ ...route, unmentioned_group_ids: ["oc_group"] }] });
    s.messages = [{ ...groupMessage("om_plain", s.now + 1000), mentions: [] }];
    await s.tick(30000);
    assert.equal(s.worker.state.inboundStatus("om_plain"), "dispatched");
    if (change === "owner reply") {
      s.messages.push({ ...groupMessage("om_owner", Date.now() + 1000, "oc_group", "ou_owner"),
        mentions: [], parent_id: "om_plain" });
    } else {
      s.onHistory = () => { s.worker.configureRoutes({ routes: [route] }); };
    }
    await assert.rejects(s.worker.dispatch("send", {
      bot_id: "bot_group", chat_id: "oc_group", thread_id: "", kind: "text",
      reply_to: "om_plain", inbound_id: "om_plain", text: "answer", idempotency_key: "test",
    }), { code: change === "owner reply" ? "HUMAN_TAKEOVER" : "DELIVERY_CANCELLED" });
    assert.ok(!s.calls.some(args => args.includes("+messages-reply")));
  });
}

test("an owner reading a group can distinguish same-name senders for a mention", async t => {
  const s = await groupSession(t, "oc_group");
  s.messages = [
    { ...groupMessage("om_first", s.now), sender: { id: "ou_first", name: "Alex" } },
    { ...groupMessage("om_second", s.now + 1), sender: { id: "ou_second", name: "Alex" } },
    { ...groupMessage("om_app", s.now + 2), sender: { id: "cli_app", name: "App" } },
  ];
  const { items } = await s.worker.dispatch("tool.messages", { chat_id: "oc_group" });
  assert.deepEqual(items.map(m => [m.message_id, m.sender, m.sender_id]), [
    ["om_app", "App", undefined],
    ["om_second", "Alex", "ou_second"],
    ["om_first", "Alex", "ou_first"],
  ]);
});

test("only a dispatched inbound can read its own topic and route changes discard late results", async t => {
  const s = await groupSession(t, "oc_group", "oc_other");
  const topic = (id, time, options = {}) => ({
    ...groupMessage(id, s.now + time), thread_id: "omt_topic", ...options,
  });
  s.messages = [
    topic("om_history", 100, { mentions: [] }),
    topic("om_other_chat", 200, { chat_id: "oc_other", mentions: [] }),
    topic("om_other_thread", 300, { thread_id: "omt_other", mentions: [] }),
    topic("om_deleted", 400, { deleted: true }),
    topic("om_in", 500),
  ];
  await s.tick(30000);
  const source = s.events.find(e => e.event === "inbound").data;
  assert.deepEqual(source.recent.map(m => m.message_id), ["om_history"]);
  const input = { bot_id: "bot_group", message_id: "om_in", limit: 13 };
  const read = params => s.worker.dispatch("reply.context", { ...input, ...params });
  const result = await read({ chat_id: "oc_other", thread_id: "omt_other" });
  assert.deepEqual(result.items.map(m => m.message_id), ["om_in", "om_history"]);
  assert.ok(result.items.every(m => m.same_sender && !m.mine));
  assert.ok(result.items.every(m => !("sender_id" in m)));
  assert.ok(s.calls.at(-1).includes("omt_topic") && s.calls.at(-1).includes("13"));
  for (const params of [{ bot_id: "other" }, { message_id: "om_history" }])
    await assert.rejects(read(params), { code: "INBOUND_NOT_ACTIVE" });
  s.onHistory = () => { s.worker.configureRoutes({ routes: [] }); };
  await assert.rejects(read(), { code: "INBOUND_NOT_ACTIVE" });
});

test("an owner's quoted answer suppresses even a later visible original mention", async t => {
  const s = await groupSession(t, "oc_group", "oc_other");
  const answer = { ...groupMessage("om_answer", s.now + 3000, "oc_group", "ou_owner"),
    mentions: [], parent_id: "om_original" };
  s.messages = [answer];
  await s.tick(30000);
  s.messages.unshift(groupMessage("om_original", s.now + 1000));
  await s.tick(30000);
  assert.equal(s.worker.state.inboundStatus("om_original"), "answered");
  assert.equal(s.events.filter(e => e.event === "inbound").length, 0);
});

test("an inbox send reads back member IDs only on its own confirmed group message", async t => {
  const s = await groupSession(t, "oc_group");
  const send = (key, verify = true) => s.worker.dispatch("send", {
    bot_id: "bot_group", chat_id: "oc_group", kind: "text", idempotency_key: key,
    text: '<at user_id="ou_member"></at> hello', ...(verify && { verify_mentions: true }),
  });
  const sent = groupMessage("om_reply", s.now, "oc_group", "ou_owner");
  sent.mentions = [{ id: "ou_member", id_type: "open_id", key: "@_user_1" }];
  assert.deepEqual(await send("direct", false), { message_id: "om_reply", identity: "user" });
  assert.ok(!s.calls.some(args => args.includes("/open-apis/im/v1/messages/om_reply")));
  for (const [key, row, expected] of [
    ["absent", null, []],
    ["plain", { ...sent, mentions: [] }, []],
    ["other", { ...sent, chat_id: "oc_other" }, []],
    ["sender", { ...sent, sender: { id: "ou_other" } }, []],
    ["wrong", { ...sent, mentions: [{ id: "ou_other" }] }, ["ou_other"]],
    ["confirmed", sent, ["ou_member"]],
  ]) {
    s.messages = row ? [row] : [];
    const result = await send(key);
    assert.deepEqual(result.mention_ids, expected);
    assert.equal(result.message_id, "om_reply");
    assert.equal(s.worker.state.outbound(key).status, "confirmed");
  }
  await send("plain");
  assert.equal(s.calls.filter(args => args.includes("+messages-send")).length, 7);
});

test("a group-wide mention needs confirmation on the actual sent message", async t => {
  const s = await groupSession(t, "oc_group");
  const send = key => s.worker.dispatch("send", {
    bot_id: "bot_group", chat_id: "oc_group", kind: "text", idempotency_key: key,
    text: '<at user_id="all">所有人</at> breakfast',
  });
  const sent = groupMessage("om_reply", s.now, "oc_group", "ou_owner");
  sent.mentions = [{ id: "all", key: "@_all" }];
  for (const [key, row, expected] of [
    ["absent", null, false],
    ["plain", { ...sent, mentions: [] }, false],
    ["other", { ...sent, chat_id: "oc_other" }, false],
    ["sender", { ...sent, sender: { id: "ou_other" } }, false],
    ["confirmed", sent, true],
  ]) {
    s.messages = row ? [row] : [];
    const result = await send(key);
    assert.equal(result.mention_all, expected);
    assert.equal(result.message_id, "om_reply");
    assert.equal(s.worker.state.outbound(key).status, "confirmed");
  }
  assert.equal((await send("confirmed")).mention_all, true);
  assert.equal(s.calls.filter(args => args.includes("+messages-send")).length, 5);
});

for (const change of ["correction", "removed", "owner", "review", "unrelated"]) {
  test("delivery rechecks the live discussion before sending: " + change, async t => {
    const s = await groupSession(t, "oc_group");
    s.messages = [groupMessage("om_in", s.now + 1000)];
    await s.tick(30000);
    const params = { bot_id: "bot_group", chat_id: "oc_group", thread_id: "", text: "answer" };
    const response = { ...groupMessage("om_update", Date.now() + 1000), mentions: [] };
    if (change === "owner") {
      response.sender.id = "ou_owner";
      response.parent_id = "om_in";
    } else if (change === "unrelated") response.sender.id = "ou_else";
    if (change === "removed") s.messages = [];
    else s.messages.push(response);
    const send = () => s.worker.dispatch("send", {
      ...params, kind: "text", reply_to: "om_in", inbound_id: "om_in", idempotency_key: "test",
    });
    if (change === "review") {
      await s.worker.dispatch("complete", { bot_id: "bot_group", message_id: "om_in", outcome: "pending_reply" });
      await assert.rejects(s.worker.dispatch("reply.decide", { ...params, message_id: "om_in", action: "send" }),
        { code: "REPLY_CHANGED" });
      assert.equal(s.worker.state.inboundStatus("om_in"), "pending_reply");
    } else if (change === "unrelated") {
      assert.equal((await send()).message_id, "om_reply");
    } else {
      await assert.rejects(send(), { code: change === "owner" ? "HUMAN_TAKEOVER" : "REPLY_CHANGED" });
      assert.equal(s.worker.state.inboundStatus("om_in"), change === "owner" ? "answered" : "dispatched");
    }
    assert.equal(s.calls.filter(args => args.includes("+messages-reply")).length, change === "unrelated" ? 1 : 0);
  });
}

async function rateLimitReply(s, initial, t) {
  const cli = s.worker.cli.bind(s.worker);
  s.worker.cli = async (args, options) => {
    if (args.includes("+messages-reply")) throw Object.assign(new Error("rate"), { code: "RATE_LIMITED" });
    return cli(args, options);
  };
  await assert.rejects(s.worker.dispatch("send", initial), { code: "RATE_LIMITED" });
  s.worker.cli = cli;
  t.mock.timers.tick(1500);
  await s.worker.retryDeliveries();
  assert.equal(s.worker.state.outbound(initial.idempotency_key).status, "pending");
  assert.equal(s.worker.state.inboundStatus(initial.inbound_id), "dispatched");
  await s.worker.dispatch("complete", { bot_id: initial.bot_id, message_id: initial.inbound_id, outcome: "failed" });
  assert.equal(s.worker.state.inboundStatus(initial.inbound_id), "awaiting_delivery");
}

for (const [reason, status] of [
  ["takeover", "cancelled"], ["authorization", "cancelled"], ["expired", "uncertain"],
  ["answered", "answered"], ["success", "completed"],
]) {
  test("a rate-limited reply settles its incoming message on retry: " + reason, async t => {
    const s = await groupSession(t, "oc_group");
    s.messages = [groupMessage("om_in", s.now + 1000)];
    await s.tick(30000);
    await rateLimitReply(s, {
      bot_id: "bot_group", chat_id: "oc_group", kind: "text", text: "reply",
      reply_to: "om_in", inbound_id: "om_in", idempotency_key: "test",
    }, t);
    const { state } = s.worker;
    if (reason === "takeover") state.set("takeover:oc_group", true);
    if (reason === "authorization") s.worker.checkAccount = async () => {
      throw Object.assign(new Error("expired"), { code: "AUTH_REQUIRED" });
    };
    if (reason === "answered") state.manualReply({ chat_id: "oc_group", parent_id: "om_in" });
    t.mock.timers.tick(reason === "expired" ? 3500000 : 1500);
    await s.worker.retryDeliveries();
    assert.equal(state.inboundStatus("om_in"), status);
    assert.equal(state.outbound("test").status,
      reason === "success" ? "confirmed" : reason === "expired" ? "uncertain" : "cancelled");
    assert.equal(state.dueSends().length, 0);
    assert.equal(s.calls.filter(args => args.includes("+messages-reply")).length, reason === "success" ? 1 : 0);
  });
}

for (const delayed of [false, true]) {
  test("an owner can answer a corrected question once, even after rate limiting: " + delayed, async t => {
    const s = await groupSession(t, "oc_group");
    s.messages = [groupMessage("om_in", s.now + 1000)];
    await s.tick(30000);
    const params = { bot_id: "bot_group", chat_id: "oc_group", thread_id: "" };
    const initial = { ...params, kind: "text", text: "draft", reply_to: "om_in",
      inbound_id: "om_in", idempotency_key: "test" };
    const correction = id => s.messages.push({ ...groupMessage(id, Date.now() + s.messages.length), mentions: [] });
    if (delayed) {
      await rateLimitReply(s, initial, t);
      correction("om_first");
      t.mock.timers.tick(1500);
      await s.worker.retryDeliveries();
      const returned = s.events.filter(e => e.event === "inbound");
      assert.equal(returned.length, 2);
      assert.ok(returned[1].data.review);
    } else {
      correction("om_first");
      await assert.rejects(s.worker.dispatch("send", initial), { code: "REPLY_CHANGED" });
    }
    assert.equal(s.worker.state.inboundStatus("om_in"), "dispatched");
    await s.worker.dispatch("complete", { ...params, message_id: "om_in", outcome: "pending_reply" });
    const state = async () => (await s.worker.dispatch("reply.states", { ...params, ids: ["om_in"] })).om_in;
    const send = (revision, text) => s.worker.dispatch("reply.decide", {
      ...params, action: "send", message_id: "om_in", revision, text,
    });
    const first = await state();
    assert.ok(first.revision);
    assert.deepEqual(first.changes, ["om_first"]);
    await assert.rejects(send(undefined, "stale"), { code: "REPLY_CHANGED" });
    correction("om_second");
    await assert.rejects(send(first.revision, "first answer"), { code: "REPLY_CHANGED" });
    const second = await state();
    assert.notEqual(second.revision, first.revision);
    assert.deepEqual(second.changes, ["om_second"]);
    await assert.rejects(send(first.revision, "stale answer"), { code: "REPLY_CHANGED" });
    assert.equal((await send(second.revision, "revised answer")).message_id, "om_reply");
    await assert.rejects(send(second.revision, "duplicate"), { code: "INBOUND_NOT_ACTIVE" });
    assert.equal(await state(), "completed");
    assert.equal(s.calls.filter(args => args.includes("+messages-reply")).length, 1);
    assert.equal(s.worker.state.dueSends().length, 0);
  });
}

for (const cursorAgeMs of [0, 3 * 60 * 60_000]) {
  test(`polling a ${
    cursorAgeMs / 60_000
  }-minute-old saved cursor delivers a newly enabled private peer within one interval`, async (t) => {
    const s = await pollingSession(t);
    const createdAt = s.now + 27_471;
    s.messages = [pollingMessage("om_new_private", createdAt)];
    s.worker.state.set("cursor", s.now - cursorAgeMs);
    await s.worker.start();
    await s.tick();
    for (let polls = 0; polls < 30; polls += 1) {
      await s.tick(30_000);
      if (s.events.some(({ event }) => event === "inbound")) break;
    }
    const inbound = s.events.find(({ event }) => event === "inbound");
    assert.ok(
      inbound,
      "The post-activation private message must reach the Agent",
    );
    assert.equal(inbound.data.message_id, "om_new_private");
    assert.ok(
      inbound.at - createdAt <= 30_000,
      `Private message waited ${inbound.at - createdAt}ms across ${
        s.searches.length
      } search windows; expected at most 30000ms`,
    );
  });
}

test("polling a completed current window waits normally despite elapsed CLI time", async (t) => {
  const s = await pollingSession(t);
  s.onSearch = () => t.mock.timers.setTime(Date.now() + 1_000);
  await s.worker.start();
  await s.tick();
  assert.equal(s.searches.length, 1);
  await s.tick(29_999);
  assert.equal(s.searches.length, 1);
  await s.tick(1);
  assert.equal(s.searches.length, 2);
  assert.equal(s.searches[1].at - s.searches[0].at, 31_000);
});

test("polling a failed catchup window retains its cursor and backs off before retrying", async (t) => {
  const s = await pollingSession(t);
  s.worker.state.set("cursor", s.now - 3 * 60 * 60_000);
  s.onSearch = () => {
    if (s.searches.length === 2) throw new Error("Temporary fake CLI failure");
  };
  await s.worker.start();
  const cursor = s.worker.state.get("cursor");
  await s.tick();
  assert.equal(s.searches.length, 2);
  assert.equal(s.worker.state.get("cursor"), cursor);
  assert.ok(s.events.some(({ event }) => event === "status"));
  await s.tick(29_999);
  assert.equal(s.searches.length, 2);
  await s.tick(1);
  assert.ok(s.searches.length > 2);
  assert.equal(s.searches[2].at - s.searches[1].at, 30_000);
  assert.equal(s.searches[2].start, s.searches[1].start);
});

test("polling catchup preserves chronological history and excludes messages before a peer's activation", async (t) => {
  const s = await pollingSession(t);
  t.mock.timers.setTime(s.now + 3 * 60 * 60_000);
  s.worker.configureRoutes({
    routes: [
      {
        bot_id: "bot_private",
        group_chat_ids: [],
        private_user_ids: ["ou_friend", "ou_new"],
      },
    ],
  });
  s.messages = [
    pollingMessage("om_recent", Date.now() - 60_000),
    pollingMessage("om_old_second", s.now + 20 * 60_000),
    pollingMessage("om_old_first", s.now + 10 * 60_000),
    pollingMessage("om_before_activation", s.now + 30 * 60_000, "ou_new"),
    pollingMessage("om_new_peer", Date.now() + 27_471, "ou_new"),
  ];
  await s.worker.start();
  await s.tick();
  const inboundIds = () =>
    s.events
      .filter(({ event }) => event === "inbound")
      .map(({ data }) => data.message_id);
  assert.deepEqual(inboundIds(), ["om_old_first"]);
  for (const messageId of ["om_old_first", "om_old_second", "om_recent"]) {
    assert.equal(s.worker.state.inboundStatus(messageId), "dispatched");
    await s.worker.dispatch("complete", {
      bot_id: "bot_private",
      message_id: messageId,
      outcome: "completed",
    });
  }
  assert.deepEqual(inboundIds(), [
    "om_old_first",
    "om_old_second",
    "om_recent",
  ]);
  assert.equal(
    s.worker.state.inboundStatus("om_before_activation"),
    "completed",
  );
  await s.tick(30_000);
  assert.deepEqual(inboundIds(), [
    "om_old_first",
    "om_old_second",
    "om_recent",
    "om_new_peer",
  ]);
});

for (const reason of ["stopped", "superseded"]) {
  test(`polling catchup launches no further searches after its generation is ${reason}`, async (t) => {
    const s = await pollingSession(t);
    s.worker.state.set("cursor", s.now - 3 * 60 * 60_000);
    await s.worker.start();
    if (reason === "stopped") await s.worker.dispatch("stop");
    else s.worker.generation += 1;
    await s.tick();
    await s.tick(60_000);
    assert.equal(s.searches.length, 1);
  });
}

test("polling rebaselines after a gap greater than 24 hours", async (t) => {
  const s = await pollingSession(t);
  const cursor = s.now - 86_400_001;
  s.worker.state.set("cursor", cursor);
  s.messages.push(pollingMessage("om_stale", s.now - 60_000));
  const source = { chat_id: "oc_friend", chat_type: "p2p", peer_id: "ou_friend" };
  s.worker.state.add({
    ...source,
    message_id: "om_backlog",
    bot_id: "bot_private",
    activation_at: s.worker.routeFor(source).activated_at,
  });
  await s.worker.start();
  const rebased = s.worker.state.get("cursor");
  await s.tick();
  assert.equal(s.worker.state.inboundStatus("om_backlog"), "cancelled");
  assert.equal(s.worker.running, true);
  assert.equal(s.worker.status().status, "running");
  assert.ok(rebased > cursor + 86_400_000);
  assert.ok(s.searches.every(({ start }) => start >= rebased - 901_000));
  assert.equal(s.events.filter(({ event }) => event === "inbound").length, 0);
  const warning = s.events.find(({ event }) => event === "warning");
  assert.match(
    warning.data.message,
    new RegExp(`from ${new Date(cursor).toISOString()} to ${new Date(rebased).toISOString()} and cancelled 1 pending messages`),
  );
});

async function session(t, initial = {}) {
  const dir = await mkdtemp(join(tmpdir(), "haulbot-feishu-worker-"));
  const cli = join(dir, "fake-cli");
  const fixture = join(dir, "fixture.json");
  const log = join(dir, "calls.ndjson");
  const bootstrap = join(dir, "worker-test.mjs");
  await writeFile(
    bootstrap,
    `import {serve} from ${JSON.stringify(pathToFileURL(main).href)};
import {FeishuWorker} from ${JSON.stringify(
      new URL("./transport.mjs", import.meta.url).href,
    )};
import {runBufferedProcess} from ${JSON.stringify(
      new URL("./process-runner.mjs", import.meta.url).href,
    )};
serve(new FeishuWorker((event,data)=>process.stdout.write(JSON.stringify({event,data})+'\\n'),(command,args,options)=>runBufferedProcess(process.execPath,[command,...args],options)));
`,
  );
  await writeFile(fixture, JSON.stringify({ messages: [], ...initial }));
  await writeFile(
    cli,
    `#!/usr/bin/env node
const fs = require('node:fs');
const args = process.argv.slice(2);
if (!args[0].startsWith('--profile=')) throw new Error('Expected the fixed leading profile');
const state = JSON.parse(fs.readFileSync(${JSON.stringify(fixture)}, 'utf8'));
fs.appendFileSync(${JSON.stringify(log)}, JSON.stringify(args)+'\\n');
const value = flag => args[args.indexOf(flag)+1];
const ok = data => console.log(JSON.stringify({ok:true,identity:'user',data}));
if (args.includes('config')) {
 const secret=fs.readFileSync(0,'utf8');
 if(secret!=='fake-secret\\n'||state.fail_config_before_save){console.error('fake-secret initialization failed');process.exit(1);}
 const configDir=process.env.LARKSUITE_CLI_CONFIG_DIR;
 fs.mkdirSync(configDir,{recursive:true});
 fs.writeFileSync(require('node:path').join(configDir,'config.json'),JSON.stringify({apps:[{name:value('--name'),appId:value('--app-id'),appSecret:'keychain-reference',brand:'feishu'}]}));
 if(state.fail_config_after_save){console.error('fake-secret probe failed');process.exit(1);}
 console.log('{}');
} else if (args.includes('status')) { if(state.hang_status){fs.writeFileSync(${JSON.stringify(
      join(dir, "cli-pid"),
    )},String(process.pid));setInterval(()=>{},1000);} else {const config=JSON.parse(fs.readFileSync(require('node:path').join(process.env.LARKSUITE_CLI_CONFIG_DIR,'config.json'),'utf8'));const app=config.apps.find(app=>app.name===args[0].slice('--profile='.length));console.log(JSON.stringify({appId:app?.appId,identity:state.unauthorized?'none':'user',identities:{user:{available:!state.unauthorized,openId:'ou_owner',scope:state.scopes??${JSON.stringify(
      scopes,
    )}}}}));} }
else if (args.includes('login')) {
 const finish=()=>{
  if(args.includes('--no-wait')) {
   state.requestedScopes=value('--scope');
   fs.writeFileSync(${JSON.stringify(fixture)},JSON.stringify(state));
   console.log(JSON.stringify({verification_url:'https://accounts.feishu.cn/verify',device_code:'fake-device',expires_in:600}));
   return;
  }
  state.unauthorized=false;
  fs.writeFileSync(${JSON.stringify(fixture)},JSON.stringify(state));
  const grantedScope=state.scopes??${JSON.stringify(scopes)};
  const requested=(state.requestedScopes||'').split(' ').filter(Boolean);
  const granted=grantedScope.split(' ').filter(Boolean);
  const missing=requested.filter(scope=>!granted.includes(scope));
  console.log(JSON.stringify({event:'authorization_complete',user_open_id:'ou_owner',user_name:'Employee',scope:grantedScope,requested,granted,missing,...(missing.length?{warning:{type:'missing_scope',hint:'Some permissions were not granted'}}:{})}));
  if(missing.length)process.exitCode=1;
 };
 if(state.delay_auth_ms&&!args.includes('--no-wait'))setTimeout(finish,state.delay_auth_ms);else finish();
}

else if (args.includes('/open-apis/authen/v1/user_info')) {const finish=()=>ok({open_id:state.owner||'ou_owner',tenant_key:state.tenant||'tenant_one',name:'Employee'});if(state.delay_user_info_ms)setTimeout(finish,state.delay_user_info_ms);else finish();}
else if (state.read_responses && (['drive','docs','minutes','vc','note','wiki'].includes(args[1]) || args.some(arg=>arg.startsWith('/open-apis/wiki/')||Object.hasOwn(state.read_responses,arg)))) {
 const commandKey=args.slice(1,3).join(' ');
 // Raw Wiki API paths: the personal library alias, and per-space node listings.
 const wikiNodes=args.map(arg=>/^[/]open-apis[/]wiki[/]v2[/]spaces[/]([0-9A-Za-z_]+)[/]nodes$/.exec(arg)).find(Boolean);
 const wikiLibrary=args.includes('/open-apis/wiki/v2/spaces/my_library');
 const key=wikiNodes?'wiki nodes':wikiLibrary?'wiki library':Object.hasOwn(state.read_responses,commandKey)?commandKey:args.find(arg=>Object.hasOwn(state.read_responses,arg));
 const spec=wikiLibrary&&!Object.hasOwn(state.read_responses,key)?{space:{space_id:'7000'}}:state.read_responses[key];
 const params=args.includes('--params')?JSON.parse(value('--params')):{};
 const scope=wikiNodes?wikiNodes[1]+'/'+(params.parent_node_token||''):(params.folder_token||'');
 const pageToken=args.includes('--page-token')?value('--page-token'):(params.page_token||'');
 const response=spec?.__pages?spec.__pages[scope+':'+pageToken]:spec;
 if(response?.hang_read)setInterval(()=>{},1000);
 if(response?.transient_error){console.log(JSON.stringify({ok:false,error:{type:'network',subtype:'transport',message:response.transient_error}}));process.exit(1);}
 if(response?.resource_error){console.log(JSON.stringify({ok:false,error:{type:'api',subtype:'not_found',message:response.resource_error}}));process.exit(1);}
 if(response?.credential_error){console.log(JSON.stringify({ok:false,error:{type:'authentication',message:'Unauthorized: employee credential expired'}}));process.exit(1);}
 if(!response || response.error){console.log(JSON.stringify({ok:false,error:{type:'authorization',subtype:'permission_denied',message:'fake-secret permission denied'}}));process.exit(1);}
 // Unless a fixture states otherwise, discovered documents were edited inside the test window.
 for(const file of response.files||[]) if(!('modified_time' in file)) file.modified_time='1136160000';
 for(const row of response.results||[]) if(row.result_meta&&!('update_time' in row.result_meta)) row.result_meta.update_time='1136160000';
 if(response.__transcript){const path=require('node:path');const output=path.resolve(args.includes('--output')?value('--output'):path.join(value('--output-dir'),'transcript.txt'));fs.mkdirSync(path.dirname(output),{recursive:true});fs.writeFileSync(output,response.__transcript);delete response.__transcript;if(response.minutes)response.minutes[0].artifacts.transcript_file=output;else response.transcript_file=output;}
 ok(response);
}
else if (args.includes('+chat-list')||args.includes('+chat-search')) ok(state.group_pages?.[args.includes('--page-token')?value('--page-token'):'']||{chats:state.groups||[],has_more:false});
else if (args.includes('+search-user')) ok({users:state.users||[],has_more:!!state.users_more});
else if (args.includes('+chat-messages-list') || args.includes('+threads-messages-list')) ok({messages:state.messages.filter(m=>args.includes('--thread')?m.thread_id===value('--thread'):m.chat_id===value('--chat-id')&&['group','topic'].includes(m.chat_type)).sort((a,b)=>(Date.parse(a.create_time)-Date.parse(b.create_time))*(value('--order')==='asc'?1:-1)),has_more:!!state.has_more,notice:state.notice||''});
else if (args.includes('+messages-search')) ok(state.pages?.[args.includes('--page-token')?value('--page-token'):'']||{messages:state.messages.filter(m=>!args.includes('--chat-type')||!m.chat_type||m.chat_type===value('--chat-type')),has_more:!!state.has_more,notice:state.notice||''});
else if (args.includes('+messages-resources-download')) {const path=require('node:path');const output=value('--output')+(!path.extname(value('--output'))?(state.download_extension||''):'');fs.writeFileSync(output,Buffer.from('fake-media'));ok({saved_path:state.saved_path||path.resolve(output),size_bytes:10});}
else if (args.some(v=>v.startsWith('/open-apis/im/v1/messages/'))) {
 const id = args.find(v=>v.startsWith('/open-apis/im/v1/messages/')).split('/').pop();
 const row = state.messages.find(v=>v.message_id===id);
 ok({items:[{...row,body:{content:row.body?.content||JSON.stringify({text:row.content})}}]});
} else if (args.includes('+messages-send')||args.includes('+messages-reply')) {
 if (state.fail_send || (state.fail_keys||[]).includes(value('--idempotency-key'))) {console.error(state.error_text||'temporary network error');process.exit(1);}
 // Like the real CLI, an inline --text starting with "@" is read as a file path.
 if (args.includes('--text')) {const inline=value('--text');if(inline.startsWith('@')){console.error(JSON.stringify({ok:false,error:{type:'validation',subtype:'invalid_argument',message:'--text: cannot read file '+inline,param:'--text'}}));process.exit(2);}fs.appendFileSync(${JSON.stringify(log)}, JSON.stringify(['stdin',inline==='-'?fs.readFileSync(0,'utf8'):inline])+'\\n');}
 if(state.delay_send_ms) setTimeout(()=>ok({message_id:'om_sent'}),state.delay_send_ms); else ok({message_id:'om_sent'});
} else { console.error('Unexpected fake CLI command');process.exit(2); }
`,
  );
  await chmod(cli, 0o700);
  let child;
  const responses = new Map();
  const events = [];
  let counter = 0;
  let stderr = "";
  const launch = () => {
    child = spawn(process.execPath, [bootstrap], {
      stdio: ["pipe", "pipe", "pipe"],
    });
    child.stderr.on("data", (data) => {
      stderr += data;
    });
    createInterface({ input: child.stdout }).on("line", (line) => {
      const item = JSON.parse(line);
      if (item.event) events.push(item);
      else {
        const waiter = responses.get(item.id);
        responses.delete(item.id);
        waiter?.(item);
      }
    });
  };
  launch();
  const request = (method, params = {}) =>
    new Promise((resolve, reject) => {
      const id = String(++counter);
      const timer = setTimeout(() => {
        responses.delete(id);
        reject(new Error(`${method} timed out: ${stderr}`));
      }, 10000);
      responses.set(id, (result) => {
        clearTimeout(timer);
        resolve(result);
      });
      child.stdin.write(JSON.stringify({ id, method, params }) + "\n");
    });
  const update = async (values) => {
    const state = JSON.parse(await readFile(fixture, "utf8"));
    await writeFile(fixture, JSON.stringify({ ...state, ...values }));
  };
  const until = async (predicate) => {
    const limit = Date.now() + 10000;
    while (!predicate()) {
      if (Date.now() > limit) assert.fail(`Condition timed out: ${stderr}`);
      await new Promise((r) => setTimeout(r, 20));
    }
  };
  t.after(async () => {
    child.stdin.end();
    await new Promise((resolve) => {
      if (child.exitCode !== null) resolve();
      else {
        child.once("exit", resolve);
        setTimeout(() => child.kill("SIGKILL"), 1000).unref();
      }
    });
    await rm(dir, { recursive: true, force: true });
  });
  const configure = (overrides) =>
    request("configure", {
      cli_path: cli,
      data_dir: join(dir, "private data"),
      profile: "employee-test",
      routes: defaultRoutes,
      poll_interval_ms: 60,
      ...overrides,
    });
  const configureApp = (overrides) =>
    request("app.configure", {
      app_id: "cli_1234567890abcdef",
      app_secret: "fake-secret",
      ...overrides,
    });
  const ready = async (overrides) => {
    const configured = await configure(overrides);
    return configured.ok ? configureApp() : configured;
  };
  const restart = async () => {
    child.kill("SIGKILL");
    await new Promise((resolve) => child.once("exit", resolve));
    launch();
  };
  return {
    request,
    configure,
    configureApp,
    ready,
    events,
    update,
    until,
    get child() {
      return child;
    },
    dir,
    log,
    restart,
  };
}

test("shared route snapshots reject duplicate owners atomically without stopping authorization", async (t) => {
  const s = await session(t, { unauthorized: true, delay_auth_ms: 300 });
  assert.equal((await s.ready({ routes: [] })).ok, true);
  assert.equal((await s.request("auth.start")).ok, true);
  assert.equal(
    (await s.request("routes.configure", { routes: defaultRoutes })).ok,
    true,
  );
  const duplicate = await s.request("routes.configure", {
    routes: [
      ...defaultRoutes,
      {
        bot_id: "bot_other",
        group_chat_ids: ["oc_allowed"],
        private_user_ids: [],
      },
    ],
  });
  assert.equal(duplicate.error.code, "INVALID_CONFIG");
  await s.until(() => s.events.some((e) => e.data?.status === "authorized"));
  assert.equal((await s.request("start")).ok, true);
});

test("one poll loop routes A and B groups and only C's selected private peer exactly once", async (t) => {
  const s = await session(t);
  const routes = [
    { bot_id: "A", group_chat_ids: ["oc_one"], private_user_ids: [] },
    { bot_id: "B", group_chat_ids: ["oc_two"], private_user_ids: [] },
    { bot_id: "C", group_chat_ids: [], private_user_ids: ["ou_person"] },
  ];
  await s.ready({ routes, poll_interval_ms: 200 });
  await Promise.all([s.request("start"), s.request("start")]);
  const initialCalls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    initialCalls.filter((args) => args.includes("+messages-search")).length,
    1,
  );
  assert.equal(initialCalls.filter((args) => args.includes("+chat-messages-list")).length, 2);
  const message = (message_id, chat_id, chat_type, sender = "ou_person") => ({
    message_id,
    chat_id,
    chat_type,
    ...(chat_type === "group" ? { chat_name: `Group ${chat_id}` } : {}),
    msg_type: "text",
    content: "question",
    create_time: new Date().toISOString(),
    sender: { id: sender, sender_type: "user" },
    mentions: [{ id: "ou_owner" }],
  });
  await s.update({
    messages: [
      message("om_a", "oc_one", "group"),
      message("om_b", "oc_two", "group"),
      message("om_c", "oc_person", "p2p"),
      message("om_other_group", "oc_three", "group"),
      message("om_other_private", "oc_other", "p2p", "ou_other"),
    ],
  });
  await s.until(
    () => s.events.filter((e) => e.event === "inbound").length === 2,
  );
  for (const event of s.events.filter((e) => e.event === "inbound")) {
    assert.equal(
      (
        await s.request("complete", {
          bot_id: event.data.bot_id,
          message_id: event.data.message_id,
          outcome: "completed",
        })
      ).ok,
      true,
    );
  }
  await s.until(
    () => s.events.filter((e) => e.event === "inbound").length === 3,
  );
  assert.deepEqual(
    Object.fromEntries(
      s.events
        .filter((e) => e.event === "inbound")
        .map((e) => [e.data.message_id, e.data.bot_id]),
    ),
    { om_a: "A", om_b: "B", om_c: "C" },
  );
  assert.equal(
    s.events.find((e) => e.data?.message_id === "om_c").data.peer_id,
    "ou_person",
  );
  // Group replies carry the searched group name; private chats have none.
  assert.equal(
    s.events.find((e) => e.data?.message_id === "om_a").data.chat_name,
    "Group oc_one",
  );
  assert.equal(
    s.events.find((e) => e.data?.message_id === "om_c").data.chat_name,
    "",
  );
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    calls.some((args) =>
      args.some((arg) => /\/om_other_(group|private)$/.test(arg)),
    ),
    false,
  );
  assert.ok(
    calls.some(
      (args) =>
        args.includes("--sender") &&
        args.includes("ou_person,ou_owner") &&
        args.includes("p2p"),
    ),
  );
});

test("removing A cancels only A while stale owners cannot send or complete B's work", async (t) => {
  const s = await session(t);
  const routes = [
    { bot_id: "A", group_chat_ids: ["oc_one"], private_user_ids: [] },
    { bot_id: "B", group_chat_ids: ["oc_two"], private_user_ids: [] },
  ];
  await s.ready({ routes });
  await s.request("start");
  await s.update({
    messages: routes.map((route, index) => ({
      message_id: `om_${route.bot_id}`,
      chat_id: route.group_chat_ids[0],
      chat_type: "group",
      msg_type: "text",
      content: "question",
      create_time: new Date(Date.now() + index).toISOString(),
      sender: { id: "ou_friend", sender_type: "user" },
      mentions: [{ id: "ou_owner" }],
    })),
    fail_send: true,
  });
  await s.until(
    () => s.events.filter((e) => e.event === "inbound").length === 2,
  );
  const params = {
    bot_id: "A",
    chat_id: "oc_one",
    inbound_id: "om_A",
    kind: "text",
    text: "A answer",
    idempotency_key: "owned-A",
  };
  assert.equal((await s.request("send", params)).ok, false);
  assert.equal(
    (
      await s.request("send", {
        bot_id: "bot_test",
        ...params,
        bot_id: "B",
      })
    ).ok,
    false,
  );
  assert.equal(
    (
      await s.request("complete", {
        bot_id: "B",
        message_id: "om_A",
        outcome: "completed",
      })
    ).ok,
    false,
  );
  assert.equal(
    (await s.request("routes.configure", { routes: [routes[1]] })).ok,
    true,
  );
  assert.equal(
    (
      await s.request("complete", {
        bot_id: "A",
        message_id: "om_A",
        outcome: "completed",
      })
    ).ok,
    false,
  );
  await s.update({ fail_send: false });
  assert.equal((await s.request("send", params)).ok, false);
  assert.equal(
    (
      await s.request("send", {
        bot_id: "B",
        chat_id: "oc_two",
        inbound_id: "om_B",
        kind: "text",
        text: "B answer",
        idempotency_key: "owned-B",
      })
    ).ok,
    true,
  );
  assert.equal(
    (
      await s.request("complete", {
        bot_id: "B",
        message_id: "om_B",
        outcome: "completed",
      })
    ).ok,
    true,
  );
  assert.equal((await s.request("auth.status")).result.status, "running");
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(calls.filter((args) => args.includes("owned-A")).length, 1);
  assert.equal(calls.filter((args) => args.includes("owned-B")).length, 1);
});

test("verified partial grants defer group and people search permissions to the CLI", async (t) => {
  const s = await session(t, {
    scopes: "im:chat:read",
    groups: [
      {
        chat_id: "oc_one",
        name: "Operations",
        description: "Dispatch",
        app_secret: "NEVER_DISPLAY",
      },
    ],
    users: [
      {
        open_id: "ou_person",
        localized_name: "Alex",
        department: "Dispatch",
        email: "private@example.invalid",
        p2p_chat_id: "oc_person",
      },
    ],
    users_more: true,
  });
  await s.ready({ routes: [] });
  const partial = await s.request("auth.status");
  assert.equal(partial.result.account.name, "Employee");
  const groups = await s.request("targets.search", {
    kind: "group",
    query: "Operations",
  });
  assert.deepEqual(groups.result, {
    items: [{ id: "oc_one", name: "Operations", description: "Dispatch" }],
    has_more: false,
    page_token: "",
  });
  const people = await s.request("targets.search", {
    kind: "user",
    query: "Alex",
  });
  assert.deepEqual(people.result, {
    items: [{ id: "ou_person", name: "Alex", description: "Dispatch" }],
    has_more: true,
    page_token: "",
  });
  assert.deepEqual(
    (await s.request("targets.search", { kind: "user", query: "" })).result
      .items,
    [],
  );
  const before = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    before.filter((args) => args.includes("+search-user")).length,
    1,
  );
  assert.ok(
    before.some(
      (args) =>
        args.includes("+chat-search") &&
        args.includes("user") &&
        args.includes("private,external,public_joined"),
    ),
  );
  await s.update({ tenant: "tenant_changed" });
  assert.equal(
    (await s.request("targets.search", { kind: "user", query: "Alex" })).error
      .code,
    "ACCOUNT_CHANGED",
  );
  const after = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(after.filter((args) => args.includes("+search-user")).length, 1);
  assert.equal(
    JSON.stringify([partial, groups, people]).includes("NEVER_DISPLAY"),
    false,
  );
});

test("new scopes skip old backlog and reassignment never replays an earlier bot's Agent", async (t) => {
  const s = await session(t);
  const a = { bot_id: "A", group_chat_ids: ["oc_one"], private_user_ids: [] };
  const b = { bot_id: "B", group_chat_ids: ["oc_two"], private_user_ids: [] };
  await s.ready({ routes: [a], poll_interval_ms: 100 });
  await s.request("start");
  const message = (message_id, chat_id, created = Date.now()) => ({
    message_id,
    chat_id,
    chat_type: "group",
    msg_type: "text",
    content: "question",
    create_time: String(created),
    sender: { id: "ou_friend", sender_type: "user" },
    mentions: [{ id: "ou_owner" }],
  });
  const old = message("om_backlog", "oc_two", Date.now() - 10000);
  await s.update({ messages: [old] });
  await s.request("routes.configure", { routes: [a, b] });
  const firstA = message("om_still_A", "oc_one");
  const firstB = message("om_new_B", "oc_two");
  await s.update({ messages: [old, firstA, firstB] });
  await s.until(
    () => s.events.filter((e) => e.event === "inbound").length === 2,
  );
  assert.deepEqual(
    s.events
      .filter((e) => e.event === "inbound")
      .map((e) => e.data.message_id)
      .sort(),
    ["om_new_B", "om_still_A"],
  );
  await s.request("routes.configure", { routes: [{ ...a, bot_id: "D" }, b] });
  assert.equal(
    (
      await s.request("complete", {
        bot_id: "A",
        message_id: "om_still_A",
        outcome: "completed",
      })
    ).ok,
    false,
  );
  assert.equal(
    (
      await s.request("send", {
        bot_id: "D",
        inbound_id: "om_still_A",
        chat_id: "oc_one",
        kind: "text",
        text: "wrong owner",
        idempotency_key: "reassigned",
      })
    ).ok,
    false,
  );
  await s.update({
    messages: [old, firstA, firstB, message("om_new_D", "oc_one")],
  });
  await s.until(
    () => s.events.filter((e) => e.event === "inbound").length === 3,
  );
  assert.equal(
    s.events.find((e) => e.data?.message_id === "om_new_D").data.bot_id,
    "D",
  );
  assert.equal(
    s.events.filter((e) => e.data?.message_id === "om_still_A").length,
    1,
  );
});

test("reply sources reject a different chat, thread, reply message or missing owner", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  await s.update({
    messages: [
      {
        message_id: "om_owned",
        chat_id: "oc_allowed",
        chat_type: "p2p",
        msg_type: "text",
        content: "question",
        thread_id: "omt_owned",
        create_time: new Date().toISOString(),
        sender: { id: "ou_friend", sender_type: "user" },
      },
    ],
  });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const params = {
    bot_id: "bot_test",
    inbound_id: "om_owned",
    chat_id: "oc_allowed",
    thread_id: "omt_owned",
    kind: "text",
    text: "answer",
    idempotency_key: "guarded",
  };
  for (const changes of [
    { chat_id: "oc_wrong" },
    { thread_id: "omt_wrong" },
    { reply_to: "om_wrong" },
    { bot_id: null },
  ])
    assert.equal(
      (await s.request("send", { ...params, ...changes })).ok,
      false,
    );
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    calls.some(
      (args) =>
        args.includes("+messages-send") || args.includes("+messages-reply"),
    ),
    false,
  );
});

test("a fresh employee instance waits for application QR setup without using external credentials", async (t) => {
  const s = await session(t);
  const configured = await s.configure();
  assert.equal(configured.ok, true);
  assert.deepEqual(configured.result, {
    status: "unauthorized",
    app_ready: false,
    account: null,
    scope: [],
    missing_scopes: [],
    last_error: null,
  });
  const status = await s.request("auth.status");
  assert.deepEqual(status.result, { ...configured.result, app_id: null, binding: null });
  const authorization = await s.request("auth.start");
  assert.equal(authorization.error.code, "APP_REQUIRED");
  await assert.rejects(readFile(s.log, "utf8"), { code: "ENOENT" });
});

test("application QR credentials initialize only the private profile and stay out of responses and arguments", async (t) => {
  const s = await session(t);
  await s.configure();
  const application = await s.configureApp();
  assert.equal(application.ok, true);
  assert.equal(application.result.app_ready, true);
  assert.equal(application.result.status, "unauthorized");
  assert.equal(JSON.stringify(application).includes("fake-secret"), false);
  const status = await s.request("auth.status");
  assert.equal(status.result.status, "authorized");
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.deepEqual(calls[0], [
    "--profile=employee-test",
    "config",
    "init",
    "--app-id",
    "cli_1234567890abcdef",
    "--app-secret-stdin",
    "--brand",
    "feishu",
    "--name",
    "employee-test",
  ]);
  assert.equal(calls.flat().includes("fake-secret"), false);
});

test("restarting reloads this instance's application without repeating application setup", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("auth.status");
  const before = await readFile(s.log, "utf8");
  await s.restart();
  const configured = await s.configure();
  assert.equal(configured.result.app_ready, true);
  const status = await s.request("auth.status");
  assert.equal(status.result.status, "authorized");
  const calls = (await readFile(s.log, "utf8")).slice(before.length);
  assert.equal(calls.includes('"init"'), false);
});

test("an unrelated CLI profile is never adopted as the employee's application", async (t) => {
  const s = await session(t);
  const cliDir = join(s.dir, "private data", "cli");
  await mkdir(cliDir, { recursive: true });
  await writeFile(
    join(cliDir, "config.json"),
    JSON.stringify({
      currentApp: "another-profile",
      apps: [
        {
          name: "another-profile",
          appId: "cli_0000000000000000",
          appSecret: "keychain-reference",
        },
      ],
    }),
  );
  assert.equal((await s.configure()).result.app_ready, false);
  assert.equal((await s.request("auth.status")).result.app_ready, false);
  await assert.rejects(readFile(s.log, "utf8"), { code: "ENOENT" });
});

test("application initialization remains retryable if saving credentials fails", async (t) => {
  const s = await session(t, { fail_config_before_save: true });
  await s.configure();
  const failed = await s.configureApp();
  assert.equal(failed.error.code, "PROCESS_EXIT");
  assert.equal(JSON.stringify(failed).includes("fake-secret"), false);
  assert.equal((await s.request("auth.status")).result.app_ready, false);
  await s.restart();
  await s.configure();
  await s.update({ fail_config_before_save: false });
  const retry = await s.configureApp({ app_id: "cli_0000000000000000" });
  assert.equal(retry.ok, true);
  assert.equal(retry.result.app_ready, true);
  assert.equal((await s.request("auth.status")).result.status, "authorized");
});

test("a saved application remains ready and cannot be replaced when the post-save network probe fails", async (t) => {
  const s = await session(t, { fail_config_after_save: true });
  await s.configure();
  const failed = await s.configureApp();
  assert.equal(failed.error.code, "PROCESS_EXIT");
  assert.equal(JSON.stringify(failed).includes("fake-secret"), false);
  assert.equal((await s.request("auth.status")).result.app_ready, true);
  const replaced = await s.configureApp({ app_id: "cli_0000000000000000" });
  assert.equal(replaced.error.code, "ACCOUNT_CHANGED");
  await s.restart();
  assert.equal((await s.configure()).result.app_ready, true);
  await s.update({ fail_config_after_save: false });
  assert.equal((await s.configureApp()).ok, true);
  const authorization = await s.request("auth.start");
  assert.equal(authorization.ok, true);
});

test("an explicit reconnect can replace the saved application identity", async (t) => {
  const s = await session(t);
  await s.ready();
  const replaced = await s.configureApp({
    app_id: "cli_0000000000000000",
    replace: true,
  });
  assert.equal(replaced.ok, true);
  assert.equal(replaced.result.app_ready, true);
  assert.equal((await s.request("auth.status")).result.app_id, "cli_0000000000000000");
});

test("worker binds the actual employee and denies an unapproved chat", async (t) => {
  const s = await session(t);
  assert.equal((await s.ready()).ok, true);
  const status = await s.request("auth.status");
  assert.deepEqual(status.result.account, {
    open_id: "ou_owner",
    tenant_key: "tenant_one",
    name: "Employee",
  });
  assert.equal(status.result.status, "authorized");
  const denied = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_other",
    text: "no",
    idempotency_key: "denied",
  });
  assert.equal(denied.ok, false);
  assert.equal(denied.error.code, "CHAT_NOT_ALLOWED");
  const calls = await readFile(s.log, "utf8");
  assert.equal(calls.includes("fake-secret"), false);
  assert.equal(calls.includes("messages-send"), false);
});

test("worker seeds history, emits a real group mention with reply metadata once, and pauses for employee replies", async (t) => {
  const old = {
    message_id: "om_old",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "text",
    content: "old",
    create_time: new Date(Date.now() - 10000).toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  const s = await session(t, { messages: [old] });
  await s.ready();
  assert.equal((await s.request("start")).ok, true);
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 0);
  const fresh = {
    ...old,
    message_id: "om_new",
    chat_type: "group",
    content: "new",
    thread_id: "omt_topic",
    parent_id: "om_parent",
    root_id: "om_root",
    create_time: new Date().toISOString(),
    mentions: [{ id: "ou_owner", name: "Employee" }],
  };
  await s.update({ messages: [old, fresh] });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const inbound = s.events.find((e) => e.event === "inbound").data;
  assert.equal(inbound.content, '{"text":"new"}');
  assert.equal(inbound.thread_id, "omt_topic");
  assert.equal(inbound.parent_id, "om_parent");
  assert.equal(inbound.self_id, "ou_owner");
  await s.request("complete", {
    bot_id: "bot_test",
    message_id: "om_new",
    outcome: "completed",
  });
  await new Promise((r) => setTimeout(r, 150));
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 1);
  const owner = {
    ...old,
    message_id: "om_human",
    content: "I will reply",
    sender: { id: "ou_owner", sender_type: "user" },
    chat_partner: { open_id: "ou_friend" },
    create_time: new Date().toISOString(),
  };
  await s.update({ messages: [old, fresh, owner] });
  await new Promise((r) => setTimeout(r, 150));
  await s.update({
    messages: [
      old,
      fresh,
      owner,
      {
        ...fresh,
        message_id: "om_after_human",
        create_time: new Date().toISOString(),
      },
    ],
  });
  await new Promise((r) => setTimeout(r, 150));
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 1);
  const calls = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse);
  assert.ok(
    calls.some(
      (args) =>
        args.includes("--page-size") &&
        args[args.indexOf("--page-size") + 1] === "30",
    ),
  );
  assert.equal(
    calls.some((args) => args.includes("bot")),
    false,
  );
});

test("an owner message during a command pause keeps held mentions skipped", () => {
  const command = evaluateHumanTakeover({
    text: "我来回复",
    authenticatedOwner: true,
    nowMs: 1000,
  }).state;
  assert.equal(takeoverReplaysHeldMessages(command), false);
  assert.equal(
    takeoverReplaysHeldMessages(activateHumanTakeover(command, { nowMs: 2000 })),
    false,
  );
  assert.equal(
    takeoverReplaysHeldMessages(
      activateHumanTakeover(command, { nowMs: command.pausedUntilMs }),
    ),
    true,
  );
  assert.equal(takeoverReplaysHeldMessages(true), false);
});

for (const [ownerText, replays] of [
  ["file sent by the owner", true],
  ["暂停回复", false],
]) {
  test(`mentions held during an owner ${
    replays ? "message" : "pause command"
  } ${replays ? "replay in order" : "stay skipped"} after a restart once the pause ends`, async (t) => {
    const s = await session(t);
    await s.ready();
    await s.request("start");
    const dbPath = join(s.dir, "private data", "transport.sqlite");
    const inbox = () => {
      const db = new DatabaseSync(dbPath);
      try {
        return Object.fromEntries(
          db
            .prepare("SELECT id,status FROM inbox")
            .all()
            .map((row) => [row.id, row.status]),
        );
      } finally {
        db.close();
      }
    };
    const group = (id, extra) => ({
      message_id: id,
      chat_id: "oc_allowed",
      chat_type: "group",
      msg_type: "text",
      content: id,
      create_time: new Date().toISOString(),
      sender: { id: "ou_friend", sender_type: "user" },
      ...extra,
    });
    const mention = { mentions: [{ id: "ou_owner", name: "Employee" }] };
    const owner = group("om_owner", {
      content: ownerText,
      sender: { id: "ou_owner", sender_type: "user" },
    });
    await s.update({ messages: [owner] });
    await s.until(() => inbox().om_owner);
    const messages = [
      owner,
      group("om_held_1", mention),
      group("om_unmentioned"),
      group("om_held_2", mention),
    ];
    await s.update({ messages });
    await s.until(() => Object.keys(inbox()).length === 4);
    assert.deepEqual(inbox(), {
      om_owner: "completed",
      om_held_1: replays ? "pending" : "completed",
      om_unmentioned: "completed",
      om_held_2: replays ? "pending" : "completed",
    });
    assert.equal(s.events.filter((e) => e.event === "inbound").length, 0);
    await s.restart();
    const db = new DatabaseSync(dbPath);
    const key = "takeover:oc_allowed";
    const takeover = JSON.parse(
      db.prepare("SELECT value FROM settings WHERE key=?").get(key).value,
    );
    db.prepare("UPDATE settings SET value=? WHERE key=?").run(
      JSON.stringify({ ...takeover, pausedUntilMs: Date.now() - 1 }),
      key,
    );
    db.close();
    await s.ready();
    await s.request("start");
    const inbound = () =>
      s.events.filter((e) => e.event === "inbound").map((e) => e.data.message_id);
    if (!replays) {
      await new Promise((r) => setTimeout(r, 250));
      assert.deepEqual(inbound(), []);
      return;
    }
    await s.until(() => inbound().length === 1);
    assert.deepEqual(inbound(), ["om_held_1"]);
    await s.request("complete", {
      bot_id: "bot_test",
      message_id: "om_held_1",
      outcome: "completed",
    });
    await s.until(() => inbound().length === 2);
    await new Promise((r) => setTimeout(r, 150));
    assert.deepEqual(inbound(), ["om_held_1", "om_held_2"]);
  });
}

test("an explicitly rate-limited reply retries the same key without another inbound event", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const message = {
    message_id: "om_question",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "text",
    content: "question",
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [message], fail_send: true, error_text: JSON.stringify({ ok: false, error: { code: 99991400 } }) });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const params = {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    inbound_id: "om_question",
    text: "generated once",
    idempotency_key: "reply-one",
  };
  const first = await s.request("send", params);
  assert.equal(first.ok, false);
  await s.request("complete", {
    bot_id: "bot_test",
    message_id: "om_question",
    outcome: "failed",
  });
  await s.restart();
  await s.ready();
  await s.update({ fail_send: false });
  await s.request("start");
  await s.until(() => s.events.some((e) => e.event === "delivery"));
  const confirmed = await s.request("send", params);
  assert.deepEqual(confirmed.result, {
    message_id: "om_sent",
    identity: "user",
  });
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 1);
  const conflicting = await s.request("send", {
    bot_id: "bot_test",
    ...params,
    text: "different",
  });
  assert.equal(conflicting.error.code, "IDEMPOTENCY_CONFLICT");
  const calls = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse);
  const sendCalls = calls.filter((args) => args.includes("+messages-send"));
  assert.ok(sendCalls.length >= 2);
  assert.ok(
    sendCalls.every(
      (args) =>
        args.includes("user") &&
        args[args.indexOf("--idempotency-key") + 1] === "reply-one",
    ),
  );
});

test("authorization exposes only the verification fields and refuses employee rebinding", async (t) => {
  const s = await session(t, { unauthorized: true, delay_auth_ms: 250 });
  await s.ready();
  const authorization = await s.request("auth.start");
  assert.equal(authorization.ok, true);
  assert.equal(
    authorization.result.verification_url,
    "https://accounts.feishu.cn/verify",
  );
  assert.equal(JSON.stringify(authorization).includes("fake-device"), false);
  assert.equal((await s.request("auth.status")).result.status, "authorizing");
  await s.update({ unauthorized: false });
  await s.until(() =>
    s.events.some(
      (e) => e.event === "status" && e.data.status === "authorized",
    ),
  );
  await s.update({ tenant: "tenant_changed" });
  const changed = await s.request("auth.status");
  assert.equal(changed.ok, false);
  assert.equal(changed.error.code, "ACCOUNT_CHANGED");
  const send = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    text: "must not send",
    idempotency_key: "bound",
  });
  assert.equal(send.ok, false);
});

test("image attachments and file replies use private staged paths and employee identity", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const message = {
    message_id: "om_image",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "image",
    content: "",
    body: { content: '{"image_key":"img_test"}' },
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [message] });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const inbound = s.events.find((e) => e.event === "inbound").data;
  assert.equal(inbound.attachments[0].type, "image");
  assert.equal(
    await readFile(inbound.attachments[0].path, "utf8"),
    "fake-media",
  );
  const file = join(s.dir, "a user file.txt");
  await writeFile(file, "outbound attachment");
  const sent = await s.request("send", {
    bot_id: "bot_test",
    kind: "file",
    chat_id: "oc_allowed",
    inbound_id: "om_image",
    path: file,
    idempotency_key: "file-one",
  });
  assert.equal(sent.ok, true);
  const calls = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse);
  const send = calls.find((args) => args.includes("+messages-send"));
  assert.ok(send.includes("--file"));
  assert.equal(send[send.indexOf("--file") + 1].startsWith("/"), false);
  assert.equal(
    (
      await s.request("send", {
        bot_id: "bot_test",
        kind: "file",
        chat_id: "oc_allowed",
        inbound_id: "om_image",
        path: file,
        idempotency_key: "file-one",
      })
    ).ok,
    true,
  );
});

test("worker restart does not rerun a dispatched Agent and exposes uncertainty", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  await s.update({
    messages: [
      {
        message_id: "om_uncertain",
        chat_id: "oc_allowed",
        chat_type: "p2p",
        msg_type: "text",
        content: "do work",
        create_time: new Date().toISOString(),
        sender: { id: "ou_friend", sender_type: "user" },
      },
    ],
  });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  await s.restart();
  await s.ready();
  const started = await s.request("start");
  assert.match(started.result.last_error, /uncertain/i);
  await new Promise((r) => setTimeout(r, 250));
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 1);
});

test("incomplete pagination never establishes a baseline or emits inbound", async (t) => {
  const s = await session(t, { has_more: true });
  await s.ready();
  const start = await s.request("start");
  assert.equal(start.ok, false);
  assert.equal(start.error.code, "INCOMPLETE_SEARCH");
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 0);
  await s.update({ has_more: false });
  assert.equal((await s.request("start")).ok, true);
});

test("stdin EOF terminates an in-flight CLI child and exits the private worker", async (t) => {
  const s = await session(t, { hang_status: true });
  await s.ready();
  const pending = s.request("auth.status");
  let pid;
  const limit = Date.now() + 3000;
  while (!pid) {
    try {
      pid = Number(await readFile(join(s.dir, "cli-pid"), "utf8"));
    } catch {
      if (Date.now() > limit) assert.fail("CLI did not start");
      await new Promise((r) => setTimeout(r, 20));
    }
  }
  const exited = new Promise((resolve) => s.child.once("exit", resolve));
  s.child.stdin.end();
  await exited;
  await pending;
  assert.throws(() => process.kill(pid, 0), { code: "ESRCH" });
});

test("a quoted message contains the actual readable parent and a proactive thread reply uses its durable route", async (t) => {
  const parent = {
    message_id: "om_quote",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "text",
    content: "Quoted fact",
    create_time: new Date(Date.now() - 10000).toISOString(),
    sender: { id: "ou_other", sender_type: "user", name: "Quoted sender" },
  };
  const s = await session(t, { messages: [parent] });
  await s.ready();
  await s.request("start");
  const question = {
    ...parent,
    message_id: "om_followup",
    content: "What does this mean?",
    sender: { id: "ou_friend", sender_type: "user" },
    parent_id: "om_quote",
    root_id: "om_quote",
    thread_id: "omt_thread",
    create_time: new Date().toISOString(),
  };
  await s.update({ messages: [parent, question] });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const reply = s.events.find((e) => e.event === "inbound").data.reply;
  assert.deepEqual(reply, {
    message_id: "om_quote",
    sender_id: "ou_other",
    sender_name: "Quoted sender",
    content: '{"text":"Quoted fact"}',
    message_type: "text",
  });
  const result = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    thread_id: "omt_thread",
    text: "follow-up",
    idempotency_key: "thread-send",
  });
  assert.equal(result.ok, true);
  const calls = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse);
  const send = calls.find((args) => args.includes("+messages-reply"));
  assert.equal(send[send.indexOf("--message-id") + 1], "om_followup");
  assert.ok(send.includes("--reply-in-thread"));
});

test("all generated parts finish delivery before the next message in that conversation is dispatched", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const first = {
    message_id: "om_parts",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "text",
    content: "question",
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [first], fail_keys: ["part-two"], error_text: JSON.stringify({ ok: false, error: { code: 99991400 } }) });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  assert.equal(
    (
      await s.request("send", {
        bot_id: "bot_test",
        kind: "text",
        chat_id: "oc_allowed",
        inbound_id: "om_parts",
        text: "part one",
        idempotency_key: "part-one",
      })
    ).ok,
    true,
  );
  assert.equal(
    (
      await s.request("send", {
        bot_id: "bot_test",
        kind: "text",
        chat_id: "oc_allowed",
        inbound_id: "om_parts",
        text: "part two",
        idempotency_key: "part-two",
      })
    ).ok,
    false,
  );
  await s.request("complete", {
    bot_id: "bot_test",
    message_id: "om_parts",
    outcome: "failed",
  });
  await s.update({
    messages: [
      first,
      {
        ...first,
        message_id: "om_after_parts",
        content: "next question",
        create_time: new Date().toISOString(),
      },
    ],
  });
  await new Promise((r) => setTimeout(r, 250));
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 1);
  await s.update({ fail_keys: [] });
  await s.until(
    () => s.events.filter((e) => e.event === "inbound").length === 2,
  );
  assert.deepEqual(
    s.events.filter((e) => e.event === "inbound").map((e) => e.data.message_id),
    ["om_parts", "om_after_parts"],
  );
  const delivered = s.events.findIndex(
    (e) => e.event === "delivery" && e.data.idempotency_key === "part-two",
  );
  const nextInbound = s.events.findIndex(
    (e) => e.event === "inbound" && e.data.message_id === "om_after_parts",
  );
  assert.ok(
    delivered >= 0,
    "All reply parts must be confirmed before the next inbound",
  );
  assert.ok(
    delivered < nextInbound,
    "Delivery confirmation must precede the next inbound",
  );
});

test("all search pages establish the baseline and later emit only the new page item", async (t) => {
  const old = {
    message_id: "om_page_old",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "text",
    content: "old",
    create_time: new Date(Date.now() - 10000).toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  const pages = {
    "": { messages: [], has_more: true, page_token: "next" },
    next: { messages: [old], has_more: false },
  };
  const s = await session(t, { messages: [old], pages });
  await s.ready();
  assert.equal((await s.request("start")).ok, true);
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 0);
  const fresh = {
    ...old,
    message_id: "om_page_new",
    content: "new",
    create_time: new Date().toISOString(),
  };
  await s.update({
    messages: [old, fresh],
    pages: { ...pages, next: { messages: [old, fresh], has_more: false } },
  });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  assert.deepEqual(
    s.events.filter((e) => e.event === "inbound").map((e) => e.data.message_id),
    ["om_page_new"],
  );
});

test("CLI errors never expose raw credentials through responses or status notifications", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  await s.update({
    fail_send: true,
    error_text:
      '{"access_token":"NEVER_DISPLAY_TOKEN","message":"permission denied"}',
  });
  const result = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    text: "test",
    idempotency_key: "safe-error",
  });
  assert.equal(result.error.code, "AUTH_REQUIRED");
  assert.equal(
    JSON.stringify([result, ...s.events]).includes("NEVER_DISPLAY_TOKEN"),
    false,
  );
});

test("text replies starting with a mention are sent through stdin", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const result = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    text: "@Someone hello",
    idempotency_key: "mention-text",
  });
  assert.equal(result.ok, true);
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map((line) => JSON.parse(line));
  const send = calls.find((args) => args.includes("+messages-send"));
  assert.equal(send[send.indexOf("--text") + 1], "-");
  assert.deepEqual(calls.find((args) => args[0] === "stdin"), ["stdin", "@Someone hello"]);
});

test("CLI failures report the Feishu code without IDs, contacts or message text", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  await s.update({
    fail_send: true,
    error_text: JSON.stringify({
      ok: false,
      error: {
        type: "api",
        subtype: "unknown",
        code: 230002,
        message: "Bot/User can NOT be out of the chat. chat ou_hiddenperson1 user@example.com 13800000000",
        log_id: "20261209142306C1017C9FDA",
      },
    }),
  });
  const result = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    text: "private body",
    idempotency_key: "api-error",
  });
  assert.match(result.error.message, /code 230002/);
  assert.match(result.error.message, /log_id 20261209142306C1017C9FDA/);
  assert.match(result.error.message, /can NOT be out of the chat/);
  for (const hidden of ["ou_hiddenperson1", "user@example.com", "13800000000", "private body"])
    assert.equal(result.error.message.includes(hidden), false, hidden);

  await s.update({
    error_text: JSON.stringify({
      ok: false,
      error: {
        type: "validation",
        subtype: "invalid_argument",
        message: "--chat-id: echoed private body",
        param: "--chat-id",
      },
    }),
  });
  const local = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    text: "private body",
    idempotency_key: "local-error",
  });
  assert.match(local.error.message, /validation\/invalid_argument, --chat-id/);
  assert.equal(local.error.message.includes("private body"), false);
});

test("cancelling an inbound prevents queued and new output from sending after the current CLI call", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const message = {
    message_id: "om_cancel",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "text",
    content: "question",
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [message], delay_send_ms: 500 });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const first = s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    inbound_id: "om_cancel",
    text: "in flight",
    idempotency_key: "cancel-one",
  });
  let calls = [];
  const limit = Date.now() + 3000;
  while (!calls.some((args) => args.includes("+messages-send"))) {
    calls = (await readFile(s.log, "utf8"))
      .split("\n")
      .filter(Boolean)
      .map(JSON.parse);
    if (Date.now() > limit) assert.fail("First send did not start");
    await new Promise((r) => setTimeout(r, 10));
  }
  const queued = s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    inbound_id: "om_cancel",
    text: "queued",
    idempotency_key: "cancel-two",
  });
  await s.request("complete", {
    bot_id: "bot_test",
    message_id: "om_cancel",
    outcome: "cancelled",
  });
  const [, second] = await Promise.all([first, queued]);
  assert.equal(second.ok, false);
  assert.equal(second.error.code, "DELIVERY_CANCELLED");
  const fresh = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    inbound_id: "om_cancel",
    text: "late result",
    idempotency_key: "cancel-three",
  });
  assert.equal(fresh.error.code, "INBOUND_NOT_ACTIVE");
  calls = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse);
  assert.equal(
    calls.filter((args) => args.includes("+messages-send")).length,
    1,
  );
});

test("changing an already-bound App ID is rejected before CLI initialization touches shared credentials", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("auth.status");
  const before = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse)
    .filter((args) => args.includes("init")).length;
  const changed = await s.configureApp({
    app_id: "cli_0000000000000000",
    app_secret: "replacement-secret",
  });
  assert.equal(changed.ok, false);
  assert.equal(changed.error.code, "ACCOUNT_CHANGED");
  const after = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse)
    .filter((args) => args.includes("init")).length;
  assert.equal(after, before);
});

test("partial employee authorization keeps the configured application immutable across restart", async (t) => {
  const s = await session(t, { scopes: "search:message" });
  assert.equal((await s.ready()).result.account, null);
  const partial = await s.request("auth.status");
  assert.equal(partial.ok, true);
  assert.equal(partial.result.status, "unauthorized");
  assert.equal(partial.result.app_ready, true);
  assert.deepEqual(partial.result.missing_scopes, [
    "offline_access",
    "im:message",
    "im:message.send_as_user",
    "im:message.p2p_msg:get_as_user",
    "im:message.group_msg:get_as_user",
    "im:resource",
    "im:chat:read",
    "contact:user:search",
  ]);
  const initCount = async () =>
    (await readFile(s.log, "utf8"))
      .split("\n")
      .filter(Boolean)
      .map(JSON.parse)
      .filter((args) => args.includes("init")).length;
  const before = await initCount();
  await s.restart();
  const configured = await s.configure();
  assert.equal(configured.result.app_ready, true);
  assert.deepEqual(configured.result.missing_scopes, []);
  assert.deepEqual(
    (await s.request("auth.status")).result.missing_scopes,
    partial.result.missing_scopes,
  );
  const changed = await s.configureApp({
    app_id: "cli_0000000000000000",
    app_secret: "replacement-secret",
  });
  assert.equal(changed.ok, false);
  assert.equal(changed.error.code, "ACCOUNT_CHANGED");
  assert.equal(await initCount(), before);
});

test("partial employee permissions remain readable and retryable without enabling operations", async (t) => {
  const partialScopes =
    "offline_access search:message im:message im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user im:resource im:chat:read contact:user:search";
  const s = await session(t, { scopes: partialScopes, delay_auth_ms: 250 });
  await s.ready();
  const partial = await s.request("auth.status");
  assert.equal(partial.ok, true);
  assert.equal(partial.result.status, "unauthorized");
  assert.equal(partial.result.app_ready, true);
  assert.deepEqual(partial.result.scope, partialScopes.split(" "));
  assert.deepEqual(partial.result.missing_scopes, ["im:message.send_as_user"]);
  assert.match(partial.result.last_error, /im:message\.send_as_user/);
  const start = await s.request("start");
  assert.equal(start.error.code, "MISSING_SCOPE");
  const send = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    text: "must not send",
    idempotency_key: "partial-grant",
  });
  assert.equal(send.error.code, "NOT_RUNNING");

  const authorization = await s.request("auth.start");
  assert.equal(authorization.ok, true);
  assert.equal(
    authorization.result.verification_url,
    "https://accounts.feishu.cn/verify",
  );
  const authorizing = await s.request("auth.status");
  assert.equal(authorizing.result.status, "authorizing");
  assert.equal(authorizing.result.last_error, null);
  await s.until(() =>
    s.events.some(
      (e) =>
        e.event === "status" &&
        e.data.status === "unauthorized" &&
        e.data.missing_scopes?.includes("im:message.send_as_user"),
    ),
  );
  assert.equal(
    s.events.some((e) => e.data?.status === "authorized"),
    false,
  );
  const stillPartial = await s.request("auth.status");
  assert.equal(stillPartial.result.status, "unauthorized");
  assert.deepEqual(stillPartial.result.missing_scopes, [
    "im:message.send_as_user",
  ]);

  await s.update({ scopes });
  assert.equal((await s.request("auth.start")).ok, true);
  await s.until(() =>
    s.events.some(
      (e) => e.event === "status" && e.data.status === "authorized",
    ),
  );
  const authorized = await s.request("auth.status");
  assert.equal(authorized.result.status, "authorized");
  assert.deepEqual(authorized.result.missing_scopes, []);
  assert.equal(authorized.result.last_error, null);
  assert.equal(authorized.result.account.open_id, "ou_owner");

  await s.restart();
  const configured = await s.configure();
  assert.equal(configured.result.app_ready, true);
  assert.deepEqual(configured.result.missing_scopes, []);
  assert.equal((await s.request("auth.status")).result.status, "authorized");
  const calls = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse);
  assert.equal(calls.filter((args) => args.includes("init")).length, 1);
  for (const args of calls.filter((args) => args.includes("--no-wait"))) {
    assert.deepEqual(
      new Set(args[args.indexOf("--scope") + 1].split(" ")),
      new Set(scopes.split(" ")),
    );
  }
  assert.equal(
    calls.some((args) =>
      args.some((arg) =>
        ["+messages-search", "+messages-send", "+messages-reply"].includes(arg),
      ),
    ),
    false,
  );
  assert.equal(
    s.events.some((e) => e.event === "inbound"),
    false,
  );
});

test("losing employee send permission blocks an already running delivery", async (t) => {
  const s = await session(t);
  await s.ready({ poll_interval_ms: 60000 });
  assert.equal((await s.request("start")).ok, true);
  await s.update({
    scopes:
      "offline_access search:message im:message im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user im:resource im:chat:read contact:user:search",
  });
  const send = await s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    text: "must not send",
    idempotency_key: "revoked-send-permission",
  });
  assert.equal(send.error.code, "MISSING_SCOPE");
  const status = await s.request("auth.status");
  assert.equal(status.result.status, "unauthorized");
  assert.deepEqual(status.result.missing_scopes, ["im:message.send_as_user"]);
  const calls = (await readFile(s.log, "utf8"))
    .split("\n")
    .filter(Boolean)
    .map(JSON.parse);
  assert.equal(
    calls.some((args) => args.includes("+messages-send")),
    false,
  );
  assert.equal(
    s.events.some((e) => e.event === "inbound"),
    false,
  );
});

test("missing search chat metadata pauses the window instead of permanently completing the message", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const unknown = {
    message_id: "om_unknown_chat",
    chat_id: "oc_allowed",
    msg_type: "text",
    content: "do not lose me",
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [unknown] });
  await s.until(() =>
    s.events.some(
      (e) => e.event === "status" && /metadata/i.test(e.data.last_error || ""),
    ),
  );
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 0);
  await s.update({ messages: [{ ...unknown, chat_type: "p2p" }] });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  assert.equal(
    s.events.find((e) => e.event === "inbound").data.message_id,
    "om_unknown_chat",
  );
});

test("an extensionless file uses the actual confined CLI saved path", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const file = {
    message_id: "om_readme",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "file",
    content: "",
    body: { content: '{"file_key":"file_readme","file_name":"README"}' },
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [file], download_extension: ".txt" });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const attachment = s.events.find((e) => e.event === "inbound").data
    .attachments[0];
  assert.ok(attachment.path.endsWith(".txt"));
  assert.equal(await readFile(attachment.path, "utf8"), "fake-media");
});

test("a CLI saved path outside the private media directory is rejected without emitting an attachment", async (t) => {
  const s = await session(t);
  await s.ready();
  await s.request("start");
  const outside = join(s.dir, "outside.txt");
  await writeFile(outside, "must not import");
  const file = {
    message_id: "om_outside",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "file",
    content: "",
    body: { content: '{"file_key":"file_test","file_name":"file.txt"}' },
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [file], saved_path: outside });
  await s.until(() =>
    s.events.some(
      (e) =>
        e.event === "status" &&
        /outside the private/i.test(e.data.last_error || ""),
    ),
  );
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 0);
  assert.equal(await readFile(outside, "utf8"), "must not import");
});

test("cancellation during employee identity validation prevents the subsequent message launch", async (t) => {
  const s = await session(t);
  await s.ready({ poll_interval_ms: 500 });
  await s.request("start");
  const message = {
    message_id: "om_cancel_auth",
    chat_id: "oc_allowed",
    chat_type: "p2p",
    msg_type: "text",
    content: "question",
    create_time: new Date().toISOString(),
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [message] });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const calls = async () =>
    (await readFile(s.log, "utf8")).split("\n").filter(Boolean).map(JSON.parse);
  const before = (await calls()).filter((args) =>
    args.includes("/open-apis/authen/v1/user_info"),
  ).length;
  await s.update({ delay_user_info_ms: 500 });
  const sending = s.request("send", {
    bot_id: "bot_test",
    kind: "text",
    chat_id: "oc_allowed",
    inbound_id: "om_cancel_auth",
    text: "must be cancelled",
    idempotency_key: "cancel-during-auth",
  });
  const limit = Date.now() + 5000;
  while (
    (await calls()).filter((args) =>
      args.includes("/open-apis/authen/v1/user_info"),
    ).length === before
  ) {
    if (Date.now() > limit) assert.fail("Identity verification did not start");
    await new Promise((r) => setTimeout(r, 10));
  }
  await s.request("complete", {
    bot_id: "bot_test",
    message_id: "om_cancel_auth",
    outcome: "cancelled",
  });
  const result = await sending;
  assert.equal(result.ok, false);
  assert.equal(result.error.code, "DELIVERY_CANCELLED");
  assert.equal(
    (await calls()).some(
      (args) =>
        args.includes("+messages-send") || args.includes("+messages-reply"),
    ),
    false,
  );
});

test("initialization reads old messages one page at a time without activating live routes", async (t) => {
  const s = await session(t, {
    pages: {
      "": {
        messages: [
          {
            message_id: "om_history_owner",
            chat_id: "oc_unselected",
            msg_type: "text",
            content: "Original owner wording",
            create_time: "2004-01-02T03:04:05Z",
            sender: { id: "ou_owner", sender_type: "user" },
          },
        ],
        has_more: true,
        page_token: "history-page-two",
      },
      "history-page-two": {
        messages: [
          {
            message_id: "om_history_peer",
            chat_id: "oc_unselected",
            msg_type: "text",
            content: "The peer's own words",
            create_time: "2005-01-02T03:04:05Z",
            sender: { id: "ou_friend", sender_type: "user" },
          },
        ],
        has_more: false,
      },
    },
  });
  await s.ready({ routes: [] });
  const identity = await s.request("initialization.identity");
  assert.equal(identity.ok, true);
  assert.deepEqual(identity.result, {
    authorized: true,
    open_id: "ou_owner",
    tenant_key: "tenant_one",
    name: "Employee",
  });
  const first = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "messages",
  });
  assert.equal(first.ok, true);
  assert.equal(first.result.items[0].source_id, "messages:om_history_owner");
  assert.equal(first.result.items[0].text, "Original owner wording");
  assert.equal(first.result.items[0].owner_authored, true);
  assert.equal(first.result.items[0].automation, false);
  assert.equal(first.result.items[0].created_at, "2004-01-02T03:04:05.000Z");
  assert.ok(first.result.next_cursor);
  await s.restart();
  await s.configure({ routes: [] });
  const second = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "messages",
    cursor: first.result.next_cursor,
  });
  assert.equal(second.ok, true);
  assert.equal(second.result.items[0].owner_authored, false);
  assert.equal(second.result.next_cursor, null);
  assert.equal(
    s.events.some(({ event }) => event === "inbound"),
    false,
  );
  const status = await s.request("auth.status");
  assert.equal(status.result.status, "authorized");
  const searches = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse)
    .filter((args) => args.includes("+messages-search"));
  assert.equal(searches.length, 2);
  assert.ok(
    searches.every(
      (args) =>
        args.includes("--as") &&
        args.includes("user") &&
        !args.includes("--page-all"),
    ),
  );
});

test("initialization continues past a forbidden document without stopping live replies", async (t) => {
  const s = await session(t, {
    read_responses: {
      "drive +search": {
        results: [
          {
            title: "Restricted",
            result_meta: {
              token: "docRestricted",
              doc_types: "DOCX",
              url: "https://example.feishu.cn/docx/docRestricted",
            },
          },
          {
            title: "Work manual",
            result_meta: {
              token: "docAllowed",
              doc_types: "DOCX",
              url: "https://example.feishu.cn/docx/docAllowed",
              create_time: "1136160000",
            },
          },
        ],
        has_more: false,
      },
      docRestricted: { error: true },
      docAllowed: {
        document: {
          document_id: "docAllowed",
          content: "Document full text\nSpeaker: Other employee",
        },
      },
    },
  });
  await s.ready({ poll_interval_ms: 1000 });
  await s.request("start");
  const discovered = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
  });
  assert.equal(discovered.ok, true);
  assert.equal(discovered.result.discovered, 2);
  const forbidden = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
    cursor: discovered.result.next_cursor,
  });
  assert.equal(forbidden.ok, true);
  assert.equal(forbidden.result.failed, 1);
  assert.deepEqual(forbidden.result.issues, [
    { code: "SOURCE_UNAVAILABLE", count: 1 },
  ]);
  assert.ok(forbidden.result.next_cursor);
  const readable = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
    cursor: forbidden.result.next_cursor,
  });
  assert.equal(readable.result.items[0].source_id, "documents:docAllowed");
  assert.equal(
    readable.result.items[0].text,
    "Document full text\nSpeaker: Other employee",
  );
  assert.equal(readable.result.items[0].owner_authored, false);
  assert.equal(
    readable.result.items[0].url,
    "https://example.feishu.cn/docx/docAllowed",
  );
  assert.equal((await s.request("auth.status")).result.status, "running");
  assert.equal(JSON.stringify(forbidden).includes("fake-secret"), false);
  assert.equal(
    s.events.some(({ event }) => event === "inbound"),
    false,
  );
});

test("initialization discovers independent Minutes and Note content without recording access", async (t) => {
  const s = await session(t, {
    read_responses: {
      "minutes +search": {
        items: [{ token: "minuteone", display_info: "Recorded workshop" }],
        has_more: false,
      },
      minuteone: {
        minutes: [
          {
            minute_token: "minuteone",
            title: "Recorded workshop",
            artifacts: { summary: "A recorded decision", todos: [] },
          },
        ],
      },
      "vc +search": {
        items: [
          { id: "6911188411932033028", display_info: "Unrecorded planning" },
        ],
        has_more: false,
      },
      "/open-apis/vc/v1/meetings/6911188411932033028": {
        meeting: {
          id: "6911188411932033028",
          topic: "Unrecorded planning",
          note_id: "note_one",
          start_time: "1136160000",
        },
      },
      note_one: {
        note: {
          note_id: "note_one",
          note_display_type: "normal",
          note_doc_token: "noteDoc",
          verbatim_doc_token: "verbatimDoc",
        },
      },
      noteDoc: {
        document: {
          document_id: "noteDoc",
          content: "AI note: the next delivery is due Friday.",
        },
      },
      verbatimDoc: {
        document: {
          document_id: "verbatimDoc",
          content: "Employee: I own delivery.\nPeer: I own finance.",
        },
      },
    },
  });
  await s.ready({ routes: [] });
  const items = [];
  let cursor = null;
  for (let calls = 0; calls < 20; calls += 1) {
    const response = await s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "meetings",
      cursor,
    });
    assert.equal(response.ok, true);
    items.push(...response.result.items);
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.equal(cursor, null);
  assert.ok(items.some((item) => item.text.includes("A recorded decision")));
  assert.ok(
    items.some((item) => item.text.includes("AI note: the next delivery")),
  );
  assert.ok(items.some((item) => item.text.includes("Peer: I own finance.")));
  assert.ok(
    items.every(
      (item) => item.owner_authored === false && item.automation === false,
    ),
  );
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    calls.some((args) => args.includes("+detail") && args[1] === "vc"),
    false,
  );
  assert.equal(
    calls.some((args) => args.includes("--as") && args.includes("bot")),
    false,
  );
  assert.equal(
    calls.some((args) => args.includes("login")),
    false,
  );
});

test("Drive shortcuts enter the window by their target document's time", async (t) => {
  const before = "900000000";
  const s = await session(t, {
    read_responses: {
      "drive +search": { error: true },
      "/open-apis/drive/v1/files": {
        files: [
          {
            token: "shortcutA",
            type: "shortcut",
            name: "Old shortcut, edited target",
            modified_time: before,
            shortcut_info: {
              target_token: "editedTarget",
              target_type: "docx",
            },
          },
          {
            token: "shortcutB",
            type: "shortcut",
            name: "New shortcut, stale target",
            modified_time: editedInWindow,
            shortcut_info: { target_token: "staleTarget", target_type: "docx" },
          },
          {
            token: "shortcutC",
            type: "shortcut",
            name: "Target time unavailable",
            modified_time: editedInWindow,
            shortcut_info: {
              target_token: "unknownTarget",
              target_type: "docx",
            },
          },
        ],
        has_more: false,
      },
      "/open-apis/drive/v1/metas/batch_query": {
        metas: [
          {
            doc_token: "editedTarget",
            doc_type: "docx",
            create_time: before,
            latest_modify_time: editedInWindow,
          },
          {
            doc_token: "staleTarget",
            doc_type: "docx",
            create_time: before,
            latest_modify_time: before,
          },
        ],
      },
      editedTarget: {
        document: { document_id: "editedTarget", content: "Edited target" },
      },
      staleTarget: {
        document: { document_id: "staleTarget", content: "Stale target" },
      },
      unknownTarget: {
        document: { document_id: "unknownTarget", content: "Unknown target" },
      },
      "wiki +space-list": { spaces: [], has_more: false },
      "wiki nodes": { items: [], has_more: false },
    },
  });
  await s.ready({ routes: [] });
  const texts = [];
  const stats = {};
  let cursor = null;
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const response = await s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "documents",
      cursor,
    });
    assert.equal(response.ok, true);
    texts.push(...response.result.items.map((item) => item.text));
    for (const [key, amount] of Object.entries(response.result.stats || {}))
      stats[key] = (stats[key] || 0) + amount;
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.equal(cursor, null);
  assert.deepEqual(texts.sort(), ["Edited target", "Unknown target"]);
  assert.equal(stats.documents_drive_shortcut_target_time, 2);
  assert.equal(stats.documents_drive_outside_window, 1);
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  const query = calls.find((args) =>
    args.includes("/open-apis/drive/v1/metas/batch_query"),
  );
  assert.deepEqual(JSON.parse(query[query.indexOf("--data") + 1]), {
    request_docs: [
      { doc_token: "editedTarget", doc_type: "docx" },
      { doc_token: "staleTarget", doc_type: "docx" },
      { doc_token: "unknownTarget", doc_type: "docx" },
    ],
  });
});

test("Drive shortcuts keep their own time when the target query fails", async (t) => {
  const before = "900000000";
  const s = await session(t, {
    read_responses: {
      "drive +search": { error: true },
      "/open-apis/drive/v1/files": {
        files: [
          {
            token: "shortcutOld",
            type: "shortcut",
            name: "Old shortcut",
            modified_time: before,
            shortcut_info: { target_token: "oldTarget", target_type: "docx" },
          },
          {
            token: "shortcutNew",
            type: "shortcut",
            name: "New shortcut",
            modified_time: editedInWindow,
            shortcut_info: { target_token: "newTarget", target_type: "docx" },
          },
        ],
        has_more: false,
      },
      "/open-apis/drive/v1/metas/batch_query": { error: true },
      oldTarget: {
        document: { document_id: "oldTarget", content: "Old target" },
      },
      newTarget: {
        document: { document_id: "newTarget", content: "New target" },
      },
      "wiki +space-list": { spaces: [], has_more: false },
      "wiki nodes": { items: [], has_more: false },
    },
  });
  await s.ready({ routes: [] });
  const texts = [];
  const stats = {};
  let cursor = null;
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const response = await s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "documents",
      cursor,
    });
    assert.equal(response.ok, true);
    texts.push(...response.result.items.map((item) => item.text));
    for (const [key, amount] of Object.entries(response.result.stats || {}))
      stats[key] = (stats[key] || 0) + amount;
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.equal(cursor, null);
  assert.deepEqual(texts, ["New target"]);
  assert.equal(stats.documents_drive_shortcut_target_unavailable, 1);
  assert.equal(stats.documents_drive_outside_window, 1);
});

test("initialization can discover readable Drive and personal Wiki documents when search scope is absent", async (t) => {
  const s = await session(t, {
    read_responses: {
      "drive +search": { error: true },
      "/open-apis/drive/v1/files": {
        files: [{ token: "driveDoc", type: "docx", name: "Drive manual" }],
        has_more: false,
      },
      driveDoc: {
        document: { document_id: "driveDoc", content: "Drive content" },
      },
      "wiki +space-list": { spaces: [], has_more: false },
      "wiki nodes": {
        items: [
          {
            obj_token: "personalDoc",
            obj_type: "docx",
            obj_edit_time: editedInWindow,
            title: "Personal notes",
            has_child: false,
          },
        ],
        has_more: false,
      },
      personalDoc: {
        document: {
          document_id: "personalDoc",
          content: "Personal library content",
        },
      },
    },
  });
  await s.ready({ routes: [] });
  const texts = [];
  let cursor = null;
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const response = await s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "documents",
      cursor,
    });
    assert.equal(response.ok, true);
    texts.push(...response.result.items.map((item) => item.text));
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.equal(cursor, null);
  assert.deepEqual(texts, ["Drive content", "Personal library content"]);
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.ok(
    calls.some((args) => args.includes("/open-apis/wiki/v2/spaces/my_library")),
  );
  assert.ok(
    calls.some((args) => args.includes("/open-apis/wiki/v2/spaces/7000/nodes")),
  );
  assert.equal(
    calls.some((args) => args.includes("login")),
    false,
  );
});

test("initialization style samples exclude quoted voices and mark only confirmed outbound message ids", async (t) => {
  const s = await session(t);
  await s.ready({ poll_interval_ms: 1000 });
  await s.request("start");
  assert.equal(
    (
      await s.request("send", {
        bot_id: "bot_test",
        kind: "text",
        chat_id: "oc_allowed",
        text: "Identical wording",
        idempotency_key: "initialization-automation",
      })
    ).ok,
    true,
  );
  await s.request("stop");
  const owner = { id: "ou_owner", sender_type: "user" };
  await s.update({
    messages: [
      {
        message_id: "om_sent",
        chat_id: "oc_allowed",
        msg_type: "text",
        content: "Identical wording",
        sender: owner,
      },
      {
        message_id: "om_manual",
        chat_id: "oc_allowed",
        msg_type: "text",
        content: "Identical wording",
        sender: owner,
      },
      {
        message_id: "om_quoted",
        chat_id: "oc_allowed",
        msg_type: "post",
        content: "<quote>Peer's words</quote>\nOwner reply",
        sender: owner,
      },
    ],
  });
  const response = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "messages",
  });
  assert.equal(response.ok, true);
  assert.deepEqual(
    response.result.items.map((item) => [
      item.source_id,
      item.automation,
      item.owner_authored,
    ]),
    [
      ["messages:om_sent", true, true],
      ["messages:om_manual", false, true],
      ["messages:om_quoted", false, false],
    ],
  );
  assert.ok(response.result.items[2].text.includes("Peer's words"));
});

test("initialization reads complete unified transcript files and rejects outside paths while retaining summaries", async (t) => {
  const s = await session(t, {
    read_responses: {
      "minutes +search": {
        items: [
          { token: "badpathminute", display_info: "Restricted transcript" },
        ],
        has_more: false,
      },
      "vc +search": {
        items: [{ id: "123456789", display_info: "Unified planning" }],
        has_more: false,
      },
      "/open-apis/vc/v1/meetings/123456789": {
        meeting: { note_id: "unifiedNote" },
      },
      unifiedNote: {
        note: { note_display_type: "unified" },
        __transcript: "Employee: Original dated speech\nPeer: Separate voice",
      },
    },
  });
  const outside = join(s.dir, "outside-private-content.txt");
  await writeFile(outside, "MUST NEVER BE INGESTED");
  await s.update({
    read_responses: {
      "minutes +search": {
        items: [
          { token: "badpathminute", display_info: "Restricted transcript" },
        ],
        has_more: false,
      },
      badpathminute: {
        minutes: [
          {
            minute_token: "badpathminute",
            artifacts: {
              summary: "Available summary",
              transcript_file: outside,
            },
          },
        ],
      },
      "vc +search": {
        items: [{ id: "123456789", display_info: "Unified planning" }],
        has_more: false,
      },
      "/open-apis/vc/v1/meetings/123456789": {
        meeting: { note_id: "unifiedNote" },
      },
      unifiedNote: { note: { note_display_type: "unified" } },
      "note +transcript": {
        __transcript: "Employee: Original dated speech\nPeer: Separate voice",
      },
    },
  });
  await s.ready({ routes: [] });
  const items = [];
  const issues = [];
  let cursor = null;
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const response = await s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "meetings",
      cursor,
    });
    assert.equal(response.ok, true);
    items.push(...response.result.items);
    issues.push(...response.result.issues);
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.equal(cursor, null);
  assert.ok(items.some((item) => item.text.includes("Available summary")));
  assert.ok(items.some((item) => item.text.includes("Peer: Separate voice")));
  assert.equal(JSON.stringify(items).includes("MUST NEVER BE INGESTED"), false);
  assert.ok(issues.some((issue) => issue.code === "SOURCE_FAILED"));
});

test("initialization pauses for a truly expired credential instead of treating it as one forbidden source", async (t) => {
  const s = await session(t, {
    read_responses: { "drive +search": { credential_error: true } },
  });
  await s.ready({ poll_interval_ms: 1000 });
  await s.request("start");
  const response = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
  });
  assert.equal(response.ok, false);
  assert.equal(response.error.code, "AUTH_REQUIRED");
  assert.notEqual((await s.request("auth.status")).result.status, "running");
});

test("initialization never follows a transcript directory symlink outside private account data", async (t) => {
  const s = await session(t, {
    read_responses: {
      "minutes +search": {
        items: [{ token: "linkedminute" }],
        has_more: false,
      },
      linkedminute: {
        __transcript: "Outside transcript content",
        minutes: [
          {
            minute_token: "linkedminute",
            artifacts: { summary: "Safe summary" },
          },
        ],
      },
    },
  });
  await s.ready({ routes: [] });
  const outside = join(s.dir, "outside-account");
  await mkdir(outside);
  await symlink(
    outside,
    join(s.dir, "private data", "initialization"),
    process.platform === "win32" ? "junction" : "dir",
  );
  const discovery = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "meetings",
  });
  const result = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "meetings",
    cursor: discovery.result.next_cursor,
  });
  assert.equal(result.ok, true);
  assert.equal(
    JSON.stringify(result.result.items).includes("Outside transcript content"),
    false,
  );
  assert.ok(result.result.issues.some((item) => item.code === "SOURCE_FAILED"));
});

test("initialization reports a cycling search cursor instead of repeating history indefinitely", async (t) => {
  const s = await session(t, {
    pages: {
      "": {
        messages: [],
        has_more: true,
        page_token: "cursor-a",
        notice: "Search results may be incomplete",
      },
      "cursor-a": { messages: [], has_more: true, page_token: "cursor-b" },
      "cursor-b": { messages: [], has_more: true, page_token: "cursor-a" },
    },
  });
  await s.ready({ routes: [] });
  let response = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "messages",
  });
  assert.ok(
    response.result.issues.some((issue) => issue.code === "SEARCH_INCOMPLETE"),
  );
  for (let page = 0; page < 2; page += 1)
    response = await s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "messages",
      cursor: response.result.next_cursor,
    });
  assert.equal(response.result.next_cursor, null);
  assert.ok(
    response.result.issues.some(
      (issue) => issue.code === "INCOMPLETE_PAGINATION",
    ),
  );
});

test("initialization unions exhausted search, recursive Drive, team Wiki and personal library pages once per document", async (t) => {
  const document = (id) => ({
    document: { document_id: id, content: `Full body of ${id}` },
  });
  const s = await session(t, {
    read_responses: {
      "drive +search": {
        __pages: {
          ":": {
            results: [
              {
                title: "Search A",
                result_meta: { token: "searchA", doc_types: "DOCX" },
              },
            ],
            has_more: true,
            page_token: "search-next",
          },
          ":search-next": {
            results: [
              {
                title: "Search B",
                result_meta: { token: "searchB", doc_types: "DOCX" },
              },
            ],
            has_more: false,
          },
        },
      },
      "/open-apis/drive/v1/files": {
        __pages: {
          ":": {
            files: [
              { token: "searchA", type: "docx", name: "Same search A" },
              { token: "driveOnly", type: "docx", name: "Drive only" },
              { token: "folderOne", type: "folder", name: "Nested" },
            ],
            has_more: false,
          },
          "folderOne:": {
            files: [{ token: "nestedA", type: "docx", name: "Nested A" }],
            has_more: true,
            next_page_token: "folder-next",
          },
          "folderOne:folder-next": {
            files: [{ token: "nestedB", type: "docx", name: "Nested B" }],
            has_more: false,
          },
        },
      },
      "wiki +space-list": {
        __pages: {
          ":": {
            spaces: [{ space_id: "701" }],
            has_more: true,
            page_token: "space-next",
          },
          ":space-next": { spaces: [{ space_id: "702" }], has_more: false },
        },
      },
      "wiki nodes": {
        __pages: {
          "7000/:": {
            items: [
              {
                obj_token: "personalOnly",
                obj_type: "docx",
                obj_edit_time: editedInWindow,
                title: "Personal",
              },
            ],
            has_more: false,
          },
          "701/:": {
            items: [
              {
                obj_token: "teamFirst",
                obj_type: "docx",
                obj_edit_time: editedInWindow,
                title: "Team first",
                node_token: "nodeOne",
                has_child: true,
              },
            ],
            has_more: true,
            page_token: "node-next",
          },
          "701/:node-next": {
            items: [
              {
                obj_token: "teamNext",
                obj_type: "docx",
                obj_edit_time: editedInWindow,
                title: "Team next",
              },
            ],
            has_more: false,
          },
          "701/nodeOne:": {
            items: [
              {
                obj_token: "teamDeep",
                obj_type: "docx",
                obj_edit_time: editedInWindow,
                title: "Deep team",
              },
            ],
            has_more: false,
          },
          "702/:": {
            items: [
              {
                obj_token: "teamOther",
                obj_type: "docx",
                obj_edit_time: editedInWindow,
                title: "Other team",
              },
            ],
            has_more: false,
          },
        },
      },
      ...Object.fromEntries(
        [
          "searchA",
          "searchB",
          "driveOnly",
          "nestedA",
          "nestedB",
          "personalOnly",
          "teamFirst",
          "teamNext",
          "teamDeep",
          "teamOther",
        ].map((id) => [id, document(id)]),
      ),
    },
  });
  await s.ready({ routes: [] });
  const items = [];
  let cursor = null;
  for (let call = 0; call < 40; call += 1) {
    const response = await s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "documents",
      cursor,
    });
    assert.equal(response.ok, true);
    items.push(...response.result.items);
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.equal(cursor, null);
  assert.deepEqual(
    items.map((item) => item.source_id).sort(),
    [
      "searchA",
      "searchB",
      "driveOnly",
      "nestedA",
      "nestedB",
      "personalOnly",
      "teamFirst",
      "teamNext",
      "teamDeep",
      "teamOther",
    ]
      .map((id) => `documents:${id}`)
      .sort(),
  );
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    calls.filter((args) => args.includes("+fetch") && args.includes("searchA"))
      .length,
    1,
  );
  assert.equal(
    calls.filter((args) => args.includes("+search") && args[1] === "drive")
      .length,
    2,
  );
  assert.equal(
    calls.filter((args) => args.includes("/open-apis/drive/v1/files")).length,
    3,
  );
  assert.equal(calls.filter((args) => args.includes("+space-list")).length, 2);
  assert.equal(
    calls.filter((args) =>
      args.some((arg) =>
        /^\/open-apis\/wiki\/v2\/spaces\/\d+\/nodes$/.test(arg),
      ),
    ).length,
    5,
  );
});

test("initialization keeps document discovery paths independent after empty or incomplete pages and denied sources", async (t) => {
  const scenarios = [
    {
      name: "empty search and incomplete folder and personal pages",
      responses: {
        "drive +search": { results: [], has_more: false },
        "/open-apis/drive/v1/files": {
          __pages: {
            ":": {
              files: [
                { type: "folder", token: "firstFolder" },
                { type: "folder", token: "secondFolder" },
              ],
              has_more: false,
            },
            "firstFolder:": {
              files: [{ token: "partialFolderDoc", type: "docx" }],
              has_more: true,
            },
            "secondFolder:": {
              files: [{ token: "otherFolderDoc", type: "docx" }],
              has_more: false,
            },
          },
        },
        "wiki +space-list": { spaces: [{ space_id: "703" }], has_more: false },
        "wiki nodes": {
          __pages: {
            "7000/:": {
              items: [
                {
                  obj_token: "partialPersonalDoc",
                  obj_type: "docx",
                  obj_edit_time: editedInWindow,
                },
              ],
              has_more: true,
            },
            "703/:": {
              items: [
                {
                  obj_token: "accessibleTeamDoc",
                  obj_type: "docx",
                  obj_edit_time: editedInWindow,
                },
              ],
              has_more: false,
            },
          },
        },
      },
      ids: [
        "partialFolderDoc",
        "otherFolderDoc",
        "partialPersonalDoc",
        "accessibleTeamDoc",
      ],
      issues: ["INCOMPLETE_PAGINATION"],
    },
    {
      name: "incomplete search and denied Drive and space discovery",
      responses: {
        "drive +search": {
          results: [],
          has_more: true,
          notice: "Search results incomplete",
        },
        "/open-apis/drive/v1/files": { error: true },
        "wiki +space-list": { error: true },
        "wiki nodes": {
          items: [
            {
              obj_token: "personalStillReadable",
              obj_type: "docx",
              obj_edit_time: editedInWindow,
            },
          ],
          has_more: false,
        },
      },
      ids: ["personalStillReadable"],
      issues: [
        "SEARCH_INCOMPLETE",
        "INCOMPLETE_PAGINATION",
        "SOURCE_UNAVAILABLE",
      ],
    },
  ];
  for (const scenario of scenarios)
    await t.test(scenario.name, async (subtest) => {
      const s = await session(subtest, {
        read_responses: {
          ...scenario.responses,
          ...Object.fromEntries(
            scenario.ids.map((id) => [
              id,
              { document: { document_id: id, content: `Readable ${id}` } },
            ]),
          ),
        },
      });
      await s.ready({ routes: [] });
      const ids = [];
      const issues = [];
      let cursor = null;
      for (let call = 0; call < 25; call += 1) {
        const response = await s.request("initialization.collect", {
          start_time: initializationStart,
          end_time: initializationEnd,
          source: "documents",
          cursor,
        });
        assert.equal(response.ok, true);
        ids.push(...response.result.items.map((item) => item.source_id));
        issues.push(...response.result.issues.map((issue) => issue.code));
        cursor = response.result.next_cursor;
        if (!cursor) break;
      }
      assert.equal(cursor, null);
      assert.deepEqual(
        ids.sort(),
        scenario.ids.map((id) => `documents:${id}`).sort(),
      );
      for (const code of scenario.issues)
        assert.ok(issues.includes(code), code);
    });
});

test("initialization replays only a failed message page after explicit retry and keeps other sources available", async (t) => {
  const s = await session(t);
  await s.ready({ poll_interval_ms: 60000 });
  await s.request("start");
  const before = (await readFile(s.log, "utf8")).length;
  const row = (id) => ({
    message_id: id,
    chat_id: "oc_history",
    msg_type: "text",
    content: id,
    sender: { id: "ou_owner", sender_type: "user" },
  });
  const reads = {
    "+messages-search": {
      __pages: {
        ":": {
          messages: [row("om_before_failure")],
          has_more: true,
          page_token: "retry-message-page",
        },
        ":retry-message-page": {
          transient_error:
            "Fixture failure reading permission metadata with private detail",
        },
      },
    },
    "drive +search": {
      results: [
        {
          title: "Other source",
          result_meta: { token: "otherSourceDoc", doc_types: "DOCX" },
        },
      ],
      has_more: false,
    },
    otherSourceDoc: {
      document: {
        document_id: "otherSourceDoc",
        content: "Other source remains available",
      },
    },
  };
  await s.update({ read_responses: reads });
  const first = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "messages",
  });
  const cursor = structuredClone(first.result.next_cursor);
  assert.equal(first.result.items[0].source_id, "messages:om_before_failure");
  const failed = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "messages",
    cursor,
  });
  assert.equal(failed.ok, false);
  assert.equal(failed.error.code, "SOURCE_FAILED");
  assert.equal(JSON.stringify(failed).includes("private detail"), false);
  const discovered = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
  });
  const document = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
    cursor: discovered.result.next_cursor,
  });
  assert.equal(document.result.items[0].text, "Other source remains available");
  const calls = () =>
    readFile(s.log, "utf8").then((log) =>
      log
        .slice(before)
        .trim()
        .split("\n")
        .map(JSON.parse)
        .filter((args) => args.includes("+messages-search")),
    );
  assert.equal((await calls()).length, 2);
  reads["+messages-search"].__pages[":retry-message-page"] = {
    messages: [row("om_recovered_page")],
    has_more: false,
  };
  await s.update({ read_responses: reads });
  const recovered = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "messages",
    cursor,
  });
  assert.deepEqual(
    recovered.result.items.map((item) => item.source_id),
    ["messages:om_recovered_page"],
  );
  assert.deepEqual(
    (await calls()).map((args) =>
      args.includes("--page-token")
        ? args[args.indexOf("--page-token") + 1]
        : null,
    ),
    [null, "retry-message-page", "retry-message-page"],
  );
  assert.equal((await s.request("auth.status")).result.status, "running");
});

test("initialization retries an ID-only message detail failure before advancing to the next page", async (t) => {
  const row = (id) => ({
    message_id: id,
    chat_id: "oc_history",
    msg_type: "text",
    content: id,
    sender: { id: "ou_owner", sender_type: "user" },
  });
  const pages = {
    ":": {
      messages: [row("om_completed")],
      has_more: true,
      page_token: "detail-failed-page",
    },
    ":detail-failed-page": {
      message_ids: ["om_unread"],
      total: 1,
      has_more: true,
      page_token: "after-detail-page",
      note: "failed to fetch message details, returning ID list only",
    },
    ":after-detail-page": {
      messages: [row("om_after_details")],
      has_more: false,
    },
  };
  const s = await session(t, {
    read_responses: { "+messages-search": { __pages: pages } },
  });
  await s.ready({ routes: [] });
  const collect = (cursor) =>
    s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "messages",
      cursor,
    });
  const first = await collect(null);
  assert.equal(first.result.items[0].source_id, "messages:om_completed");
  const cursor = structuredClone(first.result.next_cursor);
  const failed = await collect(cursor);
  assert.equal(failed.ok, false);
  assert.equal(failed.error.code, "SOURCE_FAILED");
  const calls = async () =>
    (await readFile(s.log, "utf8"))
      .trim()
      .split("\n")
      .map(JSON.parse)
      .filter((args) => args.includes("+messages-search"))
      .map((args) =>
        args.includes("--page-token")
          ? args[args.indexOf("--page-token") + 1]
          : null,
      );
  assert.deepEqual(await calls(), [null, "detail-failed-page"]);
  pages[":detail-failed-page"] = {
    messages: [row("om_unread")],
    has_more: true,
    page_token: "after-detail-page",
  };
  await s.update({
    read_responses: { "+messages-search": { __pages: pages } },
  });
  const recovered = await collect(cursor);
  assert.deepEqual(
    recovered.result.items.map((item) => item.source_id),
    ["messages:om_unread"],
  );
  const next = await collect(recovered.result.next_cursor);
  assert.deepEqual(
    next.result.items.map((item) => item.source_id),
    ["messages:om_after_details"],
  );
  assert.equal(next.result.next_cursor, null);
  assert.deepEqual(await calls(), [
    null,
    "detail-failed-page",
    "detail-failed-page",
    "after-detail-page",
  ]);
  await s.update({
    read_responses: {
      "+messages-search": {
        messages: [],
        total: 0,
        has_more: false,
        page_token: "",
      },
    },
  });
  const empty = await collect(null);
  assert.equal(empty.ok, true);
  assert.deepEqual(empty.result.items, []);
  assert.deepEqual(empty.result.issues, []);
  assert.equal(empty.result.failed, 0);
  assert.equal(empty.result.next_cursor, null);
});

test("initialization retains a pending document and directory page for explicit transient retry", async (t) => {
  const body = (id) => ({ document: { document_id: id, content: id } });
  const reads = {
    "drive +search": {
      results: ["completedDoc", "retryDoc"].map((id) => ({
        title: id,
        result_meta: { token: id, doc_types: "DOCX" },
      })),
      has_more: false,
    },
    completedDoc: body("completedDoc"),
    retryDoc: { transient_error: "Temporary network failure" },
    "/open-apis/drive/v1/files": {
      __pages: {
        ":": {
          files: [{ token: "retryFolder", type: "folder" }],
          has_more: false,
        },
        "retryFolder:": { transient_error: "HTTP 503 from folder discovery" },
      },
    },
    nestedRecovered: body("nestedRecovered"),
  };
  const s = await session(t, { read_responses: reads });
  await s.ready({ routes: [] });
  const collect = (cursor) =>
    s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "documents",
      cursor,
    });
  let response = await collect(null);
  response = await collect(response.result.next_cursor);
  assert.equal(response.result.items[0].source_id, "documents:completedDoc");
  const bodyCursor = structuredClone(response.result.next_cursor);
  const failedBody = await collect(bodyCursor);
  assert.equal(failedBody.ok, false);
  assert.equal(failedBody.error.code, "SOURCE_FAILED");
  reads.retryDoc = body("retryDoc");
  await s.update({ read_responses: reads });
  response = await collect(bodyCursor);
  assert.deepEqual(
    response.result.items.map((item) => item.source_id),
    ["documents:retryDoc"],
  );
  response = await collect(response.result.next_cursor);
  const directoryCursor = structuredClone(response.result.next_cursor);
  const failedDirectory = await collect(directoryCursor);
  assert.equal(failedDirectory.ok, false);
  assert.equal(failedDirectory.error.code, "SOURCE_FAILED");
  reads["/open-apis/drive/v1/files"].__pages["retryFolder:"] = {
    files: [{ token: "nestedRecovered", type: "docx" }],
    has_more: false,
  };
  await s.update({ read_responses: reads });
  response = await collect(directoryCursor);
  response = await collect(response.result.next_cursor);
  assert.deepEqual(
    response.result.items.map((item) => item.source_id),
    ["documents:nestedRecovered"],
  );
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    calls.filter((args) => args[1] === "drive" && args.includes("+search"))
      .length,
    1,
  );
  assert.equal(
    calls.filter(
      (args) => args.includes("+fetch") && args.includes("completedDoc"),
    ).length,
    1,
  );
  assert.equal(
    calls.filter((args) => args.includes("+fetch") && args.includes("retryDoc"))
      .length,
    2,
  );
  assert.equal(
    calls.filter((args) => args.includes("/open-apis/drive/v1/files")).length,
    3,
  );
});

test("initialization replays failed meeting discovery and embedded artifact errors without replaying completed minutes", async (t) => {
  const reads = {
    "minutes +search": {
      __pages: {
        ":": { transient_error: "Network unavailable" },
        ":minutes-next": { transient_error: "HTTP 503 unavailable" },
      },
    },
    completedminute: {
      minutes: [
        {
          minute_token: "completedminute",
          artifacts: { summary: "Completed minute" },
        },
      ],
    },
    retryminute: {
      minutes: [
        { minute_token: "retryminute", error: "Request rate limit exceeded" },
      ],
    },
  };
  const s = await session(t, { read_responses: reads });
  await s.ready({ routes: [] });
  const collect = (cursor) =>
    s.request("initialization.collect", {
      start_time: initializationStart,
      end_time: initializationEnd,
      source: "meetings",
      cursor,
    });
  const failedDiscovery = await collect(null);
  assert.equal(failedDiscovery.ok, false);
  assert.equal(failedDiscovery.error.code, "SOURCE_FAILED");
  reads["minutes +search"].__pages[":"] = {
    items: [{ token: "completedminute" }, { token: "retryminute" }],
    has_more: true,
    page_token: "minutes-next",
  };
  await s.update({ read_responses: reads });
  let response = await collect(null);
  response = await collect(response.result.next_cursor);
  assert.ok(response.result.items[0].text.includes("Completed minute"));
  const minuteCursor = structuredClone(response.result.next_cursor);
  const failedMinute = await collect(minuteCursor);
  assert.equal(failedMinute.ok, false);
  assert.equal(failedMinute.error.code, "SOURCE_FAILED");
  reads.retryminute = {
    minutes: [
      {
        minute_token: "retryminute",
        artifacts: { summary: "Recovered minute" },
      },
    ],
  };
  await s.update({ read_responses: reads });
  response = await collect(minuteCursor);
  assert.ok(response.result.items[0].text.includes("Recovered minute"));
  const listCursor = structuredClone(response.result.next_cursor);
  const failedList = await collect(listCursor);
  assert.equal(failedList.ok, false);
  assert.equal(failedList.error.code, "SOURCE_FAILED");
  reads["minutes +search"].__pages[":minutes-next"] = {
    items: [],
    has_more: false,
  };
  await s.update({ read_responses: reads });
  response = await collect(listCursor);
  assert.equal(response.ok, true);
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    calls.filter(
      (args) => args.includes("+detail") && args.includes("completedminute"),
    ).length,
    1,
  );
  assert.equal(
    calls.filter(
      (args) => args.includes("+detail") && args.includes("retryminute"),
    ).length,
    2,
  );
  assert.deepEqual(
    calls
      .filter((args) => args[1] === "minutes" && args.includes("+search"))
      .map((args) =>
        args.includes("--page-token")
          ? args[args.indexOf("--page-token") + 1]
          : null,
      ),
    [null, null, "minutes-next", "minutes-next"],
  );
});

test("initialization binds every message page to one fixed task window", async (t) => {
  const s = await session(t, {
    pages: {
      "": { messages: [], has_more: true, page_token: "fixed-next" },
      "fixed-next": { messages: [], has_more: false },
    },
  });
  await s.ready({ routes: [] });
  for (const window of [
    {},
    { end_time: initializationEnd },
    { start_time: initializationStart },
    { start_time: initializationEnd, end_time: initializationEnd },
    { start_time: "2000-01-01T00:00:00", end_time: initializationEnd },
  ]) {
    const invalid = await s.request("initialization.collect", {
      source: "messages",
      ...window,
    });
    assert.equal(invalid.error.code, "INVALID_REQUEST");
  }
  const first = await s.request("initialization.collect", {
    source: "messages",
    start_time: initializationStart,
    end_time: initializationEnd,
  });
  assert.equal(first.result.next_cursor.start_time, initializationStart);
  assert.equal(first.result.next_cursor.end_time, initializationEnd);
  for (const window of [
    { start_time: initializationStart, end_time: "2030-01-02T00:00:00.000Z" },
    { start_time: "2000-01-02T00:00:00.000Z", end_time: initializationEnd },
  ]) {
    const changed = await s.request("initialization.collect", {
      source: "messages",
      cursor: first.result.next_cursor,
      ...window,
    });
    assert.equal(changed.error.code, "INVALID_REQUEST");
  }
  const second = await s.request("initialization.collect", {
    source: "messages",
    cursor: first.result.next_cursor,
    start_time: initializationStart,
    end_time: initializationEnd,
  });
  assert.equal(second.result.next_cursor, null);
  const queries = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse)
    .filter((args) => args.includes("+messages-search"));
  assert.equal(queries.length, 2);
  assert.deepEqual(
    queries.map((args) => [
      args[args.indexOf("--start") + 1],
      args[args.indexOf("--end") + 1],
    ]),
    [
      ["2000-01-01T08:00:00+08:00", "2030-01-01T08:00:00+08:00"],
      ["2000-01-01T08:00:00+08:00", "2030-01-01T08:00:00+08:00"],
    ],
  );
});

test("initialization keeps conversation fields from message search", async (t) => {
  const s = await session(t, {
    pages: {
      "": {
        messages: [
          {
            message_id: "om_group_reply",
            chat_id: "oc_fixture_group",
            chat_type: "topic",
            chat_name: "Fixture project group",
            msg_type: "text",
            content: "Synthetic group reply",
            create_time: "2020-01-02T03:04:05Z",
            sender: {
              id: "ou_friend",
              name: "Fixture Peer",
              sender_type: "user",
            },
            thread_id: "omt_fixture_thread",
          },
          {
            message_id: "om_private_reply",
            chat_id: "oc_fixture_private",
            chat_type: "p2p",
            chat_partner: { open_id: "ou_friend" },
            msg_type: "text",
            content: "Synthetic private reply",
            create_time: "2020-01-02T03:05:05Z",
            sender: { id: "ou_owner", name: "Employee", sender_type: "user" },
            reply_to: "om_fixture_parent",
          },
          {
            message_id: "om_unknown_chat",
            chat_id: "oc_fixture_unknown",
            msg_type: "text",
            content: "Synthetic message without chat context",
            create_time: "2020-01-02T03:06:05Z",
            sender: { id: "ou_friend", sender_type: "user" },
          },
        ],
        has_more: false,
      },
    },
  });
  await s.ready({ routes: [] });
  const page = await s.request("initialization.collect", {
    source: "messages",
    start_time: initializationStart,
    end_time: initializationEnd,
  });
  const fields = ({
    chat_type,
    chat_name,
    sender_name,
    thread_id,
    parent_id,
    peer_id,
    title,
  }) => ({
    chat_type,
    chat_name,
    sender_name,
    thread_id,
    parent_id,
    peer_id,
    title,
  });
  assert.deepEqual(page.result.items.map(fields), [
    {
      chat_type: "group",
      chat_name: "Fixture project group",
      sender_name: "Fixture Peer",
      thread_id: "omt_fixture_thread",
      parent_id: null,
      peer_id: null,
      title: "Fixture project group",
    },
    {
      chat_type: "p2p",
      chat_name: null,
      sender_name: "Employee",
      thread_id: null,
      parent_id: "om_fixture_parent",
      peer_id: "ou_friend",
      title: "Message",
    },
    {
      chat_type: null,
      chat_name: null,
      sender_name: null,
      thread_id: null,
      parent_id: null,
      peer_id: null,
      title: "Message",
    },
  ]);
});

test("initialization admits documents by last edit and windows meeting searches", async (t) => {
  const recent = String(Date.parse("2020-06-01T00:00:00Z") / 1000);
  const old = String(Date.parse("1999-06-01T00:00:00Z") / 1000);
  const future = String(Date.parse("2035-06-01T00:00:00Z") / 1000);
  const s = await session(t, {
    read_responses: {
      "drive +search": {
        results: [
          ["editedRecently", old, recent],
          ["createdRecently", recent, undefined],
          ["editedLongAgo", recent, old],
          ["undated", null, null],
          ["editedAfterCreation", old, future],
        ].map(([token, created, updated]) => ({
          title: token,
          result_meta: {
            token,
            doc_types: "DOCX",
            ...(created === undefined ? {} : { create_time: created }),
            ...(updated === undefined ? {} : { update_time: updated }),
          },
        })),
        has_more: false,
      },
      "/open-apis/drive/v1/files": { files: [], has_more: false },
      "wiki +space-list": { spaces: [], has_more: false },
      "wiki nodes": { items: [], has_more: false },
      "minutes +search": { items: [], has_more: false },
      "vc +search": { items: [], has_more: false },
    },
  });
  await s.ready({ routes: [] });
  const window = {
    start_time: initializationStart,
    end_time: initializationEnd,
  };
  const discovered = await s.request("initialization.collect", {
    source: "documents",
    ...window,
  });
  assert.equal(discovered.result.discovered, 5);
  assert.equal(discovered.result.skipped, 2);
  assert.deepEqual(discovered.result.issues, [
    { code: "OUTSIDE_WINDOW", count: 1 },
    { code: "DOCUMENT_UNDATED", count: 1 },
  ]);
  assert.deepEqual(discovered.result.stats, {
    documents_search_dated: 4,
    documents_search_outside_window: 1,
    documents_search_undated: 1,
  });
  // Documents have only a lower bound: an edit after task creation is still collected.
  assert.deepEqual(
    discovered.result.next_cursor.pending.map((item) => item.token),
    ["editedRecently", "createdRecently", "editedAfterCreation"],
  );
  let cursor = null;
  do {
    const page = await s.request("initialization.collect", {
      source: "meetings",
      cursor,
      ...window,
    });
    cursor = page.result.next_cursor;
  } while (cursor);
  const searches = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse)
    .filter((args) => ["minutes", "vc"].includes(args[1]));
  assert.equal(searches.length, 4);
  assert.ok(
    searches.every(
      (args) =>
        args[args.indexOf("--start") + 1] === "2000-01-01T08:00:00+08:00" &&
        args[args.indexOf("--end") + 1] === "2030-01-01T08:00:00+08:00",
    ),
  );
});

test("initialization windows Wiki nodes by the raw API edit and creation times", async (t) => {
  const recent = String(Date.parse("2020-06-01T00:00:00Z") / 1000);
  const old = String(Date.parse("1999-06-01T00:00:00Z") / 1000);
  const s = await session(t, {
    read_responses: {
      "drive +search": { results: [], has_more: false },
      "/open-apis/drive/v1/files": { files: [], has_more: false },
      "wiki library": { space: { space_id: "7001" } },
      "wiki +space-list": { spaces: [{ space_id: "7001" }], has_more: false },
      // Raw nodes API item shape: unix-second strings, no URL.
      "wiki nodes": {
        items: [
          {
            node_token: "nodeInside",
            obj_token: "wikiInside",
            obj_type: "docx",
            title: "Inside",
            has_child: false,
            obj_create_time: old,
            obj_edit_time: recent,
          },
          {
            node_token: "nodeOutside",
            obj_token: "wikiOutside",
            obj_type: "docx",
            title: "Outside",
            has_child: false,
            obj_create_time: old,
            obj_edit_time: old,
          },
          {
            node_token: "nodeUndated",
            obj_token: "wikiUndated",
            obj_type: "docx",
            title: "Undated",
            has_child: false,
          },
        ],
        has_more: false,
      },
      wikiInside: {
        document: { document_id: "wikiInside", content: "Inside content" },
      },
    },
  });
  await s.ready({ routes: [] });
  const items = [];
  const issues = [];
  const stats = {};
  let cursor = null;
  for (let call = 0; call < 20; call += 1) {
    const response = await s.request("initialization.collect", {
      source: "documents",
      start_time: initializationStart,
      end_time: initializationEnd,
      cursor,
    });
    assert.equal(response.ok, true);
    items.push(...response.result.items.map((item) => item.source_id));
    issues.push(...response.result.issues.map((item) => item.code));
    for (const [key, amount] of Object.entries(response.result.stats))
      stats[key] = (stats[key] || 0) + amount;
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.equal(cursor, null);
  assert.deepEqual(items, ["documents:wikiInside"]);
  assert.deepEqual(issues.sort(), ["DOCUMENT_UNDATED", "OUTSIDE_WINDOW"]);
  assert.deepEqual(stats, {
    documents_wiki_dated: 2,
    documents_wiki_outside_window: 1,
    documents_wiki_undated: 1,
  });
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  // The library's resolved space is listed once even when +space-list repeats it.
  assert.equal(
    calls.filter((args) =>
      args.includes("/open-apis/wiki/v2/spaces/7001/nodes"),
    ).length,
    1,
  );
  assert.equal(
    calls.some((args) => args.includes("+node-list")),
    false,
  );
});

test("initialization counts minutes and vc search errors by type only", async (t) => {
  const s = await session(t, {
    read_responses: {
      "minutes +search": { error: true },
      "vc +search": { resource_error: "fixture meeting search missing" },
    },
  });
  await s.ready({ routes: [] });
  const stats = {};
  let cursor = null;
  for (let call = 0; call < 10; call += 1) {
    const response = await s.request("initialization.collect", {
      source: "meetings",
      start_time: initializationStart,
      end_time: initializationEnd,
      cursor,
    });
    assert.equal(response.ok, true);
    for (const [key, amount] of Object.entries(response.result.stats))
      stats[key] = (stats[key] || 0) + amount;
    cursor = response.result.next_cursor;
    if (!cursor) break;
  }
  assert.deepEqual(stats, {
    meetings_minutes_search_SOURCE_UNAVAILABLE: 2,
    meetings_vc_search_COLLECTION_FAILED: 2,
  });
  assert.doesNotMatch(JSON.stringify(stats), /fixture|secret|permission/i);
});

test("initialization skips a missing document without making it a resumable network failure", async (t) => {
  const s = await session(t, {
    read_responses: {
      "drive +search": {
        results: ["missingDoc", "readableDoc"].map((id) => ({
          title: id,
          result_meta: { token: id, doc_types: "DOCX" },
        })),
        has_more: false,
      },
      missingDoc: {
        resource_error: "The network manual document was not found",
      },
      readableDoc: {
        document: {
          document_id: "readableDoc",
          content: "Accessible after missing resource",
        },
      },
    },
  });
  await s.ready({ routes: [] });
  const discovery = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
  });
  const missing = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
    cursor: discovery.result.next_cursor,
  });
  assert.equal(missing.ok, true);
  assert.equal(missing.result.failed, 1);
  const next = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
    cursor: missing.result.next_cursor,
  });
  assert.equal(next.result.items[0].text, "Accessible after missing resource");
});

test("initialization exposes a timed-out CLI page as an explicit retry without advancing discovery", async (t) => {
  const s = await session(t, {
    read_responses: {
      "drive +search": { hang_read: true, results: [], has_more: false },
    },
  });
  await s.ready({ routes: [] });
  const timedOut = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
  });
  assert.equal(timedOut.ok, false);
  assert.equal(timedOut.error.code, "SOURCE_FAILED");
  await s.update({
    read_responses: { "drive +search": { results: [], has_more: false } },
  });
  const resumed = await s.request("initialization.collect", {
    start_time: initializationStart,
    end_time: initializationEnd,
    source: "documents",
  });
  assert.equal(resumed.ok, true);
  const calls = (await readFile(s.log, "utf8"))
    .trim()
    .split("\n")
    .map(JSON.parse);
  assert.equal(
    calls.filter((args) => args[1] === "drive" && args.includes("+search"))
      .length,
    2,
  );
  assert.equal(
    calls.some((args) => args.includes("/open-apis/drive/v1/files")),
    false,
  );
});

test("session names come from granted reads and a failed lookup never stops the worker", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "haulbot-target-name-"));
  const cli = join(dir, "fake-cli");
  await writeFile(cli, "fake CLI is implemented by the injected runner");
  await mkdir(join(dir, "cli"));
  await writeFile(
    join(dir, "cli", "config.json"),
    JSON.stringify({
      apps: [
        { name: "employee-test", appId: "cli_1234567890abcdef", appSecret: "x" },
      ],
    }),
  );
  const calls = [];
  const worker = new FeishuWorker(
    () => {},
    async (_command, args) => {
      calls.push(args);
      const ok = (data) => ({ ok: true, identity: "user", data });
      let result;
      if (args.includes("status"))
        result = {
          appId: "cli_1234567890abcdef",
          identities: {
            user: {
              available: true,
              openId: "ou_owner",
              scope: REQUIRED_SCOPES.join(" "),
            },
          },
        };
      else if (args.includes("/open-apis/authen/v1/user_info"))
        result = ok({ open_id: "ou_owner", tenant_key: "tenant", name: "Me" });
      else if (args.includes("+chat-messages-list"))
        result = ok({
          messages: [
            { message_id: "om_1", sender: { id: "ou_owner", name: "Me" } },
            { message_id: "om_2", sender: { id: "ou_a", name: "Alex" } },
          ],
        });
      else if (args.includes("/open-apis/im/v1/chats/oc_denied"))
        throw Object.assign(new Error("failed"), {
          code: "EXIT_1",
          stderr: "Unauthorized: permission denied for this resource",
        });
      else assert.fail(`Unexpected CLI arguments: ${JSON.stringify(args)}`);
      return { stdout: JSON.stringify(result), stderr: "" };
    },
  );
  t.after(async () => {
    worker.state?.close();
    await rm(dir, { recursive: true, force: true });
  });
  await worker.configure({ cli_path: cli, data_dir: dir, profile: "employee-test" });
  await worker.dispatch("auth.status", {});
  assert.ok(worker.account);
  worker.running = true;
  const before = calls.length;
  const status = worker.currentStatus;

  assert.deepEqual(
    await worker.dispatch("targets.name", { kind: "user", id: "ou_a" }),
    { name: "Alex" },
  );
  assert.deepEqual(calls.at(-1).slice(0, 7), [
    "--profile=employee-test",
    "im", "+chat-messages-list", "--as", "user", "--user-id", "ou_a",
  ]);
  assert.deepEqual(
    await worker.dispatch("targets.name", { kind: "group", id: "oc_denied" }),
    { name: "" },
  );
  assert.equal(worker.running, true);
  assert.equal(worker.currentStatus, status);
  assert.ok(worker.account);
  // No contact API and no account re-check per name.
  assert.equal(calls.length - before, 2);
  assert.ok(!calls.flat().some((arg) => String(arg).includes("contact/v3")));
});

test("chat tools read any visible chat and send once per idempotency key", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "haulbot-chat-tools-"));
  const cli = join(dir, "fake-cli");
  await writeFile(cli, "fake CLI is implemented by the injected runner");
  await mkdir(join(dir, "cli"));
  await writeFile(
    join(dir, "cli", "config.json"),
    JSON.stringify({
      apps: [
        { name: "employee-test", appId: "cli_1234567890abcdef", appSecret: "x" },
      ],
    }),
  );
  const calls = [];
  let authorized = true;
  const worker = new FeishuWorker(
    () => {},
    async (_command, args, options) => {
      calls.push({ args, input: options.input });
      const ok = (data) => ({ ok: true, identity: "user", data });
      let result;
      if (args.includes("status"))
        result = {
          appId: "cli_1234567890abcdef",
          identities: {
            user: {
              available: authorized,
              openId: "ou_owner",
              scope: REQUIRED_SCOPES.join(" "),
            },
          },
        };
      else if (args.includes("/open-apis/authen/v1/user_info"))
        result = ok({ open_id: "ou_owner", tenant_key: "tenant", name: "Me" });
      else if (args.includes("+threads-messages-list"))
        result = ok({ messages: [{ message_id: "om_thread", content: "only this topic" }] });
      else if (args.includes("+chat-messages-list"))
        result = ok({
          messages: [
            {
              message_id: "om_1",
              msg_type: "post",
              create_time: "1765000000000",
              sender: { id: "ou_a", name: "Alex" },
              content:
                'see ![Image](img_k1) and <file key="file_k2" name="plan.pdf"/>',
            },
            {
              message_id: "om_2",
              msg_type: "text",
              deleted: true,
              content: "gone",
            },
          ],
          has_more: true,
          page_token: "next",
        });
      else if (args.includes("+messages-send"))
        result = ok({ message_id: "om_sent", chat_id: "oc_p2p" });
      else assert.fail(`Unexpected CLI arguments: ${JSON.stringify(args)}`);
      return { stdout: JSON.stringify(result), stderr: "" };
    },
  );
  t.after(async () => {
    worker.state?.close();
    await rm(dir, { recursive: true, force: true });
  });
  await worker.configure({ cli_path: cli, data_dir: dir, profile: "employee-test" });

  const page = await worker.dispatch("tool.messages", {
    user_id: "ou_a",
    limit: 10,
  });
  assert.deepEqual(page, {
    items: [
      {
        message_id: "om_1",
        sender: "Alex",
        time: "2025-12-06T05:46:40.000Z",
        text: "see  and",
        attachments: [
          { type: "image", name: "" },
          { type: "file", name: "plan.pdf" },
        ],
      },
    ],
    has_more: true,
    page_token: "next",
  });
  const list = calls.find(({ args }) => args.includes("+chat-messages-list"));
  assert.deepEqual(list.args.slice(0, 9), [
    "--profile=employee-test",
    "im", "+chat-messages-list", "--as", "user", "--user-id", "ou_a",
    "--page-size", "10",
  ]);
  for (const params of [{}, { chat_id: "oc_a", user_id: "ou_a" }])
    await assert.rejects(worker.dispatch("tool.messages", params), {
      code: "INVALID_TARGET",
    });
  await assert.rejects(
    worker.dispatch("tool.messages", { chat_id: "oc_a", limit: 51 }),
    { code: "INVALID_REQUEST" },
  );

  worker.configureRoutes({ routes: defaultRoutes });
  const topic = { bot_id: "bot_test", chat_id: "oc_allowed", thread_id: "omt_topic" };
  worker.state.add({
    ...topic, chat_type: "group", message_id: "om_source",
    activation_at: worker.routeActivations.oc_allowed.activated_at,
  }, "completed");
  const messages = await worker.dispatch("tool.messages", { ...topic, limit: 4 });
  assert.equal(messages.items[0].text, "only this topic");
  assert.deepEqual(calls.at(-1).args.slice(1, 11), [
    "im", "+threads-messages-list", "--as", "user", "--thread", "omt_topic",
    "--order", "desc", "--page-size", "4",
  ]);
  for (const changed of [{ thread_id: "omt_other" }, { chat_id: "oc_other" }, { bot_id: "other" }])
    await assert.rejects(worker.dispatch("tool.messages", { ...topic, ...changed }),
      { code: "CHAT_NOT_ALLOWED" });
  assert.equal(calls.filter(({ args }) => args.includes("+threads-messages-list")).length, 1);

  const send = { chat_id: "oc_any", text: "hello", idempotency_key: "k1" };
  const sent = await worker.dispatch("tool.send", send);
  assert.equal(sent.message_id, "om_sent");
  assert.ok(sent.sent_at);
  assert.equal(
    (await worker.dispatch("tool.send", send)).message_id,
    "om_sent",
  );
  const sends = calls.filter(({ args }) => args.includes("+messages-send"));
  assert.equal(sends.length, 1);
  assert.equal(sends[0].input, "hello");
  assert.ok(sends[0].args.includes("k1") && sends[0].args.includes("oc_any"));
  await assert.rejects(
    worker.dispatch("tool.send", { ...send, text: "other" }),
    { code: "IDEMPOTENCY_CONFLICT" },
  );

  authorized = false;
  await assert.rejects(
    worker.dispatch("tool.send", { ...send, idempotency_key: "k2" }),
    { code: "AUTH_REQUIRED" },
  );
  assert.equal(worker.state.outbound("k2"), undefined);
});


async function pendingReply(t) {
  const s = await session(t);
  await s.ready();
  assert.equal((await s.request("start")).ok, true);
  const message = {
    message_id: "om_review",
    chat_id: "oc_allowed",
    chat_type: "group",
    thread_id: "omt_topic",
    msg_type: "text",
    content: "question",
    create_time: new Date().toISOString(),
    mentions: [{ id: "ou_owner", name: "Employee" }],
    sender: { id: "ou_friend", sender_type: "user" },
  };
  await s.update({ messages: [message] });
  await s.until(() => s.events.some((e) => e.event === "inbound"));
  const { message_id, chat_id, thread_id } = message;
  const bot_id = "bot_test";
  const params = { bot_id, message_id, chat_id, thread_id, action: "send", text: "edited" };
  const state = async () => (await s.request("reply.states", { bot_id, ids: [message_id] })).result[message_id];
  assert.equal((await s.request("reply.decide", params)).error.code, "INBOUND_NOT_READY");
  assert.equal((await s.request("complete", { bot_id, message_id, outcome: "pending_reply" })).ok, true);
  assert.equal(await state(), "pending_reply");
  const calls = async () => (await readFile(s.log, "utf8")).trim().split("\n").map(JSON.parse);
  return { s, message, params, state, calls };
}

test("review survives restart and sends one edited reply only to its original group thread", async (t) => {
  const { s, params, state, calls } = await pendingReply(t);
  await s.restart();
  await s.ready();
  await s.request("start");
  assert.equal(await state(), "pending_reply");
  for (const change of [{ bot_id: "other" }, { chat_id: "oc_other" }, { thread_id: "" }, { message_id: "om_other" }]) {
    assert.equal((await s.request("reply.decide", { ...params, ...change })).ok, false);
  }
  const results = await Promise.all([s.request("reply.decide", params), s.request("reply.decide", params)]);
  assert.equal(results.filter((r) => r.ok).length, 1);
  assert.deepEqual(results.find((r) => r.ok).result, { identity: "user", message_id: "om_sent" });
  assert.equal(await state(), "completed");
  assert.equal((await s.request("reply.decide", params)).ok, false);
  const log = await calls();
  const replies = log.filter((args) => args.includes("+messages-reply"));
  assert.equal(replies.length, 1);
  assert.ok(replies[0].includes("om_review") && replies[0].includes("--reply-in-thread"));
  assert.deepEqual(log.filter(([name]) => name === "stdin"), [["stdin", "edited"]]);
  assert.equal(s.events.filter((e) => e.event === "inbound").length, 1);
});

for (const reason of ["skip", "manual", "disable", "uncertain"]) {
  test("review cannot be replayed after " + reason, async (t) => {
    const { s, message, params, state, calls } = await pendingReply(t);
    if (reason === "skip") {
      assert.equal((await s.request("reply.decide", { ...params, action: "cancel", text: null })).ok, true);
    } else if (reason === "manual") {
      const owner = { ...message, message_id: "om_answer", sender: { id: "ou_owner", sender_type: "user" },
        parent_id: message.message_id, content: "already answered", create_time: new Date().toISOString(), mentions: [] };
      await s.update({ messages: [message, owner] });
      for (let i = 0; i < 100 && (await state()) !== "answered"; i++)
        await new Promise((resolve) => setTimeout(resolve, 50));
    } else if (reason === "disable") {
      await s.request("routes.configure", { routes: [{ ...defaultRoutes[0], reply_mode: "off" }] });
    } else {
      await s.update({ fail_send: true });
      assert.equal((await s.request("reply.decide", params)).ok, false);
      await s.restart();
      await s.ready();
      await s.update({ fail_send: false });
      await s.request("start");
    }
    assert.equal(await state(), reason === "manual" ? "answered" : reason === "uncertain" ? "uncertain" : "cancelled");
    assert.equal((await s.request("reply.decide", params)).ok, false);
    assert.equal((await calls()).filter((args) => args.includes("+messages-reply")).length, reason === "uncertain" ? 1 : 0);
  });
}
