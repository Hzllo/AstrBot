import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { createSSRApp, effectScope, markRaw, nextTick, reactive, ref, watch } from "vue";
import { parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

for (const workbench of [true, false]) {
  test(`card fallback preserves text only outside the workbench: ${workbench}`, async () => {
    const { descriptor } = parse(readFileSync(
      new URL("../src/components/chat/message_list_comps/PluginViewCard.vue", import.meta.url), "utf8",
    ));
    for (const srcdoc of ["", "<p>Interactive preview</p>"]) {
      for (const error of [false, true]) {
        const app = createSSRApp({
          template: descriptor.template.content,
          setup: () => ({
            part: { text: '{"draft_id":"private-diagnostic","trial":{"ok":false}}' },
            workbench, srcdoc, error, height: 240,
            viewTitle: () => "Preview",
            tm: key => key,
          }),
        });
        const html = await renderToString(app);
        assert.equal(html.includes("private-diagnostic"), !workbench && !srcdoc);
        assert.equal(html.includes("<iframe"), Boolean(srcdoc));
        assert.equal(html.includes("pluginView.loading"), !srcdoc && !error);
        assert.equal(html.includes("pluginView.unavailable"), error);
      }
    }
  });
}

for (const authorized of [true, false]) for (const workbench of [true, false]) {
  test(`card loads the shared SDK through host authentication: ${authorized}, workbench: ${workbench}`, async (t) => {
    const scope = effectScope();
    t.after(() => scope.stop());
    let mount;
    let unmount;
    let revision = 1;
    let title = "Initial reading list";
    let previewData;
    let available = authorized;
    const props = reactive({ part: { id: "test-view", name: "reading", revision: 1 }, workbench, visible: true });
    const posted = [];
    const requests = [];
    const elements = [];
    const sdk = readFileSync(
      new URL("../../astrbot/dashboard/plugin_page_bridge.js", import.meta.url),
      "utf8",
    );
    const context = vm.createContext({
      exports: {},
      axios: { create: () => ({}) },
      localStorage: {
        getItem: (key) => (key === "token" ? "test-dashboard-token" : null),
      },
      window: {
        location: new URL("https://dashboard.test/"),
        addEventListener() {},
        removeEventListener() {},
        async fetch(url, init) {
          requests.push({ url, headers: init?.headers });
          if (
            !available ||
            init?.headers?.get("Authorization") !==
              "Bearer test-dashboard-token"
          ) {
            return new Response("Unauthorized", { status: 401 });
          }
          return url.endsWith("bridge-sdk.js")
            ? new Response(sdk)
            : Response.json({
                data: {
                  html: "<html><head></head><body>Reading list</body></html>",
                  base_url: "/scoped-view-assets/",
                  data: previewData || { books: [{ title }] },
                  revision,
                  title,
                },
              });
        },
      },
      DOMParser: class {
        parseFromString() {
          return {
            querySelectorAll: () => [],
            createElement: (tag) => ({ tag }),
            head: { prepend: (...nodes) => elements.push(...nodes) },
            documentElement: {
              get outerHTML() {
                return JSON.stringify(elements);
              },
            },
          };
        }
      },
      URL,
      Request,
      Headers,
      crypto: { randomUUID: () => "test-session" },
      ref,
      defineProps: () => props,
      inject() {},
      watch,
      onMounted: (callback) => (mount = callback),
      onBeforeUnmount: (callback) => (unmount = callback),
      useI18n: () => ({ locale: ref("zh-CN") }),
      useModuleI18n: () => ({ tm: (key) => key }),
      useTheme: () => ({
        global: { current: ref({ dark: false, colors: {} }) },
      }),
      viewActionKey: Symbol(),
      workbenchBrowserKey: Symbol(),
    });
    for (const path of [
      "../src/api/http.ts",
      "../src/utils/pluginI18n.js",
      "../src/utils/customWorkbenchLinks.js",
      "../src/components/chat/message_list_comps/PluginViewCard.vue",
    ]) {
      let source = readFileSync(new URL(path, import.meta.url), "utf8");
      if (path.endsWith(".vue")) {
        source = source.match(
          /<script setup lang="ts">([\s\S]*?)<\/script>/,
        )[1];
      }
      const ast = ts.createSourceFile(
        "source.ts",
        source,
        ts.ScriptTarget.Latest,
        true,
      );
      const code = ast.statements
        .filter((node) => !ts.isImportDeclaration(node))
        .map((node) => node.getText(ast))
        .join("\n");
      scope.run(() => vm.runInContext(
        ts.transpile(code, {
          module: ts.ModuleKind.CommonJS,
          target: ts.ScriptTarget.ES2022,
        }),
        context,
      ));
    }
    await mount();
    assert.deepEqual(
      requests.map(({ url }) => url),
      ["/api/v1/chat/views/test-view", "/api/plugin/page/bridge-sdk.js"],
    );
    for (const request of requests) {
      assert.equal(
        request.headers.get("Authorization"),
        "Bearer test-dashboard-token",
      );
    }
    assert.equal(vm.runInContext("error.value", context), !authorized);
    if (authorized) {
      assert.equal(props.part.title, title);
      assert.equal(
        elements[0].href,
        "https://dashboard.test/scoped-view-assets/",
      );
      assert.equal(elements[1].tag, "script");
      assert.equal(elements[1].textContent, sdk);
      assert.equal(elements[1].src, undefined);
      assert.ok(
        !vm
          .runInContext("srcdoc.value", context)
          .includes("test-dashboard-token"),
      );
      context.testFrame = markRaw({ contentWindow: { postMessage: message => posted.push(message) } });
      vm.runInContext("frame.value = testFrame", context);
      const initialDocument = vm.runInContext("srcdoc.value", context);
      await vm.runInContext(`receive({ source: testFrame.contentWindow, origin: "null", data: {
        channel: "astrbot-plugin-page", kind: "ready"
      } })`, context);
      assert.equal(posted.at(-1).context.visible, workbench ? true : undefined);
      props.visible = false;
      await nextTick();
      assert.equal(posted.at(-1).context.visible, workbench ? false : undefined);
      assert.equal(requests.length, 2, "hiding must not refetch or remount the card");
      revision = 2;
      title = "Updated reading list";
      props.part.revision = revision;
      await nextTick();
      await new Promise(setImmediate);
      assert.equal(vm.runInContext("snapshot.revision", context), 2);
      assert.equal(posted.at(-1).context.view.id, "test-view");
      assert.equal(posted.at(-1).context.pageTitle, "Updated reading list");
      assert.equal(posted.at(-1).context.view.data.books[0].title, "Updated reading list");
      assert.equal(posted.at(-1).context.visible, workbench ? false : undefined);
      assert.equal(props.part.title, title);
      assert.equal(vm.runInContext("srcdoc.value", context), initialDocument);
      assert.equal(requests.filter(({ url }) => url.endsWith("bridge-sdk.js")).length, 1);
      props.visible = true;
      await nextTick();
      assert.equal(posted.at(-1).context.visible, workbench ? true : undefined);
      assert.equal(vm.runInContext("snapshot.revision", context), 2);
      assert.equal(vm.runInContext("srcdoc.value", context), initialDocument);
      assert.equal(requests.length, 3, "reopening must retain the latest snapshot without a new request");
      props.actionHandler = async () => {
        return { snapshot: { revision: 1, data: {} } };
      };
      await vm.runInContext(`receive({ source: testFrame.contentWindow, origin: "null", data: {
        channel: "astrbot-plugin-page", session: "test-session", kind: "request",
        action: "view:action", requestId: "old-receipt", input: {}
      } })`, context);
      assert.equal(vm.runInContext("snapshot.revision", context), 2);
      title = null;
      revision = 3;
      previewData = { title: "Updated reading list", html: "<p>Latest authorised query result</p>" };
      props.part.revision = revision;
      await nextTick();
      await new Promise(setImmediate);
      assert.equal(props.part.title, "Updated reading list");
      assert.equal(posted.at(-1).context.pageTitle, "Updated reading list");
      assert.equal(posted.at(-1).context.view.id, "test-view");
      assert.equal(posted.at(-1).context.view.data.html, previewData.html);
      assert.equal(vm.runInContext("srcdoc.value", context), initialDocument);
      available = false;
      props.part.revision = 4;
      await nextTick();
      await new Promise(setImmediate);
      assert.equal(vm.runInContext("error.value", context), true);
      assert.equal(vm.runInContext("snapshot.revision", context), 3);
      assert.equal(vm.runInContext("srcdoc.value", context), initialDocument);
      let actionCalls = 0;
      props.actionHandler = async () => {
        actionCalls++;
        throw Object.assign(new Error("Lost receipt"), { code: "ACTION_OUTCOME_UNKNOWN" });
      };
      await vm.runInContext(`receive({ source: testFrame.contentWindow, origin: "null", data: {
        channel: "astrbot-plugin-page", session: "test-session", kind: "request", action: "view:action",
        requestId: "unknown", input: { action_id: "other-plugin-action" }
      } })`, context);
      assert.equal(posted.at(-1).error.code, "ACTION_OUTCOME_UNKNOWN");
      unmount();
      await nextTick();
      assert.equal(actionCalls, 1, "unknown actions must not be replayed");
    } else {
      assert.equal(vm.runInContext("srcdoc.value", context), "");
      assert.equal(elements.length, 0);
    }
  });
}
