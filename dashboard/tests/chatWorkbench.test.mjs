import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { compileStyle, parse } from "vue/compiler-sfc";
import { computed, createSSRApp, reactive, ref, watch, nextTick, effectScope } from "vue";
import { renderToString } from "vue/server-renderer";

test("expanded tab headers cover background text using the active theme without changing hit geometry", () => {
  const { descriptor } = parse(readFileSync(
    new URL("../src/components/chat/ChatWorkbench.vue", import.meta.url), "utf8",
  ));
  const css = compileStyle({ source: descriptor.styles[0].content, id: "workbench-material", scoped: true });
  assert.deepEqual(css.errors, []);
  const rules = [];
  css.rawResult.root.walkRules(rule => rules.push(rule));
  const material = rules.find(rule => rule.selector ===
    ".chat-workbench.expanded .workbench-header[data-v-workbench-material]");
  assert.ok(material, "only the expanded panel owns the opaque header material");
  assert.deepEqual(material.nodes.filter(node => node.type === "decl").map(node => [node.prop, node.value]),
    [["background", "rgb(var(--v-theme-surface))"]]);
  const header = rules.find(rule => rule.selector === ".workbench-header[data-v-workbench-material]");
  assert.equal(header.nodes.find(node => node.prop === "color").value, "rgb(var(--v-theme-on-surface))");
});

test("floating workbenches clear the shell toolbar while standalone and split layouts retain their bounds", async () => {
  const { descriptor } = parse(readFileSync(
    new URL("../src/components/chat/ChatWorkbench.vue", import.meta.url), "utf8",
  ));
  const opening = descriptor.template.content.match(/<aside\b[\s\S]*?>/)[0];
  for (const headerTarget of [undefined, "#chat-workbench-header"]) {
    for (const open of [false, true]) for (const expanded of [false, true]) {
      const html = await renderToString(createSSRApp({
        template: `${opening}</aside>`,
        setup: () => ({ headerTarget, open, expanded, resizing: false, tm: key => key }),
      }));
      assert.equal(html.includes("chat-workbench--with-header"), Boolean(headerTarget));
      assert.equal(html.includes("display:none"), !open);
    }
  }
  const css = compileStyle({ source: descriptor.styles[0].content, id: "workbench-layout" });
  assert.deepEqual(css.errors, []);
  const rules = [];
  css.rawResult.root.walkRules(rule => rules.push(rule));
  const value = (rule, property) => rule.nodes.find(node => node.prop === property)?.value;
  const belowToolbar = rules.find(rule => rule.selector === ".chat-workbench.chat-workbench--with-header");
  assert.equal(belowToolbar.parent.name, "media");
  assert.equal(belowToolbar.parent.params, "(max-width: 959.98px)");
  assert.equal(value(belowToolbar, "top"), "var(--astrbot-toolbar-height, 42px)");
  assert.equal(value(belowToolbar, "height"), "calc(100dvh - var(--astrbot-toolbar-height, 42px))");
  assert.ok(Number(value(belowToolbar, "z-index")) < 2000,
    "the visible shell controls must open Vuetify menus above the workbench");
  const mobile = rules.find(rule => rule.selector === ".chat-workbench" && rule.parent === belowToolbar.parent);
  assert.equal(value(mobile, "inset"), "0");
  assert.equal(value(mobile, "height"), "100dvh");
  const expanded = rules.find(rule => rule.selector === ".chat-workbench.expanded");
  assert.equal(value(expanded, "inset"), "0");
  const expandedBelowToolbar = rules.find(rule => rule.selector === ".chat-workbench.expanded.chat-workbench--with-header");
  assert.equal(expandedBelowToolbar.parent.type, "root");
  for (const property of ["top", "height", "z-index"]) {
    assert.equal(value(expandedBelowToolbar, property), value(belowToolbar, property));
  }
  assert.ok(rules.indexOf(expandedBelowToolbar) > rules.indexOf(expanded));
  const split = rules.find(rule => rule.selector === ".chat-workbench" && rule.parent.type === "root");
  assert.equal(value(split, "position"), "relative");
  assert.equal(value(split, "height"), "100%");
  assert.ok(rules.indexOf(belowToolbar) > rules.indexOf(expanded));
});

