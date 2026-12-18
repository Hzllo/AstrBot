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
  require: () => ({ isAxiosError: (error) => Boolean(error?.isAxiosError) }),
};
vm.runInNewContext(compiled, context);
const {
  createMemoryRequest,
  displayMemoryPath,
  memoryData,
  memoryError,
  isTeamMemory,
  teamMemorySignIn,
  canWithdrawTeamEntry,
  teamWithdrawFailure,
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
    ["viking://resources/team", "roots.team"],
    ["viking://resources/team/x.md", "roots.team/x.md"],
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
    // The removed shared-resources root has no label of its own any more.
    "viking://resources",
    "viking://resources/teamwork/x.md",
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
    "viking://resources/team,viking://",
  );
});

test("the team root lists data entries read-only for employees without new-file actions", () => {
  const page = fs.readFileSync(
    new URL("../src/views/memory/MemoryFiles.vue", import.meta.url),
    "utf8",
  );
  assert.match(page, /target === TEAM_MEMORY_ROOT[\s\S]*memoryApi\.teamEntries/);
  assert.match(
    page,
    /!isTeamMemory\(item\.uri\) \|\| canWithdrawTeamEntry\(item, canWithdraw\)/,
  );
  assert.match(page, /:disabled="busy \|\| isTeamMemory\(uri\)"/);
  assert.match(page, /watch\(\s*\(\) => props\.userRoot/);
  assert.equal(isTeamMemory("viking://resources/team"), true);
  assert.equal(isTeamMemory("viking://resources/team/cases/id/entry.md"), true);
  assert.equal(isTeamMemory("viking://resources/teamwork/a.md"), false);
  assert.equal(isTeamMemory("viking://resources"), false);
});

test("a missing TMS sign-in is shown in the team list instead of ending the session", () => {
  const failure = (code, status = 409) => ({
    isAxiosError: true,
    response: { status, data: { data: { code } } },
  });
  assert.equal(teamMemorySignIn(failure("TEAM_MEMORY_TMS_RELOGIN")), "relogin");
  assert.equal(teamMemorySignIn(failure("TEAM_MEMORY_TMS_REQUIRED")), "required");
  assert.equal(teamMemorySignIn(failure(undefined, 502)), undefined);
  assert.equal(teamMemorySignIn(new Error("x")), undefined);
  const page = fs.readFileSync(
    new URL("../src/views/memory/MemoryFiles.vue", import.meta.url),
    "utf8",
  );
  assert.match(page, /teamSignIn === 'relogin'[\s\S]*useAuthStore\(\)\.logout\(\)/);
});

const ENTRY = {
  uri: "viking://resources/team/cases/id/entry.md",
  name: "Rule",
  entry_id: "00000000-0000-4000-8000-000000000001",
  revision: 7,
  state: "PUBLISHED",
};

test("only flagged administrators see withdrawal, and only for published entries", () => {
  assert.equal(canWithdrawTeamEntry(ENTRY, true), true);
  assert.equal(canWithdrawTeamEntry(ENTRY, false), false);
  assert.equal(canWithdrawTeamEntry({ ...ENTRY, state: "WITHDRAW_PENDING" }, true), false);
  assert.equal(canWithdrawTeamEntry({ ...ENTRY, revision: null }, true), false);
  const failure = (code) => ({
    isAxiosError: true,
    response: { data: { data: { code } } },
  });
  assert.equal(teamWithdrawFailure(failure("TEAM_MEMORY_VERSION_CONFLICT")), "conflict");
  assert.equal(teamWithdrawFailure(failure("TEAM_MEMORY_NOT_FOUND")), "gone");
  assert.equal(teamWithdrawFailure(failure(undefined)), undefined);
});

function teamWithdraw({ canWithdraw = true, confirmed = true, fail } = {}) {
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
  const withdraw = ast.statements.find(
    (statement) =>
      ts.isFunctionDeclaration(statement) && statement.name?.text === "withdraw",
  );
  const calls = [];
  const loads = [];
  const confirmations = [];
  const other = { ...ENTRY, uri: "other", entry_id: "other" };
  const scope = {
    canWithdraw: { value: canWithdraw },
    items: { value: [ENTRY, other] },
    busy: { value: false },
    error: { value: "" },
    notice: { value: "" },
    teamSignIn: { value: undefined },
    active: true,
    confirm: {},
    t: (key) => key,
    askForConfirmation: async (...args) => {
      confirmations.push(args);
      return confirmed;
    },
    canWithdrawTeamEntry,
    teamMemorySignIn,
    teamWithdrawFailure,
    memoryData,
    memoryError,
    load: async () => loads.push(true),
    memoryApi: {
      withdrawTeamEntry: async (entryId, revision) => {
        calls.push([entryId, revision]);
        if (fail) throw fail;
        return {
          data: { status: "ok", data: { state: "WITHDRAW_PENDING", created: true } },
        };
      },
    },
  };
  vm.createContext(scope);
  vm.runInContext(
    ts.transpileModule(withdraw.getText(ast), {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText,
    scope,
  );
  return { scope, calls, loads, confirmations };
}

const apiFailure = (code, message = "server message") => ({
  isAxiosError: true,
  response: { data: { message, data: code ? { code } : undefined } },
});

test("a confirmed withdrawal sends the revision and removes the entry at once", async () => {
  const run = teamWithdraw();
  await run.scope.withdraw(ENTRY);
  // The destructive confirmation names the action and uses the error color.
  assert.deepEqual({ ...run.confirmations[0][2] }, {
    title: "files.teamDeleteTitle",
    confirmText: "files.teamDeleteAction",
    color: "error",
  });
  assert.equal(run.confirmations[0][0], "files.teamDeleteConfirm");
  assert.deepEqual(run.calls, [[ENTRY.entry_id, 7]]);
  assert.deepEqual(
    run.scope.items.value.map((item) => item.uri),
    ["other"],
  );
  assert.equal(run.scope.notice.value, "files.teamDeleted");
  assert.equal(run.scope.busy.value, false);
});

test("withdrawal is not sent without the flag or confirmation", async () => {
  for (const options of [{ canWithdraw: false }, { confirmed: false }]) {
    const run = teamWithdraw(options);
    await run.scope.withdraw(ENTRY);
    assert.equal(run.calls.length, 0);
    assert.equal(run.scope.items.value.length, 2);
  }
});

test("withdrawal failures stay in place and never end the session", async () => {
  const conflict = teamWithdraw({ fail: apiFailure("TEAM_MEMORY_VERSION_CONFLICT") });
  await conflict.scope.withdraw(ENTRY);
  assert.equal(conflict.loads.length, 1);
  assert.equal(conflict.scope.error.value, "files.teamConflict");

  const gone = teamWithdraw({ fail: apiFailure("TEAM_MEMORY_NOT_FOUND", "gone") });
  await gone.scope.withdraw(ENTRY);
  assert.equal(gone.scope.items.value.length, 1);
  assert.equal(gone.scope.error.value, "gone");

  const relogin = teamWithdraw({ fail: apiFailure("TEAM_MEMORY_TMS_RELOGIN") });
  await relogin.scope.withdraw(ENTRY);
  assert.equal(relogin.scope.teamSignIn.value, "relogin");
  assert.equal(relogin.scope.items.value.length, 2);

  const denied = teamWithdraw({ fail: apiFailure(undefined, "no permission") });
  await denied.scope.withdraw(ENTRY);
  assert.equal(denied.scope.error.value, "no permission");
  assert.equal(denied.scope.items.value.length, 2);
  assert.equal(denied.scope.busy.value, false);
});

test("team list alerts stay readable on light surfaces and can be closed", () => {
  const page = fs.readFileSync(
    new URL("../src/views/memory/MemoryFiles.vue", import.meta.url),
    "utf8",
  );
  // Light styling follows the theme's dark flag, never a theme class name.
  assert.equal((page.match(/:class="alertClass"/g) || []).length, 3);
  assert.match(page, /memoryAlertClass\(theme\.current\.value\.dark\)/);
  assert.doesNotMatch(page, /\.v-theme--/);
  assert.equal(memoryAlertClass(false), "mb-4 memory-alert--light");
  assert.equal(memoryAlertClass(true), "mb-4");
  // The sign-in action uses on-surface text instead of low-contrast primary tonal.
  assert.match(page, /variant="outlined"\s+@click="useAuthStore\(\)\.logout\(\)"/);
  assert.match(page, /closable\s+@click:close="error = ''"/);
  assert.match(page, /closable\s+@click:close="notice = ''"/);
  assert.match(
    page,
    /\.memory-alert--light :deep\(\.v-alert__content\) \{\s*color: rgba\(var\(--v-theme-on-surface\), 0\.87\)/,
  );
  assert.match(page, /icon="mdi-delete-outline"\s+variant="text"\s+density="comfortable"/);
});
