import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import { setImmediate as flush } from "node:timers/promises";
import vm from "node:vm";
import * as icons from "@lucide/vue";
import ts from "typescript";
import * as vue from "vue";
import { focusChild } from "vuetify/lib/util/helpers.mjs";
import { parse } from "vue/compiler-sfc";

const read = (path) => fs.readFileSync(new URL(path, import.meta.url), "utf8");
const storage = new Map([["token", "session-a"]]);
const events = new EventTarget();
globalThis.localStorage = {
  getItem: (key) => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, value),
  removeItem: (key) => storage.delete(key),
};
globalThis.window = {
  location: new URL("http://localhost:3000/#/memory"),
  fetch: async () => Response.json({}),
  addEventListener: events.addEventListener.bind(events),
  removeEventListener: events.removeEventListener.bind(events),
  dispatchEvent: events.dispatchEvent.bind(events),
};
globalThis.document = { body: {}, documentElement: {}, activeElement: null };
document.activeElement = document.body;
const auth = await import("../src/api/http.ts");
auth.setupHttpClient();

function execute(source, modules, bindings = {}) {
  const exports = {};
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
      },
    }).outputText,
    {
      exports,
      document,
      AbortController,
      console,
      ...bindings,
      require: (name) => {
        assert.ok(name in modules, `unexpected import ${name}`);
        return modules[name];
      },
    },
  );
  return exports;
}
const state = execute(read("../src/views/memory/memoryState.ts"), {
  axios: await import("axios"),
  "@/api/http": auth,
});
const deferred = () => {
  let resolve;
  const promise = new Promise((done) => {
    resolve = done;
  });
  return { promise, resolve };
};
function notifyOtherTab(token = "session-b") {
  storage.set("token", token);
  const event = new Event("storage");
  Object.assign(event, { key: "token", storageArea: localStorage });
  window.dispatchEvent(event);
}

function fixture(view = "MemoryFiles", adapter, confirm = async () => true) {
  storage.set("token", "session-a");
  const calls = [];
  const endpoints = {
    getMemoryStatus: ["get", "/status"],
    listMemoryFiles: ["get", "/files"],
    readMemoryFile: ["get", "/file"],
    writeMemoryFile: ["put", "/file"],
    deleteMemoryFile: ["delete", "/file"],
    searchMemory: ["post", "/search"],
  };
  const openApiV1 = Object.fromEntries(
    Object.entries(endpoints).map(([name, [method, path]]) => [
      name,
      (options) =>
        auth.apiV1Client.request({
          ...options,
          method,
          url: `/memory${path}`,
          data: options.body,
          params: options.query,
          adapter: async (config) => {
            calls.push(config);
            const data = adapter
              ? await adapter(config)
              : path === "/files"
              ? { uri: config.params.uri, items: [], has_more: false }
              : {};
            return {
              data: { status: "ok", data },
              status: 200,
              statusText: "OK",
              headers: {},
              config,
            };
          },
        }),
    ]),
  );
  const ast = ts.createSourceFile(
    "v1.ts",
    read("../src/api/v1.ts"),
    ts.ScriptTarget.Latest,
    true,
  );
  const declaration = ast.statements.find(
    (node) =>
      ts.isVariableStatement(node) &&
      node.declarationList.declarations.some(
        (item) => item.name.getText(ast) === "memoryApi",
      ),
  );
  const { memoryApi } = execute(
    declaration.getText(ast),
    {},
    {
      openApiV1,
      typed: (result) => result,
      getAuthSession: auth.getAuthSession,
    },
  );
  const unmount = [];
  const mounted = [];
  let poll;
  const props = vue.reactive({ userRoot: "viking://user/a", tab: "memories" });
  const descriptor = parse(read(`../src/views/memory/${view}.vue`)).descriptor;
  const expose =
    view === "MemoryFiles"
      ? "load, openFile, newFile, save, remove, content, original, fileUri, items, dialog, busy, revision, editable, editorError, notice, uri, path, parent, goToPath, query, search, refresh"
      : "refresh, refreshPage, status, opened, generation, tab, files, retrieval";
  const result = execute(
    `${descriptor.scriptSetup.content}\nexports.fixture = {${expose}};`,
    {
      vue: {
        ...vue,
        onMounted: (callback) => mounted.push(callback),
        onBeforeUnmount: (callback) => unmount.push(callback),
        watch: (...args) => {
          const stop = vue.watch(...args);
          unmount.push(stop);
          return stop;
        },
      },
      "vue-router": { onBeforeRouteLeave: () => {} },
      "@lucide/vue": icons,
      vuetify: { useTheme: () => ({ current: vue.ref({ dark: false }) }) },
      "@/api/http": auth,
      "@/api/v1": { memoryApi },
      "@/i18n/composables": { useModuleI18n: () => ({ tm: (key) => key }) },
      "@/utils/confirmDialog": {
        useConfirmDialog: () => ({}),
        askForConfirmation: confirm,
      },
      "./memoryState": state,
      "./MemoryFiles.vue": {},
      "./MemoryRetrieval.vue": {},
    },
    {
      defineProps: () => props,
      defineEmits: () => (event, tab) => {
        assert.equal(event, "navigate");
        props.tab = tab;
      },
      defineExpose() {},
      setInterval(callback) {
        poll = callback;
        return 1;
      },
      clearInterval() {},
    },
  );
  return {
    ...result.fixture,
    calls,
    props,
    mount: () => Promise.all(mounted.map((hook) => hook())),
    poll: () => poll(),
    dispose: () => unmount.forEach((callback) => callback()),
  };
}
const file = {
  uri: "viking://user/a/memories/example.md",
  name: "example.md",
  is_dir: false,
};
function draft(view) {
  view.newFile();
  view.fileUri.value = file.uri;
  view.content.value = "private draft from A";
}