test("workbench cards are visible only while their panel and tab are active", async () => {
  const { descriptor } = parse(readFileSync(
    new URL("../src/components/chat/ChatWorkbench.vue", import.meta.url), "utf8",
  ));
  const card = descriptor.template.content.match(/<PluginViewCard\b[\s\S]*?\/>/)[0]
    .replace(/\s+v-else(?=\s|>)/, "");
  const tabs = [{ part: { id: 1 } }, { part: { id: "second" } }];
  for (const [open, activeId, expected] of [
    [true, "1", [true, false]], [false, "1", [false, false]],
    [true, "second", [false, true]], [false, "second", [false, false]],
    [true, "1", [true, false]],
  ]) {
    const states = [];
    await renderToString(createSSRApp({
      template: `<div v-for="tab in tabs" :key="tab.part.id">${card}</div>`,
      components: { PluginViewCard: {
        props: ["part", "visible", "workbench", "isDark", "actionHandler"],
        setup(props) { states.push(props.visible); return () => null; },
      } },
      setup: () => ({ tabs, open, activeId, isDark: false }),
    }));
    assert.deepEqual(states, expected);
  }
});

function setup(storage = new Map(), username = "alice", api = {}) {
  const scope = effectScope();
  const source = readFileSync(
    new URL("../src/composables/useChatWorkbench.ts", import.meta.url),
    "utf8",
  );
  const ast = ts.createSourceFile(
    "workbench.ts",
    source,
    ts.ScriptTarget.Latest,
    true,
  );
  let host;
  let openBrowser;
  const workbenchBrowserKey = Symbol();
  const context = vm.createContext({
    ...api,
    exports: {},
    computed,
    reactive,
    ref,
    watch,
    workbenchKey: Symbol(),
    workbenchBrowserKey,
    getStoredDashboardUsername: () => username,
    chatPreferences: (update) => {
      const prefs = JSON.parse(
        storage.get(username) || '{"global":{},"sessions":{}}',
      );
      if (update) {
        update(prefs);
        storage.set(username, JSON.stringify(prefs));
      }
      return prefs;
    },
    provide: (key, value) => {
      if (key === workbenchBrowserKey) openBrowser = value;
      else host = value;
    },
  });
  vm.runInContext(
    ts.transpile(
      ast.statements
        .filter((node) => !ts.isImportDeclaration(node))
        .map((node) => node.getText(ast))
        .join("\n"),
      { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    ),
    context,
  );
  const session = ref("one");
  const width = ref(null);
  const workbench = scope.run(() =>
    context.exports.useChatWorkbench(session, width),
  );
  return {
    ...workbench,
    session,
    width,
    host,
    openBrowser,
    storage,
    stop: () => scope.stop(),
  };
}

test("only the open active instance supplies a snapshot for the current conversation", t => {
  const workbench = setup();
  t.after(workbench.stop);
  const page = { plugin_name: "haulbot_workbench", name: "app", title: "untrusted title", instance: "a".repeat(32) };
  workbench.openPage(page);
  const first = workbench.activeContext.value;
  assert.deepEqual({ ...first }, { plugin_name: page.plugin_name, view_name: "app", instance: page.instance });
  const tab = workbench.openPage({ ...page, instance: "b".repeat(32) });
  assert.equal(first.instance, page.instance);
  assert.equal(workbench.activeContext.value.instance, "b".repeat(32));
  workbench.closeTab(tab.part.id);
  assert.equal(workbench.activeContext.value.instance, page.instance);
  workbench.state.value.open = false;
  assert.equal(workbench.activeContext.value, undefined);
  workbench.state.value.open = true;
  workbench.session.value = "two";
  assert.equal(workbench.activeContext.value, undefined);
  workbench.openPage();
  assert.equal(workbench.activeContext.value, undefined);
  workbench.openBrowser();
  assert.equal(workbench.activeContext.value, undefined);
  workbench.openPage({ ...page, instance: "bad/id" });
  assert.equal(workbench.activeContext.value, undefined);
  workbench.openPage({ ...page, plugin_name: "another_plugin", instance: "路径/2026" });
  assert.equal(workbench.activeContext.value, undefined);
});

const browserCard = { type: "view", name: "browser", id: "view-1", target: "chat_workbench_with_launcher" };
function browserSnapshot(fields = {}) {
  return { ok: true, json: async () => ({ data: {
    ...browserCard, context: { pluginName: "haulbot_browser" }, ...fields,
  } }) };
}

test("verified browser results focus the resident page once per live message and reopen on click", async t => {
  const requests = [];
  const app = setup(undefined, undefined, { fetchWithAuth: async url => {
    requests.push(url);
    return browserSnapshot({ id: url.split("/").at(-1) });
  } });
  t.after(app.stop);
  const pageId = "page:haulbot_browser:browser";
  const old = { ...browserCard, id: "history" };
  await app.host.open(old, undefined, "history");
  assert.equal(app.state.value.open, false);
  assert.deepEqual(requests, []);
  await app.host.open(browserCard, undefined, "live");
  assert.deepEqual(requests, ["/api/v1/chat/views/view-1"]);
  const browser = app.state.value.tabs[0];
  assert.equal(browser.page?.plugin_name, "haulbot_browser");
  assert.equal(browser.page.name, "browser");
  assert.equal(app.state.value.activeId, pageId);
  app.openPage({ plugin_name: "orders", name: "another" });
  app.state.value.open = false;
  await app.host.open(browserCard, undefined, "live");
  assert.equal(app.state.value.open, false);
  await app.host.open({ ...browserCard, id: "view-2" }, undefined, "live");
  assert.equal(app.state.value.activeId, pageId);
  assert.equal(app.state.value.open, true);
  assert.equal(app.state.value.tabs.length, 2);
  assert.equal(app.state.value.tabs[0], browser);
  app.closeTab(pageId);
  await app.host.open(browserCard, undefined, "history");
  assert.equal(app.state.value.tabs.length, 1);
  await app.host.open(old);
  assert.equal(app.state.value.activeId, pageId);
  assert.equal(app.state.value.tabs[1].browserNavigation, undefined);
});

test("a browser title or an unrelated snapshot cannot promote another plugin to the browser", async t => {
  for (const snapshot of [browserSnapshot({ context: { pluginName: "other" } }),
    browserSnapshot({ name: "other" }), browserSnapshot({ target: "chat_message" }),
    browserSnapshot({ id: "other" }), { ok: false }]) {
    const app = setup(undefined, undefined, { fetchWithAuth: async () => snapshot });
    t.after(app.stop);
    const action = () => {};
    await app.host.open(browserCard, action, "live");
    assert.equal(app.state.value.tabs[0].page, undefined);
    assert.equal(app.state.value.tabs[0].action, action);
  }
});

test("a browser result arriving after a session switch cannot open either session", async t => {
  let done;
  const app = setup(undefined, undefined, { fetchWithAuth: () => new Promise(resolve => { done = resolve; }) });
  t.after(app.stop);
  const opening = app.host.open(browserCard, undefined, "live");
  app.session.value = "two";
  done(browserSnapshot());
  await opening;
  assert.equal(app.state.value, undefined);
  app.session.value = "one";
  assert.equal(app.state.value.tabs.length, 0);
});

test("workbench links share one resident browser per conversation, including new chat, without persisting URLs", async t => {
  const app = setup(undefined, undefined, { fetchWithAuth: async () => browserSnapshot() });
  t.after(app.stop);
  await app.host.open(browserCard, undefined, "live");
  for (const session of ["one", ""]) {
    app.session.value = session;
    const first = { id: "link-1", url: "https://workbench.example/order?id=1" };
    const second = { id: "link-2", url: "https://workbench.example/order?id=2" };
    app.openBrowser(first);
    const tab = app.state.value.tabs[0];
    assert.equal(tab.page?.plugin_name, "haulbot_browser");
    assert.equal(tab.browserNavigation.url, first.url);
    app.state.value.open = false;
    app.openBrowser(second);
    assert.equal(app.state.value.open, true);
    assert.equal(app.state.value.tabs.length, 1);
    assert.equal(app.state.value.tabs[0], tab);
    assert.deepEqual(tab.browserNavigation, second);
  }
  await nextTick();
  assert.ok(!app.storage.get("alice").includes("workbench.example"));
  const restored = setup(app.storage);
  t.after(restored.stop);
  for (const session of ["one", ""]) {
    restored.session.value = session;
    assert.equal(restored.state.value.tabs[0].browserNavigation, undefined);
  }
});

const appPage = { plugin_name: "haulbot_workbench", name: "app", title: "Orders", instance: "orders" };
const appCard = { type: "view", name: "app", id: "card-one", title: "Orders", target: "chat_workbench_with_launcher" };
function appSnapshot(change, pluginName = appPage.plugin_name, id = appCard.id) {
  return { ok: true, json: async () => ({ data: {
    ...appCard, id, context: { pluginName }, data: { app_id: appPage.instance, ...change },
  } }) };
}

test("launcher and verified live cards share a tab without stealing focus or replaying edits on reopen", async t => {
  let saves = 0;
  let change = { change_id: "edit", current: true };
  const app = setup(undefined, undefined, {
    fetchWithAuth: async url => {
      assert.equal(url, "/api/v1/chat/views/card-one");
      return appSnapshot(change);
    },
    notifyWorkbenchSaved: () => saves++,
  });
  t.after(app.stop);
  app.openPage({ ...appPage });
  const tab = app.state.value.tabs[0];
  app.openPage({ plugin_name: "demo", name: "app", instance: "orders" });
  app.state.value.open = false;
  await app.host.open(appCard, undefined, "live");
  assert.equal(app.state.value.activeId, "page:demo:app:orders");
  assert.equal(app.state.value.open, false);
  assert.equal(tab.workbenchChange.current, true);
  const first = tab.workbenchChange;
  await app.host.open(appCard, undefined, "live");
  assert.equal(tab.workbenchChange, first);
  change = { change_id: "saved-edit", saved: true };
  const update = { ...appCard, workbenchLive: true, title: "New orders" };
  await app.host.open(update, undefined, "history");
  await app.host.open(update, undefined, "history");
  assert.equal(saves, 1);
  assert.equal(tab.workbenchChange.change_id, "saved-edit");
  assert.equal(tab.page.title, "New orders");
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs.length, 2);
  assert.equal(app.state.value.activeId, tab.part.id);
  assert.equal(app.state.value.open, true);
  await nextTick();
  assert.ok(!app.storage.get("alice").includes("saved-edit"));
  app.closeTab(tab.part.id);
  await app.host.open(update, undefined, "live");
  assert.equal(app.state.value.tabs.length, 1);
  await app.host.open(update);
  app.openPage(appPage);
  assert.equal(app.state.value.tabs.length, 2);
  assert.equal(app.state.value.tabs[1].workbenchChange, undefined);
});

