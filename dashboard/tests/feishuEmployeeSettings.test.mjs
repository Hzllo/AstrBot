import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, reactive, ref, watch } from "vue";

const source = readFileSync(
  new URL(
    "../src/components/platform/FeishuEmployeeSettings.vue",
    import.meta.url,
  ),
  "utf8",
).match(/<script setup>([\s\S]*?)<\/script>/)[1];
const program = ts.createSourceFile(
  "settings.js",
  source,
  ts.ScriptTarget.Latest,
  true,
);
const script = program.statements
  .filter((node) => !ts.isImportDeclaration(node))
  .map((node) => node.getText(program))
  .join("\n");
const plain = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => {
  for (let index = 0; index < 10; index++) await Promise.resolve();
};
const response = (data) => ({ data: { status: "ok", data } });
const empty = () => response({ items: [], has_more: false, page_token: "" });
const verified = (extra = {}) => ({
  status: "authorized",
  account: {
    open_id: "ou_employee",
    tenant_key: "test-tenant",
    name: "Employee",
  },
  scope: ["im:chat:read", "contact:user:search"],
  missing_scopes: [],
  ...extra,
});
const bot = (extra = {}) => ({
  type: "feishu_employee",
  id: "immutable-id",
  name: "Bot A",
  enable: false,
  reply_mode: "smart",
  reply_delay_seconds: 60,
  group_targets: [],
  private_targets: [],
  ...extra,
});

test("editing scope and enabling a bot keep its own reply option", () => {
  const app = session({ model: bot({ reply_mode: undefined }) });
  app.update("enable", true);
  assert.equal(app.props.modelValue.reply_mode, "smart");
  for (const mode of ["off", "auto", "smart"]) {
    app.update("reply_mode", mode);
    app.updateTargets("group", []);
    assert.equal(app.props.modelValue.reply_mode, mode);
  }
  app.unmount();
});

test("connection navigation confirms only dirty forms, cancels without changes and never saves a bot", async () => {
  for (const dirty of [false, true]) {
    let accepted = false;
    const app = session({ hasUnsavedChanges: dirty, confirm: async () => accepted });
    const original = plain(app.props.modelValue);
    await app.openConnection();
    assert.deepEqual(app.navigations, dirty ? [] : [{ name: "FeishuEmployee" }]);
    assert.equal(app.confirmations.length, Number(dirty));
    if (dirty) {
      assert.equal(app.confirmations[0].cancelText, "employee.keepEditing");
      assert.equal(app.confirmations[0].confirmText, "employee.discardAndConnect");
      accepted = true;
      await app.openConnection();
      assert.deepEqual(app.navigations, [{ name: "FeishuEmployee" }]);
    }
    assert.deepEqual(plain(app.props.modelValue), original);
    assert.equal(app.events.length, 0);
    assert.equal(app.requests.length, 0);
    app.unmount();
  }
});

test("an outstanding leave confirmation cannot navigate after unmount or open twice", async () => {
  let finish;
  const app = session({ hasUnsavedChanges: true, confirm: () => new Promise(resolve => { finish = resolve; }) });
  const leaving = app.openConnection();
  await app.openConnection();
  assert.equal(app.confirmations.length, 1);
  app.unmount();
  finish(true);
  await leaving;
  assert.deepEqual(app.navigations, []);
  assert.equal(app.events.length, 0);
});

