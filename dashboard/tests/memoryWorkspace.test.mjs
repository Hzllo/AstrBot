import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { parse } from "vue/compiler-sfc";

const stateSource = fs.readFileSync(
  new URL("../src/views/memory/memoryState.ts", import.meta.url),
  "utf8",
);
const compiled = ts.transpileModule(stateSource, {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
  },
}).outputText;
const context = {
  exports: {},
  AbortController,
  require: () => ({ isAxiosError: (error) => Boolean(error?.isAxiosError), getAuthSession: () => "fixture-token" }),
};
vm.runInNewContext(compiled, context);
const {
  createMemoryRequest,
  displayMemoryPath,
  memoryData,
  memoryError,
  memoryAlertClass,
  memoryPathUri,
  memoryRoots,
} = context.exports;

test("superseded and cancelled reads cannot replace the current file selection", () => {
  const requests = createMemoryRequest();
  const first = requests.start();
  const second = requests.start();
  assert.equal(first.aborted, true);
  assert.equal(requests.current(first), false);
  assert.equal(requests.current(second), true);
  requests.cancel();
  assert.equal(requests.current(second), false);
});

test("backend failures remain failures and preserve safe response messages", () => {
  assert.deepEqual(
    memoryData({ data: { status: "ok", data: { pending: 2 } } }),
    { pending: 2 },
  );
  assert.throws(
    () =>
      memoryData({ data: { status: "error", message: "Memory unavailable" } }),
    /Memory unavailable/,
  );
  assert.equal(
    memoryError(
      { isAxiosError: true, response: { data: { message: "Source denied" } } },
      "Retry",
    ),
    "Source denied",
  );
  assert.equal(
    memoryError(
      { isAxiosError: true, message: "Contains request details" },
      "Retry",
    ),
    "Retry",
  );
});

test("the memory entry follows future tasks and all locales expose the complete workspace", () => {
  const sidebar = fs.readFileSync(
    new URL(
      "../src/layouts/full/vertical-sidebar/sidebarItem.ts",
      import.meta.url,
    ),
    "utf8",
  );
  assert.ok(sidebar.indexOf("to: '/memory'") > sidebar.indexOf("to: '/cron'"));
  const route = fs.readFileSync(
    new URL("../src/router/MainRoutes.ts", import.meta.url),
    "utf8",
  );
  assert.match(route, /path: '\/memory'/);
  for (const locale of ["zh-CN", "en-US", "ja-JP", "ru-RU"]) {
    const values = JSON.parse(
      fs.readFileSync(
        new URL(
          `../src/i18n/locales/${locale}/features/memory.json`,
          import.meta.url,
        ),
        "utf8",
      ),
    );
    assert.deepEqual(Object.keys(values.tabs).sort(), [
      "experiences",
      "files",
      "retrieval",
    ]);
    assert.ok(values.files.deleteConfirm && values.experiences.noOutcomes);
    assert.equal(values.arranger, undefined);
    assert.equal(values.stats, undefined);
  }
});

test("new knowledge bases preselect the local provider while editing retains its bound provider", () => {
  const page = fs.readFileSync(
    new URL("../src/views/knowledge-base/KBList.vue", import.meta.url),
    "utf8",
  );
  assert.match(page, /embedding_provider_id: 'haulbot_local_embedding'/);
  assert.match(page, /embedding_provider_id: kb.embedding_provider_id/);
  assert.match(page, /:disabled="editingKB !== null"/);
});

