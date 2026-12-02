import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import {
  mkdtemp,
  mkdir,
  writeFile,
  readFile,
  rm,
  chmod,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath, pathToFileURL } from "node:url";
import { test } from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import { FeishuWorker, REQUIRED_SCOPES } from "./transport.mjs";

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

test("polling retains the manual review guard for a gap greater than 24 hours", async (t) => {
  const s = await pollingSession(t);
  const cursor = s.now - 86_400_001;
  s.worker.state.set("cursor", cursor);
  await assert.rejects(s.worker.start(), { code: "POLL_GAP" });
  assert.equal(s.worker.running, false);
  assert.equal(s.worker.state.get("cursor"), cursor);
  await s.tick(60_000);
  assert.equal(s.searches.length, 0);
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
    )},String(process.pid));setInterval(()=>{},1000);} else {const config=JSON.parse(fs.readFileSync(require('node:path').join(process.env.LARKSUITE_CLI_CONFIG_DIR,'config.json'),'utf8'));const app=config.apps.find(app=>app.name===value('--profile'));console.log(JSON.stringify({appId:app?.appId,identity:state.unauthorized?'none':'user',identities:{user:{available:!state.unauthorized,openId:'ou_owner',scope:state.scopes??${JSON.stringify(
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
else if (args.includes('+chat-list')||args.includes('+chat-search')) ok(state.group_pages?.[args.includes('--page-token')?value('--page-token'):'']||{chats:state.groups||[],has_more:false});
else if (args.includes('+search-user')) ok({users:state.users||[],has_more:!!state.users_more});
else if (args.includes('+messages-search')) ok(state.pages?.[args.includes('--page-token')?value('--page-token'):'']||{messages:state.messages,has_more:!!state.has_more,notice:state.notice||''});
else if (args.includes('+messages-resources-download')) {const path=require('node:path');const output=value('--output')+(!path.extname(value('--output'))?(state.download_extension||''):'');fs.writeFileSync(output,Buffer.from('fake-media'));ok({saved_path:state.saved_path||path.resolve(output),size_bytes:10});}
else if (args.some(v=>v.startsWith('/open-apis/im/v1/messages/'))) {
 const id = args.find(v=>v.startsWith('/open-apis/im/v1/messages/')).split('/').pop();
 const row = state.messages.find(v=>v.message_id===id);
 ok({items:[{...row,body:{content:row.body?.content||JSON.stringify({text:row.content})}}]});
} else if (args.includes('+messages-send')||args.includes('+messages-reply')) {
 if (state.fail_send || (state.fail_keys||[]).includes(value('--idempotency-key'))) {console.error(state.error_text||'temporary network error');process.exit(1);}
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
    2,
  );
  const message = (message_id, chat_id, chat_type, sender = "ou_person") => ({
    message_id,
    chat_id,
    chat_type,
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

test("verified partial grants expose safe group and people search only with the required permission", async (t) => {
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
  assert.equal(
    (await s.request("targets.search", { kind: "user", query: "Alex" })).error
      .code,
    "MISSING_SCOPE",
  );
  await s.update({ scopes: "contact:user:search" });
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
  assert.deepEqual(status.result, configured.result);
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
    "config",
    "init",
    "--app-id",
    "cli_1234567890abcdef",
    "--app-secret-stdin",
    "--brand",
    "feishu",
    "--name",
    "employee-test",
    "--profile",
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

test("a generated reply is retried as delivery only and is confirmed without another inbound event", async (t) => {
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
  await s.update({ messages: [message], fail_send: true });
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
  await s.update({ messages: [first], fail_keys: ["part-two"] });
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