test("an edit received after close is delivered once on the original card, without auto-opening", async t => {
  let change = { change_id: "saved", current: false };
  const app = setup(undefined, undefined, { fetchWithAuth: async () => appSnapshot(change) });
  t.after(app.stop);
  await app.host.open(appCard);
  app.closeTab(app.state.value.activeId);
  const revised = { ...appCard, workbenchLive: true };
  change = { change_id: "new-draft", current: true };
  await app.host.open(revised, undefined, "history");
  await app.host.open(revised, undefined, "live");
  assert.equal(app.state.value.open, false);
  assert.equal(app.state.value.tabs.length, 0);
  await nextTick();
  assert.ok(!app.storage.get("alice").includes("new-draft"));
  await app.host.open(revised);
  const tab = app.state.value.tabs[0];
  assert.equal(tab.page.instance, appPage.instance);
  assert.equal(tab.workbenchChange.change_id, "new-draft");
  assert.equal(tab.workbenchChange.current, true);
  app.closeTab(app.state.value.activeId);
  await app.host.open(revised, undefined, "history");
  await app.host.open(revised);
  assert.equal(app.state.value.tabs[0].workbenchChange, undefined);
});

test("a historical card delivers a snapshot-only draft once and ordinary reopens use the saved app", async t => {
  let change = { change_id: "A", current: false };
  const app = setup(undefined, undefined, { fetchWithAuth: async () => appSnapshot(change) });
  t.after(app.stop);
  await app.host.open(appCard);
  change = { change_id: "B", current: true, draft_id: "draft-B" };
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs.length, 1);
  assert.equal(app.state.value.tabs[0].workbenchChange.draft_id, "draft-B");
  app.closeTab(app.state.value.activeId);
  change = { change_id: "C", current: true, draft_id: "draft-C" };
  app.session.value = "two";
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs[0].workbenchChange, undefined);
  app.session.value = "one";
  await app.host.open(appCard);
  const tab = app.state.value.tabs[0];
  assert.equal(tab.workbenchChange.current, true);
  assert.equal(tab.workbenchChange.draft_id, "draft-C");
  app.closeTab(app.state.value.activeId);
  await app.host.open(appCard, undefined, "live");
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs[0].workbenchChange, undefined);
});

