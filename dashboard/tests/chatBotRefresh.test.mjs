import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { effectScope, nextTick, reactive, ref, watch } from "vue";
import { parse } from "vue/compiler-sfc";

const { descriptor } = parse(readFileSync(
  new URL("../src/components/chat/Chat.vue", import.meta.url), "utf8",
));
const program = ts.createSourceFile("Chat.ts", descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const start = program.statements.find((node) => ts.isVariableStatement(node) &&
  node.declarationList.declarations.some((declaration) => declaration.name.getText(program) === "BOT_NAME_RETRY_MS"));
const end = program.statements.find((node) => ts.isFunctionDeclaration(node) && node.name?.text === "loadBots");
assert.ok(start && end, "load the production bot request state, watchers and unmount cleanup together");
const script = descriptor.scriptSetup.content.slice(start.getStart(program), end.end);
const response = (bots) => ({ data: { status: "ok", data: bots } });
const bot = (name = "研发小组", pending = false) => ({
  bot_id: "employee-test", name, type: "feishu_employee", enable: true, main_session_id: "local-main",
  sessions: pending ? [{ session_id: "recorded", name_pending: true }] : [],
});
const settle = async () => { await nextTick(); await new Promise(setImmediate); };

function setup(t) {
  const props = reactive({ active: true });
  const bots = ref([]), botsError = ref(false), botsLoaded = ref(false);
  const requests = [], timers = new Map(), errors = [], cleanup = [];
  let active = 0, peak = 0, timerId = 0, unmounted = false;
  const scope = effectScope();
  const context = vm.createContext({
    props, bots, botsError, botsLoaded, watch,
    onBeforeUnmount: (callback) => cleanup.push(callback),
    setTimeout: (callback, delay) => {
      timers.set(++timerId, { callback, delay });
      return timerId;
    },
    clearTimeout: (id) => timers.delete(id),
    console: { error: (...args) => errors.push(args) },
    chatApi: { listBots: () => new Promise((resolve, reject) => {
      peak = Math.max(peak, ++active);
      requests.push({
        resolve: (value) => { active--; resolve(value); },
        reject: (error) => { active--; reject(error); },
      });
    }) },
  });
  scope.run(() => vm.runInContext(ts.transpile(`${script}\nthis.loadBots = loadBots;`, {
    target: ts.ScriptTarget.ES2022,
  }), context));
  const unmount = () => {
    if (unmounted) return;
    unmounted = true;
    cleanup.forEach((callback) => callback());
    scope.stop();
  };
  t.after(unmount);
  return {
    props, bots, botsError, botsLoaded, requests, timers, errors, unmount,
    loadBots: context.loadBots,
    get active() { return active; },
    get peak() { return peak; },
    get scheduledTimers() { return timerId; },
    async returnToChat() {
      props.active = false;
      await nextTick();
      props.active = true;
      await nextTick();
    },
    fireTimer() {
      assert.equal(timers.size, 1);
      const [id, timer] = timers.entries().next().value;
      assert.equal(timer.delay, 4000);
      timers.delete(id);
      timer.callback();
    },
  };
}

test("returning from bot management refreshes bots without history or duplicate initial loading", async (t) => {
  const app = setup(t);
  assert.equal(app.requests.length, 0, "activation watch must not duplicate onMounted's request");
  // The existing onMounted call owns initial loading.
  const initial = app.loadBots();
  assert.equal(app.requests.length, 1);
  app.requests[0].resolve(response([]));
  await initial;
  assert.equal(app.bots.value.length, 0);

  app.props.active = false;
  await nextTick();
  assert.equal(app.requests.length, 1, "leaving chat must not refresh");
  app.props.active = true;
  await nextTick();
  app.requests[1].resolve(response([bot()]));
  await settle();
  assert.equal(app.botsLoaded.value, true);
  assert.equal(app.botsError.value, false);
  assert.equal(app.bots.value[0].name, "研发小组");
  assert.equal(app.bots.value[0].main_session_id, "local-main");
  assert.equal(app.bots.value[0].sessions.length, 0, "configured targets do not invent external sessions");
  await settle();
  assert.equal(app.requests.length, 2, "an active chat must not continuously refresh");

  await app.returnToChat();
  app.requests[2].resolve(response([]));
  await settle();
  assert.equal(app.requests.length, 3);
  assert.equal(app.bots.value.length, 0, "later management changes are also reflected");
  assert.equal(app.peak, 1);
});

for (const outcome of ["success", "failure"]) {
  test(`returns and retries coalesce while an older ${outcome} cannot publish state or retry names`, async (t) => {
    const app = setup(t);
    app.bots.value = [bot("already shown")];
    const shown = app.bots.value;
    const initial = app.loadBots();
    await app.returnToChat();
    await app.returnToChat();
    void app.loadBots();
    assert.equal(app.requests.length, 1, "all refresh entrances share the in-flight request");

    if (outcome === "success") app.requests[0].resolve(response([bot("stale", true)]));
    else app.requests[0].reject(new Error("stale failure"));
    await settle();
    assert.equal(app.requests.length, 2, "several invalidations produce one follow-up read");
    assert.equal(app.active, 1);
    assert.equal(app.bots.value, shown);
    assert.equal(app.botsError.value, false);
    assert.equal(app.botsLoaded.value, false);
    assert.equal(app.timers.size, 0);
    assert.equal(app.errors.length, 0);

    // Another return while the follow-up is pending invalidates it too.
    await app.returnToChat();
    if (outcome === "success") app.requests[1].reject(new Error("another stale failure"));
    else app.requests[1].resolve(response([bot("also stale", true)]));
    await settle();
    assert.equal(app.requests.length, 3);
    assert.equal(app.bots.value, shown);
    assert.equal(app.botsError.value, false);
    assert.equal(app.botsLoaded.value, false);
    assert.equal(app.timers.size, 0);
    assert.equal(app.errors.length, 0);

    app.requests[2].resolve(response([bot("latest")]));
    await initial;
    assert.equal(app.bots.value[0].name, "latest");
    assert.equal(app.botsLoaded.value, true);
    assert.equal(app.botsError.value, false);
    assert.equal(app.peak, 1);
  });
}

test("the current failure remains visible and returning can recover", async (t) => {
  const app = setup(t);
  const initial = app.loadBots();
  app.requests[0].resolve({ data: { status: "error", message: "current failure" } });
  await initial;
  assert.equal(app.botsError.value, true);
  assert.equal(app.botsLoaded.value, true);
  assert.equal(app.errors.length, 1);
  assert.equal(app.timers.size, 0);
  await app.returnToChat();
  assert.equal(app.botsError.value, false);
  app.requests[1].resolve(response([bot()]));
  await settle();
  assert.equal(app.bots.value.length, 1);
  assert.equal(app.botsError.value, false);
});

test("name retries share request ownership and stale results do not consume the retry budget", async (t) => {
  const app = setup(t);
  const initial = app.loadBots();
  app.requests[0].resolve(response([bot("pending", true)]));
  await initial;
  app.fireTimer();
  assert.equal(app.requests.length, 2);
  await app.returnToChat();
  assert.equal(app.requests.length, 2);
  app.requests[1].resolve(response([bot("stale", true)]));
  await settle();
  assert.equal(app.requests.length, 3);
  assert.equal(app.timers.size, 0);
  assert.equal(app.scheduledTimers, 1);
  app.requests[2].resolve(response([bot("pending", true)]));
  await settle();
  for (let retry = 0; retry < 3; retry++) {
    app.fireTimer();
    app.requests.at(-1).resolve(response([bot("pending", true)]));
    await settle();
  }
  assert.equal(app.scheduledTimers, 4, "the existing four-retry limit is preserved");
  assert.equal(app.timers.size, 0);
  assert.equal(app.peak, 1);
});

test("returning clears a scheduled name retry before the fresh read", async (t) => {
  const app = setup(t);
  const initial = app.loadBots();
  app.requests[0].resolve(response([bot("pending", true)]));
  await initial;
  assert.equal(app.timers.size, 1);
  await app.returnToChat();
  assert.equal(app.timers.size, 0);
  assert.equal(app.requests.length, 2);
  app.requests[1].resolve(response([bot()]));
  await settle();
  assert.equal(app.timers.size, 0);
});

for (const outcome of ["success", "failure"]) {
  test(`unmount invalidates a pending ${outcome} and its queued refresh`, async (t) => {
    const app = setup(t);
    app.bots.value = [bot("already shown")];
    const shown = app.bots.value;
    const initial = app.loadBots();
    await app.returnToChat();
    app.unmount();
    if (outcome === "success") app.requests[0].resolve(response([bot("late", true)]));
    else app.requests[0].reject(new Error("late failure"));
    await initial;
    await app.loadBots();
    assert.equal(app.requests.length, 1, "no queued or new requests survive unmount");
    assert.equal(app.bots.value, shown);
    assert.equal(app.botsError.value, false);
    assert.equal(app.botsLoaded.value, false);
    assert.equal(app.timers.size, 0);
    assert.equal(app.errors.length, 0);
  });
}

test("unmount clears a scheduled name retry", async (t) => {
  const app = setup(t);
  const initial = app.loadBots();
  app.requests[0].resolve(response([bot("pending", true)]));
  await initial;
  assert.equal(app.timers.size, 1);
  app.unmount();
  assert.equal(app.timers.size, 0);
  await app.loadBots();
  assert.equal(app.requests.length, 1);
});
