import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { createSSRApp, h, ref, shallowRef } from "vue";
import { parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const storage = new Map([["token", "session-a"]]);
const events = new EventTarget();
globalThis.localStorage = {
  getItem: (key) => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, value),
  removeItem: (key) => storage.delete(key),
};
globalThis.window = {
  addEventListener: events.addEventListener.bind(events),
  removeEventListener: events.removeEventListener.bind(events),
  dispatchEvent: events.dispatchEvent.bind(events),
};
const auth = await import("../src/api/http.ts");
const descriptor = parse(
  read("../src/components/ConfirmDialog.vue"),
).descriptor;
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
      ...bindings,
      require: (name) => {
        assert.ok(name in modules, `unexpected import ${name}`);
        return modules[name];
      },
    },
  );
  return exports;
}
function fixture(t) {
  auth.setAuthToken("session-a");
  const cleanup = [];
  const { dialog } = execute(
    `${descriptor.scriptSetup.content}\nexports.dialog = { request, cancelButton, open, t };`,
    {
      vue: {
        ref,
        shallowRef,
        onBeforeUnmount: (callback) => cleanup.push(callback),
      },
      "@/api/http": auth,
      "@/i18n/composables": { useI18n: () => ({ t: (key) => key }) },
    },
    { defineExpose() {} },
  );
  dialog.dispose = () => cleanup.forEach((callback) => callback());
  t.after(dialog.dispose);
  return dialog;
}
async function html(dialog) {
  const view = createSSRApp({
    template: descriptor.template.content,
    components: {
      VDialog: {
        props: ["modelValue", "transition"],
        setup:
          (props, { slots }) =>
          () =>
            h(
              "div",
              {
                "data-transition": String(props.transition),
              },
              slots.default?.(),
            ),
      },
    },
    setup: () => dialog,
  });
  view.config.compilerOptions.isCustomElement = (tag) =>
    tag.startsWith("v-") && tag !== "v-dialog";
  return renderToString(view);
}

test("normal confirmations retain labels, neutral color, safe focus and dismissal", async (t) => {
  const dialog = fixture(t);
  const first = dialog.open({
    title: "Leave?",
    message: "Discard unsaved changes?",
    cancelText: "Keep editing",
    confirmText: "Discard and connect",
  });
  const pending = dialog.request.value;
  assert.equal(pending.color, undefined);
  const rendered = await html(dialog);
  assert.ok(rendered.includes("Keep editing"));
  assert.ok(rendered.includes("Discard and connect"));
  let focused = false;
  dialog.cancelButton.value = [
    {
      $el: {
        focus: () => {
          focused = true;
        },
      },
    },
  ];
  pending.focusCancel();
  assert.equal(focused, true);
  pending.cancel();
  assert.equal(await first, false);
  assert.equal(pending.message, "");

  const next = dialog.open({ message: "Another action", color: "error" });
  assert.equal(dialog.request.value.color, "error");
  assert.equal(dialog.request.value.cancelText, "");
  assert.equal(dialog.request.value.confirmText, "");
  auth.setAuthToken("session-a");
  assert.ok(
    dialog.request.value,
    "a same-session notification keeps the dialog",
  );
  dialog.request.value.confirm();
  assert.equal(await next, true);
  const dismissed = dialog.open({ message: "Leave?" });
  assert.equal(dialog.request.value.color, undefined);
  dialog.request.value.dismiss(false);
  assert.equal(await dismissed, false);
});

test("abort clears all old labels and removes the dialog without a leave transition", async (t) => {
  const dialog = fixture(t);
  const controller = new AbortController();
  const promise = dialog.open({
    title: "A title",
    message: "A private file",
    cancelText: "A cancel",
    confirmText: "A confirm",
    signal: controller.signal,
  });
  const old = dialog.request.value;
  assert.ok((await html(dialog)).includes('data-transition="false"'));
  controller.abort();
  assert.equal(dialog.request.value, null);
  for (const field of ["title", "message", "cancelText", "confirmText"])
    assert.equal(old[field], "");
  assert.equal(await promise, false);
  const closed = await html(dialog);
  assert.doesNotMatch(
    closed,
    /A private file|A title|A cancel|A confirm|v-btn/,
  );
});

