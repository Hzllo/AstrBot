import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { parse } from "vue/compiler-sfc";

function source(relative) {
  const { descriptor } = parse(
    fs.readFileSync(new URL(relative, import.meta.url), "utf8"),
  );
  return ts.createSourceFile(
    "component.ts",
    descriptor.scriptSetup?.content || descriptor.script.content,
    ts.ScriptTarget.Latest,
    true,
  );
}
function functions(relative, names, bindings) {
  const ast = source(relative);
  const code = ast.statements
    .filter(
      (statement) =>
        ts.isFunctionDeclaration(statement) &&
        names.includes(statement.name?.text),
    )
    .map((statement) => statement.getText(ast))
    .join("\n");
  bindings.session = "fixture-token";
  vm.createContext(bindings);
  vm.runInContext(
    ts.transpileModule(code, {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText,
    bindings,
  );
  return bindings;
}
const ref = (value) => ({ value });
const request = () => {
  let current;
  return {
    start: () => (current = new AbortController().signal),
    current: (signal) => current === signal,
    cancel: () => {
      current = null;
    },
  };
};

test("managed MCP services cannot be selected, edited, toggled or deleted with ordinary MCP actions", async () => {
  const ast = source("../src/components/extension/McpServersSection.vue");
  const code = ast.statements
    .filter((statement) => !ts.isImportDeclaration(statement))
    .map((statement) => statement.getText(ast))
    .join("\n");
  const context = {
    exports: {},
    McpServerDialog: {},
    OutlinedActionListItem: {},
  };
  vm.runInNewContext(
    ts.transpileModule(code, {
      compilerOptions: {
        target: ts.ScriptTarget.ES2022,
        module: ts.ModuleKind.CommonJS,
      },
    }).outputText,
    context,
  );
  const component = context.exports.default;
  const builtin = { name: "haulbot_memory", builtin: true };
  const external = { name: "external" };
  const instance = {
    filteredMcpServers: [builtin, external],
    selectedMcpServerNames: [],
    batchDeleteTargets: [],
    selectableMcpServers: component.computed.selectableMcpServers.call({
      filteredMcpServers: [builtin, external],
    }),
  };
  assert.equal(instance.selectableMcpServers.length, 1);
  const summary = component.computed.getServerConfigSummary.call({
    memoryText: (key) => key,
  });
  assert.equal(
    summary({ ...builtin, url: "https://memory.example/mcp" }),
    "mcp.builtin",
  );
  assert.equal(summary(builtin), "mcp.builtin");
  const title = component.computed.serverTitle.call({
    memoryText: (key) => key,
  });
  assert.equal(title({ ...builtin, display_name: "Memory Brain" }), "mcp.name");
  assert.equal(title({ ...external, display_name: "Ext" }), "Ext");
  assert.equal(title(external), "external");
  component.methods.toggleSelectAll.call(instance);
  assert.equal(instance.selectedMcpServerNames.join(","), "external");
  for (const action of [
    "openServerDialog",
    "editServer",
    "updateServerStatus",
    "deleteServer",
  ])
    await component.methods[action].call({}, builtin);
});

test("both retrieval modes send the requested scope and limit and open results without writing", async () => {
  const calls = [];
  const scope = functions(
    "../src/views/memory/MemoryRetrieval.vue",
    ["retrieve", "openContent"],
    {
      mode: ref("find"),
      query: ref("  delivery  "),
      uri: ref("viking://resources/"),
      contextType: ref("resource"),
      limit: ref(10),
      items: ref([]),
      total: ref(0),
      searched: ref(false),
      loading: ref(false),
      error: ref(""),
      requests: request(),
      contentRequest: request(),
      contentDialog: ref(false),
      contentUri: ref(""),
      content: ref(""),
      contentError: ref(""),
      contentLoading: ref(false),
      t: (key) => key,
      roots: ref([]),
      show: (uri) => uri,
      memoryPathUri: (path) => path,
      memoryData: (data) => data,
      memoryError: (error) => error.message,
      memoryApi: {
        retrieve: async (body) => {
          calls.push(body);
          return {
            items: [{ uri: "viking://resources/result.md", name: "Result" }],
            total: 1,
          };
        },
        file: async () => ({ content: "Read-only result" }),
      },
    },
  );
  for (const mode of ["find", "search"]) {
    scope.mode.value = mode;
    await scope.retrieve();
  }
  assert.equal(calls.map((call) => call.mode).join(","), "find,search");
  assert.equal(calls[0].query, "delivery");
  assert.equal(calls[0].uri, "viking://resources/");
  assert.equal(calls[0].context_type, "resource");
  assert.equal(calls[0].limit, 10);
  assert.equal("case_insensitive" in calls[0], false);
  await scope.openContent(scope.items.value[0]);
  assert.equal(scope.content.value, "Read-only result");
  scope.uri.value = "";
  await scope.retrieve();
  assert.equal(calls[2].uri, undefined);
  scope.limit.value = 101;
  await scope.retrieve();
  assert.equal(calls.length, 3);
  assert.equal(scope.error.value, "retrieval.invalid");
});

test("home memory notice shows only when unreachable and refreshes until unmounted", async () => {
  const file = new URL("../src/components/overview/MemoryNotice.vue", import.meta.url);
  const { descriptor } = parse(fs.readFileSync(file, "utf8"));
  assert.match(descriptor.template.content, /status\?\.state === 'unreachable'/);
  const ast = source("../src/components/overview/MemoryNotice.vue");
  const code = ast.statements
    .filter((statement) => !ts.isImportDeclaration(statement))
    .map((statement) => statement.getText(ast))
    .join("\n");
  const hooks = {};
  const timers = [];
  const states = ["no_identity", "ready"];
  const context = {
    ref,
    onMounted: (fn) => (hooks.mounted = fn),
    onUnmounted: (fn) => (hooks.unmounted = fn),
    useModuleI18n: () => ({ tm: (key) => key }),
    memoryData: (data) => data,
    memoryApi: { status: async () => ({ state: states.shift() }) },
    document: { hidden: false },
    setInterval: (fn, ms) => timers.push({ fn, ms }) - 1,
    clearInterval: (id) => (timers[id].cleared = true),
  };
  vm.runInNewContext(
    ts.transpileModule(code, {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText + "\nthis.status = status;",
    context,
  );
  hooks.mounted();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.status.value.state, "no_identity");
  timers[0].fn();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(context.status.value.state, "ready");
  hooks.unmounted();
  assert.equal(timers[0].cleared, true);
});
