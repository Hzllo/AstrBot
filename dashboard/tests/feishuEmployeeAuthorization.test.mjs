import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, ref } from "vue";
import { safeAuthorizationUrl } from "../src/utils/platformTemplates.mjs";

const source = readFileSync(
  new URL(
    "../src/components/platform/FeishuEmployeeAuthorization.vue",
    import.meta.url,
  ),
  "utf8",
).match(/<script setup>([\s\S]*?)<\/script>/)[1];
const program = ts.createSourceFile(
  "authorization.js",
  source,
  ts.ScriptTarget.Latest,
  true,
);
const script = program.statements
  .filter((node) => !ts.isImportDeclaration(node))
  .map((node) => node.getText(program))
  .join("\n");
const settle = async () => {
  for (let index = 0; index < 10; index++) await Promise.resolve();
};
const response = (data) => ({ data: { status: "ok", data } });
const qr = (stage) => ({
  status: "authorizing",
  app_ready: stage === "employee",
  authorization: {
    stage,
    verification_url: `https://accounts.feishu.cn/${stage}`,
    user_code: "test-code",
    expires_in: 300,
  },
});

async function session({ get, post, disabled = false } = {}) {
  const requests = [];
  const timers = new Map();
  const props = { botId: "my employee", disabled };
  let reset;
  let unmount;
  let timerId = 0;
  const context = vm.createContext({
    ref,
    computed,
    safeAuthorizationUrl,
    defineProps: () => props,
    useModuleI18n: () => ({ tm: (key) => key }),
    pluginExtensionApi: {
      get: async (path) => {
        requests.push(["get", path]);
        return get(path);
      },
      post: async (path) => {
        requests.push(["post", path]);
        return post(path);
      },
    },
    watch: (observe, callback, options) => {
      reset = callback;
      if (options.immediate) callback();
    },
    onBeforeUnmount: (callback) => {
      unmount = callback;
    },
    setTimeout: (callback) => {
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout: (id) => {
      timers.delete(id);
    },
  });
  vm.runInContext(
    `${script}\nglobalThis.binding = { state, error, busy, authorizationUrl, connect };`,
    context,
  );
  await settle();
  return {
    ...context.binding,
    props,
    requests,
    timers,
    reset: async () => {
      reset();
      await settle();
    },
    unmount,
    async poll() {
      assert.equal(timers.size, 1);
      const [id, callback] = timers.entries().next().value;
      timers.delete(id);
      callback();
      await settle();
    },
  };
}

test("first connection automatically shows both QR stages, then removes the QR after authorization", async () => {
  const states = [
    { status: "unauthorized", app_ready: false, authorization: null },
    qr("employee"),
    { status: "authorized", app_ready: true, authorization: null },
  ];
  const app = await session({
    get: () => response(states.shift()),
    post: () => response(qr("application")),
  });
  assert.equal(
    app.authorizationUrl.value,
    "https://accounts.feishu.cn/application",
  );
  assert.deepEqual(
    app.requests.map(([method]) => method),
    ["get", "post"],
  );
  assert.equal(
    app.requests[1][1],
    "haulbot_feishu_employee/my%20employee/authorize",
  );
  await app.poll();
  assert.equal(
    app.authorizationUrl.value,
    "https://accounts.feishu.cn/employee",
  );
  await app.poll();
  assert.equal(app.authorizationUrl.value, "");
  assert.equal(app.timers.size, 0);
  assert.equal(app.requests.filter(([method]) => method === "post").length, 1);
});

test("reopening active authorization restores its QR without starting another flow", async () => {
  const app = await session({ get: () => response(qr("application")) });
  assert.equal(
    app.authorizationUrl.value,
    "https://accounts.feishu.cn/application",
  );
  assert.equal(app.requests.length, 1);
  assert.equal(app.timers.size, 1);
});

test("an initialized app never starts employee authorization until the user requests it", async () => {
  const app = await session({
    get: () =>
      response({
        status: "unauthorized",
        app_ready: true,
        authorization: null,
      }),
    post: () => response(qr("employee")),
  });
  assert.equal(app.requests.length, 1);
  assert.equal(app.timers.size, 0);
  await app.connect(true);
  assert.equal(
    app.authorizationUrl.value,
    "https://accounts.feishu.cn/employee",
  );
});

test("expired QR stops polling and requires an explicit retry", async () => {
  let reads = 0;
  const app = await session({
    get: () =>
      response(
        ++reads === 1
          ? qr("application")
          : {
              status: "unauthorized",
              app_ready: false,
              authorization: null,
              last_error: "QR expired",
            },
      ),
    post: () => response(qr("application")),
  });
  await app.poll();
  assert.equal(app.authorizationUrl.value, "");
  assert.equal(app.timers.size, 0);
  assert.equal(app.requests.length, 2);
  await app.reset();
  assert.equal(app.requests.length, 3);
  assert.equal(app.timers.size, 0);
  await app.connect(true);
  assert.equal(
    app.authorizationUrl.value,
    "https://accounts.feishu.cn/application",
  );
});

test("failed polling hides the stale QR and does not silently retry registration", async () => {
  let reads = 0;
  const app = await session({
    get: () => {
      if (++reads === 1) return response(qr("application"));
      throw new Error("Network unavailable");
    },
  });
  await app.poll();
  assert.equal(app.error.value, "Network unavailable");
  assert.equal(app.authorizationUrl.value, "");
  assert.equal(app.timers.size, 0);
  assert.equal(app.requests.length, 2);
});

test("switching bots discards old replies and a disabled bot makes no requests", async () => {
  let finish;
  const app = await session({
    get: () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  });
  assert.equal(app.busy.value, true);
  app.props.botId = "other";
  app.props.disabled = true;
  await app.reset();
  finish(response(qr("application")));
  await settle();
  assert.equal(app.requests.length, 1);
  assert.equal(app.authorizationUrl.value, "");
  assert.equal(app.timers.size, 0);
  assert.equal(app.busy.value, false);
});

test("duplicate clicks and unmount cannot create duplicate requests or restart polling", async () => {
  let finish;
  const app = await session({
    get: () => response({ status: "unauthorized", app_ready: true }),
    post: () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  });
  const first = app.connect(true);
  await app.connect(true);
  assert.equal(app.requests.length, 2);
  app.unmount();
  finish(response(qr("employee")));
  await first;
  assert.equal(app.authorizationUrl.value, "");
  assert.equal(app.timers.size, 0);
});

test("creating an employee bot enables onboarding without enabling any chat scope", () => {
  const source = readFileSync(
    new URL("../src/components/platform/AddNewPlatform.vue", import.meta.url),
    "utf8",
  ).match(/<script>([\s\S]*?)<\/script>/)[1];
  const program = ts.createSourceFile(
    "create.js",
    source,
    ts.ScriptTarget.Latest,
    true,
  );
  const exported = program.statements.find((node) =>
    ts.isExportAssignment(node),
  );
  const imports = {};
  for (const node of program.statements.filter(ts.isImportDeclaration)) {
    const clause = node.importClause;
    if (clause?.name) imports[clause.name.text] = {};
    for (const binding of clause?.namedBindings?.elements || [])
      imports[binding.name.text] = {};
  }
  const options = vm.runInNewContext(
    `(${exported.expression.getText(program)})`,
    imports,
  );
  const instance = {
    platformTemplates: {
      feishu_employee: {
        id: "feishu_employee",
        type: "feishu_employee",
        enable: false,
        allow_all_chats: false,
        allowed_chat_ids: [],
      },
    },
    get isFeishuEmployeePlatform() {
      return options.computed.isFeishuEmployeePlatform.call(this);
    },
  };
  options.watch.selectedPlatformType.call(instance, "feishu_employee");
  assert.equal(instance.selectedPlatformConfig.enable, true);
  assert.equal(instance.selectedPlatformConfig.allow_all_chats, false);
  assert.equal(instance.selectedPlatformConfig.allowed_chat_ids.length, 0);
  assert.equal("app_id" in instance.selectedPlatformConfig, false);
  assert.equal("app_secret" in instance.selectedPlatformConfig, false);
  assert.equal(instance.platformTemplates.feishu_employee.enable, false);
});

test("the employee enable switch can disable and re-enable the bot without changing its reply scope", () => {
  const source = readFileSync(
    new URL(
      "../src/components/platform/FeishuEmployeeSettings.vue",
      import.meta.url,
    ),
    "utf8",
  );
  const handler = source.match(
    /<v-switch[\s\S]*?@update:model-value="([^"]+)"/,
  )[1];
  const script = source.match(/<script setup>([\s\S]*?)<\/script>/)[1];
  const program = ts.createSourceFile(
    "settings.js",
    script,
    ts.ScriptTarget.Latest,
    true,
  );
  const body = program.statements
    .filter((node) => !ts.isImportDeclaration(node))
    .map((node) => node.getText(program))
    .join("\n");
  for (const enabled of [true, false]) {
    const original = {
      id: "employee",
      enable: !enabled,
      allow_all_chats: false,
      allowed_chat_ids: ["selected-chat"],
    };
    const events = [];
    const context = vm.createContext({
      defineProps: () => ({ modelValue: original }),
      defineEmits:
        () =>
        (...event) =>
          events.push(event),
      useModuleI18n: () => ({ tm: (key) => key }),
    });
    vm.runInContext(
      `${body}\nglobalThis.toggle = ($event) => ${handler};`,
      context,
    );
    context.toggle(enabled);
    assert.equal(events.length, 1);
    assert.equal(events[0][0], "update:modelValue");
    assert.deepEqual(JSON.parse(JSON.stringify(events[0][1])), {
      ...original,
      enable: enabled,
    });
    assert.equal(original.enable, !enabled);
  }
});