test("switch, logout and cross-tab invalidation cancel global confirmations from any caller", async (t) => {
  for (const change of [
    () => auth.setAuthToken("session-b"),
    () => auth.setAuthToken(null),
    () => {
      storage.delete("token");
      const event = new Event("storage");
      Object.assign(event, { key: "token", storageArea: localStorage });
      window.dispatchEvent(event);
    },
  ]) {
    const dialog = fixture(t);
    const promise = dialog.open({ message: "A private filename" });
    const old = dialog.request.value;
    change();
    assert.equal(dialog.request.value, null);
    assert.equal(old.message, "");
    assert.equal(await promise, false);
    assert.doesNotMatch(await html(dialog), /A private filename|v-btn/);
    dialog.dispose();
  }
});

test("confirmation checks the session even before its cross-tab notification arrives", async (t) => {
  const dialog = fixture(t);
  const promise = dialog.open({ message: "A private filename" });
  const old = dialog.request.value;
  storage.set("token", "session-b");
  old.confirm();
  assert.equal(await promise, false);
  assert.equal(dialog.request.value, null);
  assert.equal(old.message, "");
});

test("replacement and late callbacks or aborts cannot settle, focus or close a new dialog", async (t) => {
  const dialog = fixture(t);
  const controller = new AbortController();
  const first = dialog.open({ message: "First", signal: controller.signal });
  const old = dialog.request.value;
  const second = dialog.open({ message: "Second" });
  const current = dialog.request.value;
  assert.equal(await first, false);
  let settled = false;
  second.then(() => {
    settled = true;
  });
  let focused = false;
  dialog.cancelButton.value = [
    {
      $el: {
        focus: () => {
          focused = true;
        },
      },
    },
  ];
  controller.abort();
  old.cancel();
  old.confirm();
  old.dismiss(false);
  old.focusCancel();
  assert.equal(focused, false);
  assert.equal(dialog.request.value, current);
  assert.equal(current.message, "Second");
  assert.equal(settled, false);
  assert.equal(
    await dialog.open({
      message: "Already cancelled",
      signal: controller.signal,
    }),
    false,
  );
  assert.equal(dialog.request.value, current);
  current.confirm();
  assert.equal(await second, true);
});

test("disposing a dialog cancels pending confirmation and clears its content", async (t) => {
  const dialog = fixture(t);
  const promise = dialog.open({ message: "Private" });
  const old = dialog.request.value;
  dialog.dispose();
  assert.equal(await promise, false);
  assert.equal(dialog.request.value, null);
  assert.equal(old.message, "");
});

test("the global plugin shares the real dialog cancellation and resolves if no dialog is mounted", async (t) => {
  const dialog = fixture(t);
  const vnode = { component: { exposed: { open: dialog.open } } };
  const { default: plugin } = execute(
    read("../src/plugins/confirmPlugin.ts"),
    {
      vue: { h: () => vnode, render() {} },
      "@/components/ConfirmDialog.vue": { default: {} },
    },
    { document: { createElement: () => ({}), body: { appendChild() {} } } },
  );
  let provided;
  const app = {
    _context: {},
    config: { globalProperties: {} },
    provide: (_key, handler) => {
      provided = handler;
    },
  };
  plugin.install(app);
  assert.equal(app.config.globalProperties.$confirm, provided);
  const pending = provided({ message: "A from direct global caller" });
  auth.setAuthToken("session-b");
  assert.equal(await pending, false);
  vnode.component = undefined;
  assert.equal(await provided({ message: "Unavailable" }), false);
});

test("askForConfirmation forwards options and cancellation without changing other handlers", async () => {
  const { askForConfirmation } = execute(
    read("../src/utils/confirmDialog.ts"),
    {
      vue: { inject: () => undefined },
    },
    { window: { confirm: (message) => message === "Native?" } },
  );
  const calls = [];
  const handler = async (options) => {
    calls.push(options);
    return true;
  };
  const controller = new AbortController();
  const options = {
    title: "Delete file",
    confirmText: "Delete",
    color: "error",
    signal: controller.signal,
  };
  assert.equal(await askForConfirmation("Delete?", handler, options), true);
  assert.deepEqual({ ...calls[0] }, { ...options, message: "Delete?" });
  await askForConfirmation("Plain?", handler);
  assert.deepEqual({ ...calls[1] }, { message: "Plain?" });
  controller.abort();
  assert.equal(await askForConfirmation("Cancelled?", handler, options), false);
  assert.equal(calls.length, 2);
  assert.equal(
    await askForConfirmation("Failure?", async () => {
      throw new Error();
    }),
    false,
  );
  assert.equal(await askForConfirmation("Native?"), true);
});