test("a newer authenticated snapshot supersedes a live draft while the tab is closed", async t => {
  let change = { change_id: "A", current: false };
  const app = setup(undefined, undefined, { fetchWithAuth: async () => appSnapshot(change) });
  t.after(app.stop);
  await app.host.open(appCard);
  app.closeTab(app.state.value.activeId);
  change = { change_id: "B", current: true };
  await app.host.open(appCard, undefined, "live");
  assert.equal(app.state.value.tabs.length, 0);
  change = { change_id: "C", current: true };
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs[0].workbenchChange.change_id, "C");
  app.closeTab(app.state.value.activeId);
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs[0].workbenchChange, undefined);
});

test("a pending edit stays with its session and reuses a launcher tab only after a verified click", async t => {
  let change = { change_id: "edit", current: true };
  const app = setup(undefined, undefined, { fetchWithAuth: async () => appSnapshot(change) });
  t.after(app.stop);
  app.openPage({ ...appPage });
  app.closeTab(app.state.value.activeId);
  await app.host.open(appCard, undefined, "live");
  assert.equal(app.state.value.tabs.length, 0);
  app.session.value = "two";
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs[0].workbenchChange, undefined);
  app.session.value = "one";
  app.openPage({ ...appPage });
  const tab = app.state.value.tabs[0];
  assert.equal(tab.workbenchChange, undefined);
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs.length, 1);
  assert.equal(tab.workbenchChange.current, true);
  app.closeTab(app.state.value.activeId);
  change = { change_id: "another-edit", current: true };
  await app.host.open(appCard, undefined, "live");
  change = { change_id: "later-save", current: false };
  await app.host.open(appCard);
  assert.equal(app.state.value.tabs[0].workbenchChange, undefined);
});