function fileEditorSave({ editable = true, fail = false } = {}) {
  const source = fs.readFileSync(
    new URL("../src/views/memory/MemoryFiles.vue", import.meta.url),
    "utf8",
  );
  const { descriptor } = parse(source);
  const ast = ts.createSourceFile(
    "MemoryFiles.ts",
    descriptor.scriptSetup.content,
    ts.ScriptTarget.Latest,
    true,
  );
  const save = ast.statements.find(
    (statement) =>
      ts.isFunctionDeclaration(statement) && statement.name?.text === "save",
  );
  const calls = [];
  const scope = {
    currentSession: () => true,
    mutationRequest: createMemoryRequest(),
    session: "fixture-token",
    editable: { value: editable },
    editorLoadFailed: { value: false },
    busy: { value: false },
    fileUri: { value: "viking://resources/example.md" },
    content: { value: "changed body" },
    original: { value: "original body" },
    revision: { value: "source-sha256" },
    dialog: { value: true },
    editorError: { value: "" },
    notice: { value: "" },
    active: true,
    t: (key) => key,
    memoryData,
    memoryError,
    memoryPathUri,
    roots: { value: [] },
    load: async () => {},
    memoryApi: {
      writeFile: async (payload) => {
        calls.push(payload);
        if (fail)
          throw {
            isAxiosError: true,
            response: { data: { message: "File changed; reopen it" } },
          };
        return { data: { status: "ok", data: {} } };
      },
    },
  };
  vm.createContext(scope);
  vm.runInContext(
    ts.transpileModule(save.getText(ast), {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText,
    scope,
  );
  return { scope, calls };
}

test("editing sends the loaded revision and never writes a read-only projection", async () => {
  const readOnly = fileEditorSave({ editable: false });
  await readOnly.scope.save();
  assert.equal(readOnly.calls.length, 0);
  const writable = fileEditorSave();
  await writable.scope.save();
  assert.equal(writable.calls[0].expected_revision, "source-sha256");
  assert.equal(writable.calls[0].content, "changed body");
  assert.equal(writable.scope.dialog.value, false);
});

test("a concurrent-file conflict preserves the draft and restores the save action", async () => {
  const editor = fileEditorSave({ fail: true });
  await editor.scope.save();
  assert.equal(editor.scope.editorError.value, "File changed; reopen it");
  assert.equal(editor.scope.content.value, "changed body");
  assert.equal(editor.scope.original.value, "original body");
  assert.equal(editor.scope.dialog.value, true);
  assert.equal(editor.scope.busy.value, false);
});

test("appending list pages keeps prior rows and updates repeated URIs without duplicates", () => {
  const merged = context.exports.appendMemoryPage(
    [{ uri: "first", name: "old" }],
    [
      { uri: "first", name: "new" },
      { uri: "second", name: "next" },
    ],
  );
  assert.equal(merged.length, 2);
  assert.equal(merged[0].name, "new");
  assert.equal(context.exports.appendMemoryPage(merged, []).length, 2);
});

test("memory paths show root labels and convert back to the original URI", () => {
  const roots = memoryRoots("viking://user/tms-7", (key) => key);
  const cases = [
    ["viking://user/tms-7/memories", "roots.memories"],
    ["viking://user/tms-7/memories/a/b.md", "roots.memories/a/b.md"],
    ["viking://user/tms-7/resources/doc.md", "roots.resources/doc.md"],
    ["viking://resources", "roots.shared"],
    ["viking://resources/team/x.md", "roots.shared/team/x.md"],
    [
      "viking://user/tms-7/sessions/s1/messages.jsonl",
      "roots.sessions/s1/messages.jsonl",
    ],
    ["viking://", "roots.all"],
  ];
  for (const [uri, label] of cases) {
    assert.equal(displayMemoryPath(uri, roots), label);
    assert.equal(memoryPathUri(label, roots), uri);
    assert.equal(memoryPathUri(uri, roots), uri);
  }
  for (const uri of [
    "viking:///x",
    "viking://user/tms-7/privacy/key",
    "viking://user/tms-8/memories/a.md",
    "viking://resourcesX/a",
  ])
    assert.equal(displayMemoryPath(uri, roots), uri);
  // The top-level label converts only as a whole.
  assert.equal(memoryPathUri("roots.all/x", roots), "roots.all/x");
  assert.equal(memoryPathUri("", roots), "");
  assert.equal(
    memoryPathUri("roots.memories/../privacy", roots),
    "viking://user/tms-7/memories/../privacy",
  );
  assert.equal(
    memoryRoots(undefined, (key) => key)
      .map(([uri]) => uri)
      .join(),
    "viking://resources,viking://",
  );
});

test("memory alerts stay readable on light surfaces and can be closed", () => {
  const page = fs.readFileSync(
    new URL("../src/views/memory/MemoryFiles.vue", import.meta.url),
    "utf8",
  );
  // Light styling follows the theme's dark flag, never a theme class name.
  assert.equal((page.match(/:class="alertClass"/g) || []).length, 2);
  assert.match(page, /memoryAlertClass\(theme\.current\.value\.dark\)/);
  assert.doesNotMatch(page, /\.v-theme--/);
  assert.equal(memoryAlertClass(false), "mb-4 memory-alert--light");
  assert.equal(memoryAlertClass(true), "mb-4");
  assert.match(page, /closable\s+@click:close="error = ''"/);
  assert.match(page, /closable\s+@click:close="notice = ''"/);
  assert.match(
    page,
    /\.memory-alert--light :deep\(\.v-alert__content\) \{\s*color: rgba\(var\(--v-theme-on-surface\), 0\.87\)/,
  );
  assert.match(page, /icon="mdi-delete-outline"\s+variant="text"\s+density="comfortable"/);
});


test("filesystem uses standard listing and resets when the account changes", () => {
  const page = fs.readFileSync(
    new URL("../src/views/memory/MemoryFiles.vue", import.meta.url),
    "utf8",
  );
  assert.match(page, /memoryApi\.files\(target, signal, nextOffset, session\)/);
  assert.match(page, /watch\(\s*\(\) => props\.userRoot/);
  assert.doesNotMatch(page, /teamEntries|withdrawTeamEntry|canWithdraw/);
});
