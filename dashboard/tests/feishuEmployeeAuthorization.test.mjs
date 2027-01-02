import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, createSSRApp, ref, watch } from "vue";
import { renderToString } from "vue/server-renderer";
import { createI18n } from "vue-i18n";
import { safeAuthorizationUrl } from "../src/utils/platformTemplates.mjs";

const componentSource = readFileSync(
  new URL(
    "../src/components/platform/FeishuEmployeeAuthorization.vue",
    import.meta.url,
  ),
  "utf8",
);
const source = componentSource.match(/<script setup>([\s\S]*?)<\/script>/)[1];
const template = componentSource.match(/<template>([\s\S]*)<\/template>/)[1];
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

async function session({
  get,
  post,
  tm = (key) => key,
  statusOnly = false,
  confirmDialog,
} = {}) {
  const requests = [];
  const payloads = [];
  const timers = new Map();
  const events = [];
  const watchers = [];
  let unmount;
  let timerId = 0;
  const context = vm.createContext({
    ref,
    computed,
    safeAuthorizationUrl,
    defineProps: () => ({ statusOnly }),
    defineEmits:
      () =>
      (...event) =>
        events.push(event),
    useModuleI18n: () => ({ tm }),
    useConfirmDialog: () => confirmDialog,
    askForConfirmation: async (message, candidate, options = {}) =>
      candidate ? candidate({ ...options, message }) : true,
    pluginExtensionApi: {
      get: async (path) => {
        requests.push(["get", path]);
        return get(path);
      },
      post: async (path, data) => {
        requests.push(["post", path]);
        payloads.push(data);
        return post(path, data);
      },
    },
    watch: (...args) => {
      const stop = watch(...args);
      watchers.push(stop);
      return stop;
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
    `${script}\nglobalThis.binding = { state, error, busy, reconnectPending, authorization, authorizationError, authorizationUrl, canReconnect, applicationAuthorization, applicationQrUrl, employeeQrUrl, connect, reconnect };`,
    context,
  );
  await settle();
  return {
    ...context.binding,
    statusOnly,
    events,
    requests,
    payloads,
    timers,
    unmount: () => {
      unmount();
      watchers.forEach((stop) => stop());
    },
    async poll() {
      assert.equal(timers.size, 1);
      const [id, callback] = timers.entries().next().value;
      timers.delete(id);
      callback();
      await settle();
    },
  };
}

async function render(app, tm) {
  const view = createSSRApp({
    template,
    setup: () => ({ ...app, tm }),
  });
  view.config.compilerOptions.isCustomElement = (tag) =>
    tag.startsWith("v-") || tag === "QrCodeViewer";
  return renderToString(view);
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
  assert.equal(app.requests[1][1], "haulbot_feishu_employee/authorize");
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
  const pending = await render(app, (key) => key);
  assert.match(pending, /<QrCodeViewer[^>]+\/employee/i);
  assert.doesNotMatch(pending, /employee.stages.application/);
  app.unmount();
});

for (const [locale, permission] of [
  ["zh-CN", "以员工身份发送消息"],
  ["en-US", "Send messages as the employee"],
  ["ja-JP", "従業員としてメッセージを送信"],
  ["ru-RU", "Отправка сообщений от имени сотрудника"],
]) {
  test(`partial authorization explains missing permissions and requires explicit employee reauthorization (${locale})`, async () => {
    const messages = JSON.parse(
      readFileSync(
        new URL(
          `../src/i18n/locales/${locale}/features/platform.json`,
          import.meta.url,
        ),
        "utf8",
      ),
    );
    const tm = createI18n({
      legacy: false,
      locale,
      messages: { [locale]: messages },
    }).global.t;
    const missing = {
      status: "unauthorized",
      app_ready: true,
      missing_scopes: ["im:message.send_as_user", "im:resource"],
      last_error:
        "Required employee permissions have not been granted: im:message.send_as_user",
    };
    const states = [
      missing,
      { status: "authorized", app_ready: true, missing_scopes: [] },
    ];
    const app = await session({
      tm,
      get: () => response(states.shift()),
      post: () => response({ ...missing, ...qr("employee") }),
    });
    const html = await render(app, tm);
    assert.ok(html.includes(permission));
    assert.ok(html.includes("im:message.send_as_user"));
    assert.ok(html.includes("im:resource"));
    const action = html.match(/<v-btn[^>]*>([\s\S]*?)<\/v-btn>/)[1].trim();
    assert.equal(action, tm("employee.authorize"));
    assert.ok(!html.includes("Required employee permissions"));
    assert.equal(app.requests.length, 1);
    assert.equal(app.timers.size, 0);

    await Promise.all([app.connect(true), app.connect(true)]);
    assert.deepEqual(app.requests, [
      ["get", "haulbot_feishu_employee/account"],
      ["post", "haulbot_feishu_employee/authorize"],
    ]);
    assert.equal(
      app.authorizationUrl.value,
      "https://accounts.feishu.cn/employee",
    );
    const pending = await render(app, tm);
    assert.ok(pending.includes("im:message.send_as_user"));
    assert.ok(pending.includes("im:resource"));
    assert.ok(!pending.includes("Required employee permissions"));
    await app.poll();
    assert.equal(app.timers.size, 0);
    assert.equal(app.authorizationUrl.value, "");
    assert.ok(!(await render(app, tm)).includes("im:message.send_as_user"));
  });
}

test("a failed refresh after partial authorization shows the request error and can retry employee authorization", async () => {
  let reads = 0;
  const app = await session({
    get: () => {
      if (++reads === 1)
        return response({
          status: "unauthorized",
          app_ready: true,
          missing_scopes: ["im:message.send_as_user"],
          last_error: "Required employee permissions have not been granted",
        });
      throw new Error("Network unavailable");
    },
    post: () => response(qr("employee")),
  });
  assert.equal(app.authorizationError.value, "employee.missingScopes");
  await app.connect();
  const failed = await render(app, (key) => key);
  assert.ok(failed.includes("Network unavailable"));
  assert.ok(!failed.includes("employee.missingScopes"));
  assert.equal(
    failed.match(/<v-btn[^>]*>([\s\S]*?)<\/v-btn>/)[1].trim(),
    "employee.authorize",
  );
  assert.equal(app.requests.length, 2);
  assert.equal(app.timers.size, 0);

  await app.connect(true);
  assert.equal(
    app.authorizationUrl.value,
    "https://accounts.feishu.cn/employee",
  );
  assert.equal(app.requests.filter(([method]) => method === "post").length, 1);
  assert.equal(app.timers.size, 1);
  const pending = await render(app, (key) => key);
  assert.ok(!pending.includes("Network unavailable"));
  assert.ok(!pending.includes("employee.missingScopes"));
  app.unmount();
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
  await app.connect();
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

test("verified employee names and partial status remain visible without displaying account identifiers", async () => {
  const account = {
    open_id: "ou_verified_employee",
    tenant_key: "test-tenant",
    name: "Ada Employee",
  };
  const state = {
    status: "unauthorized",
    app_ready: true,
    account,
    scope: ["im:chat:read", "contact:user:search"],
    missing_scopes: ["im:message.send_as_user"],
  };
  const app = await session({ get: () => response(state) });
  const html = await render(app, (key) => key);
  assert.ok(html.includes("Ada Employee"));
  assert.ok(html.includes("employee.status.partial"));
  assert.ok(!html.includes(account.open_id));
  assert.ok(!html.includes(account.tenant_key));
  assert.equal(app.events.at(-1)[0], "status");
  assert.deepEqual(JSON.parse(JSON.stringify(app.events.at(-1)[1])), state);
  assert.deepEqual(app.requests, [["get", "haulbot_feishu_employee/account"]]);
  app.unmount();
});

test("reconnect is available for connected and partial accounts only", async () => {
  const account = { open_id: "ou_employee", tenant_key: "tenant", name: "Employee" };
  const connected = await session({
    get: () =>
      response({ status: "authorized", app_ready: true, account, missing_scopes: [] }),
  });
  const connectedHtml = await render(connected, (key) => key);
  assert.ok(connectedHtml.includes("employee.reconnect"));
  assert.ok(!connectedHtml.includes("employee.authorize"));

  const partial = await session({
    get: () =>
      response({
        status: "unauthorized",
        app_ready: true,
        account,
        missing_scopes: ["im:message.send_as_user"],
      }),
  });
  const partialHtml = await render(partial, (key) => key);
  assert.ok(partialHtml.includes("employee.reconnect"));

  const unconnected = await session({
    get: () => response({ status: "unauthorized", app_ready: false }),
  });
  const unconnectedHtml = await render(unconnected, (key) => key);
  assert.ok(!unconnectedHtml.includes("employee.reconnect"));
  assert.ok(unconnectedHtml.includes("employee.connect"));
  connected.unmount();
  partial.unmount();
  unconnected.unmount();
});

test("confirmed reconnect clears both QR codes on the same page after employee authorization", async () => {
  const confirmations = [];
  const connected = {
    status: "authorized",
    app_ready: true,
    account: { open_id: "ou_employee" },
    missing_scopes: [],
    authorization: null,
  };
  const states = [connected, qr("employee"), connected];
  const app = await session({
    get: () => response(states.shift()),
    post: (_path, payload) => {
      assert.deepEqual(JSON.parse(JSON.stringify(payload)), { restart: true });
      return response(qr("application"));
    },
    confirmDialog: async (options) => {
      confirmations.push(options);
      return true;
    },
  });
  await app.reconnect();
  assert.equal(confirmations.length, 1);
  assert.equal(confirmations[0].message, "employee.reconnectConfirm");
  assert.equal(confirmations[0].title, "employee.reconnectTitle");
  assert.equal(confirmations[0].cancelText, "employee.cancel");
  assert.equal(confirmations[0].confirmText, "employee.reconnectAction");
  assert.deepEqual(JSON.parse(JSON.stringify(app.payloads)), [{ restart: true }]);
  assert.equal(app.state.value.status, "authorizing", app.error.value);
  assert.equal(app.authorizationUrl.value, "https://accounts.feishu.cn/application");
  await app.poll();
  const pending = await render(app, (key) => key);
  assert.match(pending, /feishu-employee-qr-complete/);
  assert.match(pending, /<QrCodeViewer[^>]+\/employee/i);
  await app.poll();
  const done = await render(app, (key) => key);
  assert.match(done, /employee.status.authorized/);
  assert.doesNotMatch(done, /QrCodeViewer|test-code/i);
  assert.equal(app.timers.size, 0);
  app.unmount();
});

test("canceling reconnect does not post or change the current connection", async () => {
  const app = await session({
    get: () =>
      response({
        status: "authorized",
        app_ready: true,
        account: { open_id: "ou_employee" },
        missing_scopes: [],
      }),
    post: () => assert.fail("Canceled reconnect must not authorize"),
    confirmDialog: async () => false,
  });
  await app.reconnect();
  assert.deepEqual(app.payloads, []);
  assert.equal(app.authorizationUrl.value, "");
  app.unmount();
});

test("multiple open widgets reuse the active account authorization", async () => {
  const active = qr("employee");
  let registrations = 0;
  const api = {
    get: () => response(active),
    post: () => {
      registrations++;
      return response(active);
    },
  };
  const [first, second] = await Promise.all([session(api), session(api)]);
  assert.equal(first.authorizationUrl.value, second.authorizationUrl.value);
  assert.equal(registrations, 0);
  assert.equal(first.timers.size, 1);
  assert.equal(second.timers.size, 1);
  first.unmount();
  assert.equal(first.timers.size, 0);
  assert.equal(second.timers.size, 1);
  second.unmount();
});

test("status mode only reads the shared account, hides QR actions and still emits identity and permissions", async () => {
  const account = { open_id: "ou_employee", tenant_key: "tenant", name: "Employee" };
  const connected = { status: "authorized", app_ready: true, account,
    scope: ["im:chat:read", "contact:user:search"], missing_scopes: [] };
  const states = [
    { status: "unauthorized", app_ready: false },
    { ...qr("employee"), account, scope: connected.scope, missing_scopes: ["im:message.send_as_user"] },
    connected,
  ];
  const app = await session({ statusOnly: true, get: () => response(states.shift()),
    tm: (key, params) => `${key}${params ? JSON.stringify(params) : ""}`,
    post: () => assert.fail("Status mode must never authorize") });
  assert.equal(app.requests.length, 1);
  await app.connect(true);
  assert.equal(app.requests.length, 1);
  await app.connect();
  const html = await render(app, (key) => key);
  assert.ok(html.includes("employee.openConnection"));
  assert.ok(html.includes("im:message.send_as_user"));
  assert.ok(!/QrCodeViewer/i.test(html));
  assert.ok(!html.includes("test-code"));
  assert.ok(!html.includes("href="));
  assert.ok(!html.includes("employee.refresh"));
  assert.equal(app.authorizationUrl.value, "");
  await app.poll();
  assert.deepEqual(JSON.parse(JSON.stringify(app.events.at(-1)[1])), connected);
  assert.ok(app.requests.every(([method]) => method === "get"));
  app.unmount();
});

test("leaving a status widget rejects a late account response without emitting it or polling", async () => {
  let finish;
  const app = await session({ statusOnly: true, get: () => new Promise(resolve => { finish = resolve; }) });
  const count = app.events.length;
  app.unmount();
  finish(response(qr("employee")));
  await settle();
  assert.equal(app.events.length, count);
  assert.equal(app.state.value.status, "unauthorized");
  assert.equal(app.timers.size, 0);
});