test("a new live app opens once and restores as a saved page without its change", async t => {
  const app = setup(undefined, undefined, {
    fetchWithAuth: async () => appSnapshot({ change_id: "draft", current: true }),
  });
  t.after(app.stop);
  await app.host.open(appCard, undefined, "live");
  assert.equal(app.state.value.tabs[0].workbenchChange.current, true);
  app.openPage(appPage);
  assert.equal(app.state.value.tabs.length, 1);
  await nextTick();
  const restored = setup(app.storage);
  t.after(restored.stop);
  await restored.host.open(appCard, undefined, "history");
  assert.equal(restored.state.value.tabs[0].page.instance, appPage.instance);
  assert.equal(restored.state.value.tabs[0].workbenchChange, undefined);
});

test("session-specific card ids resolve to the same launcher app without sharing changes", async t => {
  const requests = [];
  const app = setup(undefined, undefined, {
    fetchWithAuth: async url => {
      requests.push(url);
      const id = url.split("/").at(-1);
      return appSnapshot({ change_id: "change-" + id }, appPage.plugin_name, id);
    },
  });
  t.after(app.stop);
  for (const session of ["one", "two"]) {
    app.session.value = session;
    const id = "card-" + session;
    app.openPage({ ...appPage });
    await app.host.open({ ...appCard, id }, undefined, "live");
    await app.host.open({ ...appCard, id });
    assert.equal(app.state.value.tabs.length, 1);
    assert.equal(app.state.value.activeId, "page:haulbot_workbench:app:orders");
    assert.equal(app.state.value.tabs[0].page.instance, "orders");
    assert.equal(app.state.value.tabs[0].workbenchChange.change_id, "change-" + id);
  }
  assert.deepEqual([...new Set(requests)], ["/api/v1/chat/views/card-one", "/api/v1/chat/views/card-two"]);
  app.session.value = "one";
  assert.equal(app.state.value.tabs[0].workbenchChange.change_id, "change-card-one");
});