function session({ get = empty, model = bot(), reflect = true, hasUnsavedChanges = false,
  confirm = async () => false } = {}) {
  const props = reactive({ modelValue: model, hasUnsavedChanges });
  const requests = [];
  const events = [];
  const navigations = [];
  const confirmations = [];
  const timers = new Map();
  const watchers = [];
  let timerId = 0;
  let cleanup;
  const context = vm.createContext({
    computed,
    reactive,
    ref,
    watch: (...args) => {
      const stop = watch(...args);
      watchers.push(stop);
      return stop;
    },
    defineProps: () => props,
    defineEmits:
      () =>
      (...event) => {
        events.push(event);
        if (reflect && event[0] === "update:modelValue")
          props.modelValue = event[1];
      },
    useModuleI18n: () => ({ tm: (key) => key }),
    useRouter: () => ({ push: async route => { navigations.push(plain(route)); } }),
    useConfirmDialog: () => async options => { confirmations.push(plain(options)); return confirm(); },
    pluginExtensionApi: {
      get: async (path, config) => {
        requests.push([path, plain(config.params)]);
        return get(config.params);
      },
    },
    setTimeout: (callback) => {
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout: (id) => timers.delete(id),
    onBeforeUnmount: (callback) => {
      cleanup = callback;
    },
  });
  vm.runInContext(
    `${script}\nglobalThis.binding = { accountStatus, canSearch, searches, targetItems, update, updateTargets, scheduleSearch, searchTargets, openConnection };`,
    context,
  );
  return {
    ...context.binding,
    props,
    requests,
    events,
    navigations,
    confirmations,
    timers,
    async status(value) {
      context.binding.accountStatus.value = value;
      await settle();
    },
    async flushTimers() {
      const pending = [...timers.entries()];
      timers.clear();
      for (const [, callback] of pending) callback();
      await settle();
    },
    unmount() {
      cleanup();
      watchers.forEach((stop) => stop());
    },
  };
}

test("authorization alone does not choose targets or enable replies, and discovery requires its actual permission", async () => {
  const app = session();
  await app.status(verified({ scope: [] }));
  await app.flushTimers();
  app.scheduleSearch("user", "Ada");
  await app.flushTimers();
  assert.equal(app.requests.length, 0);
  assert.deepEqual(plain(app.canSearch.value), { group: false, user: false });

  await app.status(
    verified({
      status: "unauthorized",
      missing_scopes: ["im:message.send_as_user"],
    }),
  );
  await app.flushTimers();
  assert.deepEqual(app.requests, [
    ["haulbot_feishu_employee/targets", { kind: "group", query: "" }],
    ["haulbot_feishu_employee/targets", { kind: "user", query: "Ada" }],
  ]);
  assert.equal(
    app.accountStatus.value.missing_scopes[0],
    "im:message.send_as_user",
  );
  assert.equal(app.events.length, 0);
  assert.equal(app.props.modelValue.enable, false);
  assert.deepEqual(plain(app.props.modelValue.group_targets), []);
  app.unmount();
});

test("groups can list joined chats, while people require a typed name and a verified employee", async () => {
  const app = session();
  await app.status(
    verified({ account: { open_id: "ou_employee", name: "Employee" } }),
  );
  await app.flushTimers();
  assert.equal(app.requests.length, 0);
  await app.status(verified());
  await app.flushTimers();
  assert.deepEqual(app.requests, [
    ["haulbot_feishu_employee/targets", { kind: "group", query: "" }],
  ]);
  app.scheduleSearch("user", "   ");
  await app.flushTimers();
  assert.equal(app.requests.length, 1);
  app.scheduleSearch("user", "  Ada Employee ");
  assert.equal(app.searches.user.query, "  Ada Employee ");
  await app.flushTimers();
  assert.deepEqual(app.requests.at(-1), [
    "haulbot_feishu_employee/targets",
    { kind: "user", query: "Ada Employee" },
  ]);
  app.unmount();
});

test("named selections emit only the final bot contract and keep private targets separate from groups", async () => {
  const app = session({
    model: bot({
      allow_all_chats: true,
      allowed_chat_ids: ["oc_obsolete"],
      app_id: "discard-test-app",
      app_secret: "discard-test-secret",
    }),
    get: ({ kind }) =>
      response({
        items: [
          kind === "group"
            ? { id: "oc_dispatch", name: "Dispatch", description: "Operations" }
            : { id: "ou_ada", name: "Ada", description: "Dispatch team" },
        ],
        has_more: false,
        page_token: "",
      }),
  });
  await app.status(verified());
  await app.flushTimers();
  app.scheduleSearch("user", "Ada");
  await app.flushTimers();
  app.updateTargets("group", ["oc_dispatch", "oc_dispatch", "oc_unlisted"]);
  app.updateTargets("user", ["ou_ada", "oc_dispatch", "ou_unlisted"]);
  assert.deepEqual(
    plain(app.props.modelValue),
    bot({
      group_targets: [{ id: "oc_dispatch", name: "Dispatch" }],
      private_targets: [{ id: "ou_ada", name: "Ada" }],
    }),
  );
  app.scheduleSearch("group", "another group");
  app.scheduleSearch("user", "another name");
  assert.equal(app.targetItems.value.group[0].name, "Dispatch");
  assert.equal(app.targetItems.value.user[0].name, "Ada");
  app.unmount();
});

test("debounced searches discard older results and errors without mixing group and people results", async () => {
  const pending = new Map();
  const app = session({
    get: ({ kind, query }) => {
      if (!query) return empty();
      return new Promise((resolve, reject) =>
        pending.set(`${kind}:${query}`, { resolve, reject }),
      );
    },
  });
  await app.status(verified());
  await app.flushTimers();
  app.scheduleSearch("user", "A");
  app.scheduleSearch("user", "Ada");
  await app.flushTimers();
  assert.equal(pending.has("user:A"), false);
  app.scheduleSearch("user", "Bea");
  app.scheduleSearch("group", "Operations");
  await app.flushTimers();
  pending
    .get("user:Bea")
    .resolve(
      response({ items: [{ id: "ou_bea", name: "Bea" }], has_more: false }),
    );
  pending.get("group:Operations").resolve(
    response({
      items: [{ id: "oc_ops", name: "Operations" }],
      has_more: false,
    }),
  );
  await settle();
  pending.get("user:Ada").reject(new Error("Obsolete search failure"));
  await settle();
  assert.deepEqual(plain(app.searches.user.items), [
    { id: "ou_bea", name: "Bea" },
  ]);
  assert.deepEqual(plain(app.searches.group.items), [
    { id: "oc_ops", name: "Operations" },
  ]);
  assert.equal(app.searches.user.error, "");
  assert.equal(app.searches.user.busy, false);
  app.unmount();
});

test("account changes, permission revocation and unmount reject stale target responses", async () => {
  const pending = [];
  const app = session({
    get: ({ kind }) =>
      kind === "group"
        ? empty()
        : new Promise((resolve) => pending.push(resolve)),
  });
  await app.status(verified());
  await app.flushTimers();
  app.scheduleSearch("user", "Ada");
  await app.flushTimers();
  await app.status(
    verified({
      account: {
        open_id: "ou_new",
        tenant_key: "test-tenant",
        name: "New employee",
      },
    }),
  );
  await app.flushTimers();
  pending[0](
    response({
      items: [{ id: "ou_old", name: "Old result" }],
      has_more: true,
      page_token: "old",
    }),
  );
  await settle();
  assert.deepEqual(plain(app.searches.user.items), []);
  assert.equal(app.searches.user.busy, true);
  await app.status(verified({ scope: ["im:chat:read"] }));
  pending[1](
    response({
      items: [{ id: "ou_stale", name: "Revoked result" }],
      has_more: false,
    }),
  );
  await settle();
  assert.deepEqual(plain(app.searches.user.items), []);
  assert.equal(app.canSearch.value.user, false);
  await app.status(verified());
  await app.flushTimers();
  app.unmount();
  pending[2](
    response({
      items: [{ id: "ou_late", name: "Late result" }],
      has_more: false,
    }),
  );
  await settle();
  assert.deepEqual(plain(app.searches.user.items), []);
  assert.equal(app.timers.size, 0);
});

test("group pagination merges results and keeps named selections after a safe server error", async () => {
  let pages = 0;
  const app = session({
    get: ({ page_token }) => {
      if (!page_token)
        return response({
          items: [{ id: "oc_one", name: "One" }],
          has_more: true,
          page_token: "next-page",
        });
      if (++pages === 1)
        throw {
          response: {
            data: { message: "Search permission expired. Authorize again." },
          },
        };
      return response({
        items: [
          { id: "oc_one", name: "One" },
          { id: "oc_two", name: "Two" },
        ],
        has_more: false,
        page_token: "",
      });
    },
  });
  await app.status(verified());
  await app.flushTimers();
  app.updateTargets("group", ["oc_one"]);
  await app.searchTargets("group", true);
  assert.equal(
    app.searches.group.error,
    "Search permission expired. Authorize again.",
  );
  assert.deepEqual(plain(app.props.modelValue.group_targets), [
    { id: "oc_one", name: "One" },
  ]);
  assert.equal(app.timers.size, 0);
  await app.searchTargets("group", true);
  assert.deepEqual(plain(app.searches.group.items), [
    { id: "oc_one", name: "One" },
    { id: "oc_two", name: "Two" },
  ]);
  assert.equal(app.searches.group.hasMore, false);
  assert.equal(app.searches.group.error, "");
  assert.equal(app.requests.at(-1)[1].page_token, "next-page");
  app.unmount();
});

test("people search without a continuation token offers narrowing instead of inventing a page", async () => {
  const app = session({
    get: ({ kind }) =>
      kind === "group"
        ? empty()
        : response({ items: [{ id: "ou_ada", name: "Ada" }], has_more: true }),
  });
  await app.status(verified());
  await app.flushTimers();
  app.scheduleSearch("user", "Ada");
  await app.flushTimers();
  assert.equal(app.searches.user.hasMore, true);
  assert.equal(app.searches.user.pageToken, "");
  app.unmount();
});

test("the per-bot enable switch preserves selected scopes without changing shared authorization", () => {
  const original = bot({
    group_targets: [{ id: "oc_ops", name: "Operations" }],
    private_targets: [{ id: "ou_ada", name: "Ada" }],
  });
  const app = session({ model: original });
  app.update("enable", true);
  app.update("enable", false);
  assert.deepEqual(plain(app.props.modelValue), original);
  assert.equal(app.events.length, 2);
  assert.equal(app.events[0][1].enable, true);
  assert.equal(app.events[1][1].enable, false);
  assert.equal(app.requests.length, 0);
  assert.equal(app.accountStatus.value.status, "unauthorized");
  app.unmount();
});