test("directory tabs start at their roots, support going up and follow a typed path", async (t) => {
  const view = fixture();
  t.after(view.dispose);
  await view.mount();
  const memories = "viking://user/a/memories";
  assert.equal(view.uri.value, memories);
  assert.equal(view.parent.value, undefined);
  await view.openFile({ uri: `${memories}/daily`, is_dir: true });
  assert.equal(view.path.value, "roots.memories/daily");
  assert.equal(view.parent.value, memories);
  await view.load(view.parent.value);
  assert.equal(view.parent.value, undefined);

  view.path.value = "roots.resources/notes";
  await view.goToPath();
  await vue.nextTick();
  assert.equal(view.props.tab, "resources");
  assert.equal(view.parent.value, "viking://user/a/resources");
  view.props.tab = "shared";
  await flush();
  assert.equal(view.path.value, "roots.shared");
  view.props.tab = "resources";
  await flush();
  assert.equal(view.path.value, "roots.resources");
  assert.deepEqual(view.calls.map((call) => call.params.uri), [
    memories,
    `${memories}/daily`,
    memories,
    "viking://user/a/resources/notes",
    "viking://resources",
    "viking://user/a/resources",
  ]);
});

test("team files and search results never prompt for or send a delete", async (t) => {
  const view = fixture("MemoryFiles", undefined, () =>
    assert.fail("unexpected delete prompt"),
  );
  t.after(view.dispose);
  view.props.tab = "shared";
  await flush();
  await view.remove({ ...file, uri: "viking://resources/example.md" });
  view.props.tab = "search";
  await vue.nextTick();
  await view.remove(file);
  assert.deepEqual(view.calls.map((call) => call.url), ["/memory/files"]);
});

test("saving a search result refreshes the submitted query and keeps the draft query", async (t) => {
  const queries = [];
  const view = fixture("MemoryFiles", async (config) => {
    if (config.url === "/memory/search") {
      queries.push(JSON.parse(config.data).query);
      return { items: queries.length === 1 ? [file] : [] };
    }
    return { content: "invoice", editable: true, revision: "v1" };
  });
  t.after(view.dispose);
  view.props.tab = "search";
  await vue.nextTick();
  await view.refresh();
  assert.equal(view.calls.length, 0);
  view.query.value = " invoice ";
  await view.search();
  assert.equal(view.items.value[0].uri, file.uri);
  view.query.value = "draft";
  await view.openFile(view.items.value[0]);
  view.content.value = "receipt";
  await view.save();
  assert.deepEqual(
    view.calls.map((call) => call.method),
    ["post", "get", "put", "post"],
  );
  assert.equal(JSON.parse(view.calls[2].data).uri, file.uri);
  assert.deepEqual(queries, ["invoice", "invoice"]);
  assert.equal(view.items.value.length, 0);
  assert.equal(view.query.value, "draft");
});

test("an old draft cannot save with B before the storage event arrives", async (t) => {
  const view = fixture();
  t.after(view.dispose);
  draft(view);
  storage.set("token", "session-b");
  await view.save();
  assert.equal(view.calls.length, 0);
  assert.equal(view.content.value, "");
  assert.equal(view.original.value, "");
  assert.equal(view.fileUri.value, "");
  assert.equal(view.dialog.value, false);
});