test("a delayed card snapshot cannot open a tab in a different session", async t => {
  let resolve;
  const app = setup(undefined, undefined, {
    fetchWithAuth: () => new Promise(done => { resolve = done; }),
  });
  t.after(app.stop);
  const opening = app.host.open(appCard);
  app.session.value = "two";
  resolve(appSnapshot({ change_id: "stale" }));
  await opening;
  assert.equal(app.state.value, undefined);
  app.session.value = "one";
  assert.equal(app.state.value.tabs.length, 0);
});

test("unrelated or mismatched snapshots keep the ordinary card and action handler", async t => {
  for (const snapshot of [appSnapshot({ change_id: "a" }, "other"),
    appSnapshot({ change_id: "b" }, appPage.plugin_name, "different-card"),
    appSnapshot({ app_id: undefined, html: "old preview" }),
    appSnapshot({ app_id: "", change_id: "c" }), { ok: false }]) {
    const app = setup(undefined, undefined, { fetchWithAuth: async () => snapshot });
    t.after(app.stop);
    const action = () => {};
    await app.host.open(appCard, action);
    assert.equal(app.state.value.tabs[0].action, action);
    assert.equal(app.state.value.tabs[0].page, undefined);
  }
});

test("workbench tabs stay in their session and closed tabs do not reopen on message remount", () => {
  const { state, closeTab, openPage, session, host, stop } = setup();
  const first = {
    id: "pdf",
    title: "Plan.pdf",
    type: "view",
    target: "chat_workbench",
  };
  const second = { ...first, id: "markdown", title: "Notes.md" };
  const action = () => {};
  host.open(first, action, "live");
  host.open(second, action, "live");
  assert.equal(state.value.tabs.length, 2);
  assert.equal(state.value.activeId, "markdown");
  assert.equal(state.value.tabs[0].action, action);
  host.open(first, action, "live");
  assert.equal(state.value.activeId, "markdown");
  closeTab("markdown");
  assert.equal(state.value.activeId, "pdf");
  host.open(second, action, "live");
  assert.equal(state.value.tabs.length, 1);
  host.open(second, action);
  assert.equal(state.value.tabs.length, 2);
  state.value.open = false;
  session.value = "two";
  assert.equal(state.value, undefined);
  host.open({ ...first, id: "other" }, action, "live");
  assert.equal(state.value.tabs.length, 1);
  session.value = "one";
  assert.equal(state.value.tabs.length, 2);
  assert.equal(state.value.open, false);
  closeTab("pdf");
  closeTab("markdown");
  assert.equal(state.value.activeId, "");
  assert.equal(state.value.open, false);
  openPage();
  assert.equal(state.value.tabs[0].launcher, true);
  openPage({ plugin_name: "demo", name: "context", title: "Context" });
  assert.equal(state.value.tabs.length, 1);
  assert.equal(state.value.tabs[0].page.name, "context");
  session.value = "new-session";
  assert.equal(state.value, undefined);
  openPage({ plugin_name: "demo", name: "context", title: "Context" });
  assert.equal(state.value.tabs.length, 1);
  closeTab(state.value.activeId);
  assert.equal(state.value.tabs.length, 0);
  assert.equal(state.value.open, false);
  stop();
});

