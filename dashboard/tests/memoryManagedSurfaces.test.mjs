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

test("token chart date labels handle empty and numeric initialization ticks", () => {
  const ast = source("../src/views/memory/MemoryStats.vue");
  const options = ast.statements.find(
    (statement) =>
      ts.isVariableStatement(statement) &&
      statement.declarationList.declarations.some(
        (declaration) => declaration.name.getText(ast) === "chartOptions",
      ),
  );
  const context = {
    computed: (get) => ({ value: get() }),
    theme: { global: { current: { value: { dark: false, colors: {} } } } },
    days: { value: [{ date: "2026-12-02" }] },
    number: String,
    t: String,
  };
  vm.runInNewContext(
    ts.transpileModule(
      options.getText(ast) +
        "\nglobalThis.formatter = chartOptions.value.xaxis.labels.formatter;",
      {
        compilerOptions: { target: ts.ScriptTarget.ES2022 },
      },
    ).outputText,
    context,
  );
  assert.equal(context.formatter(undefined), "");
  assert.equal(context.formatter(null), "");
  assert.equal(context.formatter(0), "");
  assert.equal(context.formatter("2026-12-02"), "12-02");
});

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

test("context nodes reject paths without .md and preview reads the evaluated node content", async () => {
  const calls = [];
  const scope = functions(
    "../src/views/memory/MemoryArranger.vue",
    ["saveMount", "previewMount"],
    {
      busy: ref(false),
      formError: ref(""),
      toolUri: ref("mcp://source/tool"),
      nodeUri: ref("viking://resources/context"),
      title: ref(""),
      argumentsText: ref("{}"),
      mountDialog: ref(true),
      active: true,
      t: (key) => key,
      parseMemoryObject: JSON.parse,
      memoryData: (response) => response,
      memoryError: (error) => error.message,
      load: async () => {},
      previewRequest: request(),
      previewDialog: ref(false),
      previewUri: ref(""),
      previewContent: ref(""),
      previewError: ref(""),
      previewLoading: ref(false),
      memoryApi: {
        addMount: async (body) => {
          calls.push(body);
        },
        file: async (uri) => {
          calls.push(uri);
          return { content: "Actual tool result", editable: false };
        },
      },
    },
  );
  await scope.saveMount();
  assert.equal(calls.length, 0);
  assert.equal(scope.formError.value, "arranger.nodeUriInvalid");
  scope.nodeUri.value += ".md";
  await scope.saveMount();
  assert.equal(calls[0].node_uri, "viking://resources/context.md");
  await scope.previewMount({ node_uri: "viking://resources/context.md" });
  assert.equal(scope.previewContent.value, "Actual tool result");
  assert.equal(scope.previewLoading.value, false);
});

test("all retrieval modes send the requested scope and limit and open results without writing", async () => {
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
      caseInsensitive: ref(true),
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
  for (const mode of ["find", "search", "grep", "glob"]) {
    scope.mode.value = mode;
    await scope.retrieve();
  }
  assert.equal(
    calls.map((call) => call.mode).join(","),
    "find,search,grep,glob",
  );
  assert.equal(calls[0].query, "delivery");
  assert.equal(calls[0].uri, "viking://resources/");
  assert.equal(calls[0].context_type, "resource");
  assert.equal(calls[0].limit, 10);
  assert.equal(calls[0].case_insensitive, false);
  assert.equal(calls[2].case_insensitive, true);
  await scope.openContent(scope.items.value[0]);
  assert.equal(scope.content.value, "Read-only result");
  scope.uri.value = "";
  await scope.retrieve();
  assert.equal(calls[4].uri, undefined);
  scope.limit.value = 101;
  await scope.retrieve();
  assert.equal(calls.length, 5);
  assert.equal(scope.error.value, "retrieval.invalid");
});