test("storage and same-tab login notifications clear content and cancel a delayed read", async (t) => {
  for (const notify of [
    () => notifyOtherTab(),
    () => auth.setAuthToken("session-b"),
  ]) {
    const pending = deferred();
    const started = deferred();
    const view = fixture("MemoryFiles", async () => {
      started.resolve();
      return pending.promise;
    });
    t.after(view.dispose);
    const read = view.openFile(file);
    await started.promise;
    const signal = view.calls[0].signal;
    notify();
    assert.equal(signal.aborted, true);
    assert.equal(view.dialog.value, false);
    pending.resolve({
      content: "old private body",
      editable: true,
      revision: "old",
    });
    await read;
    assert.equal(view.content.value, "");
    assert.equal(view.revision.value, undefined);
    view.dispose();
  }
});

test("a delayed read is discarded even before the storage event arrives", async (t) => {
  const pending = deferred();
  const started = deferred();
  const view = fixture("MemoryFiles", async () => {
    started.resolve();
    return pending.promise;
  });
  t.after(view.dispose);
  const read = view.openFile(file);
  await started.promise;
  storage.set("token", "session-b");
  pending.resolve({
    content: "old private body",
    editable: true,
    revision: "old",
  });
  await read;
  assert.equal(view.content.value, "");
  assert.equal(view.revision.value, undefined);
});

test("a pending delete confirmation cannot delete after a session switch", async (t) => {
  for (const notify of [
    () => storage.set("token", "session-b"),
    () => notifyOtherTab(),
  ]) {
    const confirmation = deferred();
    const view = fixture("MemoryFiles", undefined, () => confirmation.promise);
    t.after(view.dispose);
    const deleting = view.remove(file);
    notify();
    confirmation.resolve(true);
    await deleting;
    assert.equal(view.calls.length, 0);
    assert.equal(view.busy.value, false);
    view.dispose();
  }
});

test("the real global confirmation closes and clears when memory resets or unmounts", async (t) => {
  for (const invalidate of [
    (view) => {
      view.props.userRoot = "viking://user/b";
    },
    (view) => view.dispose(),
    () => auth.setAuthToken("session-b"),
    () => auth.setAuthToken(null),
    () => notifyOtherTab(),
  ]) {
    storage.set("token", "session-a");
    const cleanup = [];
    const descriptor = parse(
      read("../src/components/ConfirmDialog.vue"),
    ).descriptor;
    const { dialog: confirmation } = execute(
      `${descriptor.scriptSetup.content}\nexports.dialog = { open, request };`,
      {
        vue: { ...vue, onBeforeUnmount: (callback) => cleanup.push(callback) },
        "@/api/http": auth,
        "vuetify/lib/util/helpers.mjs": { focusChild },
        "@/i18n/composables": { useI18n: () => ({ t: (key) => key }) },
      },
      { defineExpose() {} },
    );
    const { askForConfirmation } = execute(
      read("../src/utils/confirmDialog.ts"),
      {
        vue: { inject: () => undefined },
      },
    );
    const view = fixture(
      "MemoryFiles",
      undefined,
      (message, _candidate, options) =>
        askForConfirmation(message, confirmation.open, options),
    );
    const dispose = () => {
      view.dispose();
      cleanup.forEach((callback) => callback());
    };
    t.after(dispose);
    const deleting = view.remove({ ...file, name: "A private filename" });
    const old = confirmation.request.value;
    assert.ok(old, "the real dialog opens");
    assert.ok(
      old.signal,
      "the memory operation supplies its invalidation signal",
    );
    invalidate(view);
    await vue.nextTick();
    assert.equal(confirmation.request.value, null);
    assert.equal(old.message, "");
    await deleting;
    assert.equal(
      view.calls.some((call) => call.method === "delete"),
      false,
    );
    const next = confirmation.open({ message: "B confirmation" });
    const current = confirmation.request.value;
    old.confirm();
    old.cancel();
    old.dismiss(false);
    assert.equal(confirmation.request.value, current);
    assert.equal(current.message, "B confirmation");
    current.cancel();
    assert.equal(await next, false);
    dispose();
  }
});

test("the credential interceptor rejects a switch between save and dispatch", async (t) => {
  const view = fixture();
  t.after(view.dispose);
  draft(view);
  const saving = view.save();
  storage.set("token", "session-b");
  await saving;
  assert.equal(view.calls.length, 0);
  assert.equal(view.content.value, "");
  assert.equal(view.notice.value, "");
});