test("revised message copies refresh an existing workbench tab without reopening dismissed views", async () => {
  const app = setup();
  const scope = effectScope();
  const props = reactive({ part: { type: "view", id: "draft", title: "Old", revision: 1, target: "chat_workbench", workbenchLive: true } });
  const { descriptor } = parse(readFileSync(new URL("../src/components/chat/message_list_comps/PluginViewMessage.vue", import.meta.url), "utf8"));
  const ast = ts.createSourceFile("message.ts", descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  let mount;
  const workbenchKey = Symbol();
  const context = vm.createContext({
    computed, watch, defineProps: () => props,
    workbenchKey, viewActionKey: Symbol(),
    inject: key => key === workbenchKey ? app.host : undefined,
    onMounted: callback => { mount = callback; },
    useI18n: () => ({ locale: ref("en-US") }),
    useModuleI18n: () => ({ tm: key => key }),
  });
  scope.run(() => vm.runInContext(ts.transpile(ast.statements
    .filter(node => !ts.isImportDeclaration(node)).map(node => node.getText(ast)).join("\n")), context));
  mount();
  app.state.value.open = false;
  props.part = { ...props.part, title: "Updated", revision: 2 };
  await nextTick();
  assert.equal(app.state.value.tabs.length, 1);
  assert.equal(app.state.value.tabs[0].part.title, "Updated");
  assert.equal(app.state.value.open, false);
  app.closeTab("draft");
  props.part = { ...props.part, title: "Later", revision: 3 };
  await nextTick();
  assert.equal(app.state.value.tabs.length, 0);
  scope.stop();
  app.stop();
});

test("reload restores open tabs, order, active selection, hidden state, and width without reviving closed tabs", async () => {
  let app = setup();
  for (const id of ["first", "second", "closed"])
    app.host.open(
      {
        type: "view",
        id,
        name: "preview",
        title: id,
        data: { secret: "never persist" },
        html: "never persist",
        base_url: "token",
      },
      () => {},
      "live",
    );
  app.closeTab("closed");
  app.state.value.activeId = "first";
  app.state.value.open = false;
  app.width.value = 650;
  await nextTick();
  const { storage } = app;
  assert.ok(!storage.get("alice").includes("never persist"));
  assert.ok(!storage.get("alice").includes("token"));
  app.stop();
  app = setup(storage);
  assert.deepEqual(
    Array.from(app.state.value.tabs, (tab) => tab.part.id),
    ["first", "second"],
  );
  assert.equal(app.state.value.activeId, "first");
  assert.equal(app.state.value.open, false);
  assert.equal(app.width.value, 650);
  const action = () => {};
  for (const id of ["closed", "second", "first", "older-history"])
    app.host.open({ type: "view", id, title: id }, action, "history");
  assert.equal(app.state.value.tabs.length, 2);
  assert.equal(app.state.value.activeId, "first");
  assert.equal(app.state.value.open, false);
  assert.equal(app.state.value.tabs[0].action, action);
  app.host.open({ type: "view", id: "closed" }, action, "live");
  assert.equal(app.state.value.tabs.length, 2);
  app.host.open({ type: "view", id: "closed" }, action);
  assert.equal(app.state.value.activeId, "closed");
  assert.equal(app.state.value.open, true);
  app.host.open({ type: "view", id: "new-result" }, action, "live");
  assert.equal(app.state.value.activeId, "new-result");
  await nextTick();
  app.stop();
});

test("resident pages and launcher tabs restore independently for each session", async () => {
  let app = setup();
  const context = { plugin_name: "demo", name: "context", title: "Context" };
  app.host.open(
    { type: "view", id: "file", title: "Plan.pdf" },
    () => {},
    "live",
  );
  app.openPage(context);
  app.openPage({ plugin_name: "demo", name: "notes", title: "Notes" });
  app.closeTab("page:demo:notes");
  app.state.value.open = false;
  app.session.value = "two";
  assert.equal(app.state.value, undefined);
  app.openPage(context);
  app.openPage();
  assert.equal(app.state.value.activeId, "workbench:new");
  assert.equal(app.state.value.open, true);
  app.session.value = "one";
  assert.equal(app.state.value.activeId, "page:demo:context");
  assert.equal(app.state.value.open, false);
  await nextTick();
  const { storage } = app;
  app.stop();
  app = setup(storage);
  assert.deepEqual(
    Array.from(app.state.value.tabs, (tab) => tab.part.id),
    ["file", "page:demo:context"],
  );
  assert.equal(app.state.value.tabs[1].page.name, "context");
  assert.equal(app.state.value.activeId, "page:demo:context");
  assert.equal(app.state.value.open, false);
  app.closeTab("page:demo:context");
  assert.equal(app.state.value.activeId, "file");
  app.session.value = "two";
  assert.equal(app.state.value.tabs.length, 2);
  assert.equal(app.state.value.tabs[0].page.name, "context");
  assert.equal(app.state.value.tabs[1].launcher, true);
  assert.equal(app.state.value.activeId, "workbench:new");
  assert.equal(app.state.value.open, true);
  await nextTick();
  app.stop();
  app = setup(storage);
  assert.equal(app.state.value.tabs.length, 1);
  assert.equal(app.state.value.activeId, "file");
  app.stop();
  const other = setup(storage, "bob");
  assert.equal(other.state.value, undefined);
  other.stop();
});

test("legacy global pages belong only to the new-chat workspace", async () => {
  const storage = new Map([
    [
      "alice",
      JSON.stringify({
        global: {
          workbench: {
            tabs: [
              {
                id: "page:demo:context",
                plugin_name: "demo",
                name: "context",
                title: "Context",
              },
            ],
            activeId: "page:demo:context",
            open: true,
            width: 600,
          },
        },
        sessions: {},
      }),
    ],
  ]);
  let app = setup(storage);
  assert.equal(app.state.value, undefined);
  app.session.value = "";
  assert.equal(app.state.value.tabs[0].page.name, "context");
  assert.equal(app.state.value.open, true);
  app.closeTab("page:demo:context");
  app.openPage();
  app.session.value = "two";
  assert.equal(app.state.value, undefined);
  await nextTick();
  app.stop();
  app = setup(storage);
  app.session.value = "";
  assert.equal(app.state.value.tabs.length, 1);
  assert.equal(app.state.value.tabs[0].launcher, true);
  assert.equal(app.state.value.activeId, "workbench:new");
  assert.equal(app.width.value, 600);
  app.stop();
});

test("only the latest view list request updates the workbench", async () => {
  const { descriptor } = parse(
    readFileSync(
      new URL("../src/components/chat/ChatWorkbench.vue", import.meta.url),
      "utf8",
    ),
  );
  const block = descriptor.scriptSetup.content.match(
    /const views = ref[\s\S]*?\r?\n}\r?\n/,
  )[0];
  const responses = [];
  const context = vm.createContext({
    ref,
    AbortSignal,
    fetchWithAuth: () => new Promise((resolve) => responses.push(resolve)),
  });
  vm.runInContext(
    ts.transpile(`${block}\nthis.state = { views, viewsLoading, viewsFailed, loadViews };`, {
      target: ts.ScriptTarget.ES2022,
    }),
    context,
  );
  const { views, viewsLoading, loadViews } = context.state;
  const reply = (data) => ({ ok: true, json: async () => ({ data }) });
  // Open, close and reopen the workbench: the first request answers last.
  const first = loadViews();
  const second = loadViews();
  responses[1](reply([{ name: "context" }]));
  await second;
  responses[0](reply([]));
  await first;
  assert.equal(views.value.length, 1, "an older empty list does not hide +");
  assert.equal(viewsLoading.value, false);

  // A request that never answers is cut off, so New workbench can offer Retry.
  context.AbortSignal = { timeout: () => AbortSignal.abort() };
  context.fetchWithAuth = (_url, init) =>
    new Promise((_resolve, reject) => {
      if (init?.signal?.aborted) reject(init.signal.reason);
    });
  await Promise.race([loadViews(), new Promise((r) => setTimeout(r, 50))]);
  assert.equal(context.state.viewsFailed.value, true);
  assert.equal(viewsLoading.value, false);
});