test("a late mutation response cannot mark an old draft saved or reload for B", async (t) => {
  const pending = deferred();
  const started = deferred();
  const old = fixture("MemoryFiles", async () => {
    started.resolve();
    return pending.promise;
  });
  t.after(old.dispose);
  draft(old);
  const saving = old.save();
  await started.promise;
  notifyOtherTab();
  pending.resolve({});
  await saving;
  assert.equal(old.calls.length, 1);
  assert.equal(old.calls[0].headers.get("Authorization"), "Bearer session-a");
  assert.equal(old.notice.value, "");
  assert.equal(old.content.value, "");
});

test("normal reads, saves and confirmed deletes retain the same session and roots cannot be deleted", async (t) => {
  let confirmations = 0;
  const view = fixture(
    "MemoryFiles",
    async (config) =>
      config.url.endsWith("/files")
        ? { items: [], has_more: false }
        : { content: "body", editable: true, revision: "revision-a" },
    async () => {
      confirmations++;
      return true;
    },
  );
  t.after(view.dispose);
  await view.openFile(file);
  assert.equal(view.content.value, "body");
  view.content.value = "updated";
  await view.save();
  const put = view.calls.find((call) => call.method === "put");
  assert.equal(JSON.parse(put.data).expected_revision, "revision-a");
  assert.equal(view.notice.value, "files.saved");
  await view.remove({ ...file, uri: "viking://user/a/memories" });
  await view.remove({ ...file, uri: "viking://resources" });
  assert.equal(confirmations, 0);
  assert.equal(
    view.calls.some((call) => call.method === "delete"),
    false,
  );
  await view.remove(file);
  assert.equal(confirmations, 1);
  assert.equal(view.calls.filter((call) => call.method === "delete").length, 1);
  assert.ok(
    view.calls.every(
      (call) => call.headers.get("Authorization") === "Bearer session-a",
    ),
  );
});

test("a changed memory root clears a draft and invalidates its pending confirmation", async (t) => {
  const confirmation = deferred();
  const view = fixture("MemoryFiles", undefined, () => confirmation.promise);
  t.after(view.dispose);
  draft(view);
  const deleting = view.remove(file);
  view.props.userRoot = "viking://user/b";
  await vue.nextTick();
  assert.equal(view.content.value, "");
  assert.equal(view.dialog.value, false);
  confirmation.resolve(true);
  await deleting;
  assert.equal(
    view.calls.some((call) => call.method === "delete"),
    false,
  );
});

test("polling checks status while manual refresh reloads only the current panel", async (t) => {
  const view = fixture("LongTermMemory", async () => ({
    state: "ready",
    user_root: "viking://user/a",
  }));
  t.after(view.dispose);
  assert.equal(view.tab.value, "memories");
  const refreshed = [];
  view.files.value = { refresh: () => refreshed.push("files") };
  view.retrieval.value = { refresh: () => refreshed.push("retrieval") };
  await view.mount();
  await flush();
  view.poll();
  await flush();
  assert.deepEqual(refreshed, []);
  view.refreshPage();
  await flush();
  view.tab.value = "retrieval";
  view.refreshPage();
  await flush();
  assert.deepEqual(refreshed, ["files", "retrieval"]);
  assert.equal(
    view.calls.filter((call) => call.url === "/memory/status").length,
    4,
  );
});

test("polling before a notification resets the cached panels and discards old status responses", async (t) => {
  const pending = deferred();
  const started = deferred();
  let count = 0;
  const view = fixture("LongTermMemory", async () => {
    if (++count === 1) return { state: "ready", user_root: "viking://user/a" };
    if (count === 2) {
      started.resolve();
      return pending.promise;
    }
    return { state: "ready", user_root: "viking://user/b" };
  });
  t.after(view.dispose);
  await view.refresh();
  assert.equal(view.opened.value, true);
  const old = view.refresh();
  await started.promise;
  storage.set("token", "session-b");
  const next = view.refresh();
  assert.equal(view.opened.value, false);
  assert.equal(view.status.value, undefined);
  assert.equal(view.generation.value, 1);
  await next;
  pending.resolve({ state: "ready", user_root: "viking://user/a" });
  await old;
  assert.equal(view.status.value.user_root, "viking://user/b");
  assert.equal(
    view.calls.at(-1).headers.get("Authorization"),
    "Bearer session-b",
  );
  notifyOtherTab("session-b");
  assert.equal(view.generation.value, 1);
});
