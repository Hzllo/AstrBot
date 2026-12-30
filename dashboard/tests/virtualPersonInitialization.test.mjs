import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { task, status } from "./fixtures/virtualPerson.mjs";

import { createVirtualPersonState, virtualPersonCanRestartDraft, virtualPersonCanRetry, virtualPersonCharacters, virtualPersonEvidenceUrl, virtualPersonHasOutputs, virtualPersonProviderLabel, virtualPersonRunning } from "./helpers/virtualPersonState.mjs";

for (const personaError of [null, "PERSONA_TOO_LONG"]) {
  test(`knowledge-only review can save an empty persona (${personaError || "no profile evidence"})`, async (t) => {
    const original = task();
    const currentTask = task({
      draft: {
        ...original.draft,
        persona_prompt: "",
        persona_error: personaError,
        profile: [{ text: "Coordinates deliveries", source_ids: ["messages:1"], as_of: null, status: "current" }],
        knowledge: [{ id: "topic-1", title: "Delivery appointments", category: "Operations", scope: "Operations", sections: [{ heading: "Booking", text: "Book before 16:00.", source_ids: ["messages:1"], as_of: "2026-12-03", status: "current" }] }],
        facts: [],
      },
    });
    const calls = [];
    const model = createVirtualPersonState({
      status: async () => ok(status(currentTask)),
      apply: async (id, body) => { calls.push([id, body]); return ok(task({ ...currentTask, status: "completed", can_apply: false })); },
    });
    t.after(() => model.dispose());
    await model.load();
    await model.apply();
    assert.equal(calls.length, 1);
    assert.equal(calls[0][1].persona_prompt, "");
    assert.deepEqual([...calls[0][1].memory_fact_ids], []);
  });
}

test("removing a generated persona prompt does not silently skip that persona", async (t) => {
  let writes = 0;
  const model = createVirtualPersonState({
    status: async () => ok(status()),
    apply: async () => { writes++; return ok(task()); },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = "";
  await model.apply();
  assert.equal(writes, 0);
});

const ok = (data) => ({ data: { status: "ok", data } });
function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}
async function settle() {
  for (let index = 0; index < 6; index++) await Promise.resolve();
}

test("opening the card restores the server draft and selects only evidenced facts without changing settings", async (t) => {
  const requests = [];
  const model = createVirtualPersonState({
    async status() {
      requests.push("status");
      return ok(status());
    },
  });
  t.after(() => model.dispose());

  await model.load();

  assert.equal(model.state.selectedProviderId, "model-1");
  assert.equal(model.state.data.memory.state, "no_identity");
  assert.equal(model.state.personaPrompt, "Use concise, clear work replies.");
  assert.deepEqual(Array.from(model.state.memoryFactIds), ["fact-1"]);
  assert.deepEqual(requests, ["status"]);
});

test("refreshing an unchanged draft retains the user's persona edits and explicit fact selection", async (t) => {
  const model = createVirtualPersonState({ status: async () => ok(status()) });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = "My reviewed wording, kept while status refreshes.";
  model.state.memoryFactIds = ["fact-2"];
  model.state.selectedProviderId = "model-2";

  await model.load();

  assert.equal(model.state.personaPrompt, "My reviewed wording, kept while status refreshes.");
  assert.deepEqual(Array.from(model.state.memoryFactIds), ["fact-2"]);
  assert.equal(model.state.selectedProviderId, "model-2");
});

test("preparation observes a delayed first memory health check without a manual refresh", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let memoryState = "no_identity";
  let reads = 0;
  const model = createVirtualPersonState({
    status: async () => {
      reads++;
      return ok({ ...status(null), memory: { state: memoryState } });
    },
  });
  t.after(() => model.dispose());
  await model.load();

  for (let index = 0; index < 12; index++) {
    t.mock.timers.tick(10000);
    await settle();
    assert.equal(model.state.data.memory.state, "no_identity");
  }
  memoryState = "ready";
  t.mock.timers.tick(10000);
  await settle();

  assert.equal(model.state.data.memory.state, "ready");
  assert.equal(reads, 14);
  assert.equal(model.state.loading, false);
});

test("loading, unavailable memory and failed status reads never invent readiness", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const first = deferred();
  const recovery = deferred();
  let reads = 0;
  const model = createVirtualPersonState({
    status: async () => {
      reads++;
      if (reads === 1) return first.promise;
      if (reads === 2) return ok({ ...status(null), memory: { state: "unreachable" } });
      if (reads === 3) throw new Error("offline");
      return recovery.promise;
    },
  });
  t.after(() => model.dispose());
  const loading = model.load();
  assert.equal(model.state.loading, true);
  assert.equal(model.state.data, null);
  first.resolve(ok(status(null)));
  await loading;
  assert.equal(model.state.data.memory.state, "no_identity");

  t.mock.timers.tick(10000);
  await settle();
  assert.equal(model.state.data.memory.state, "unreachable");
  t.mock.timers.tick(10000);
  await settle();
  assert.equal(model.state.data.memory.state, "unreachable");
  assert.equal(model.state.error, "load");
  t.mock.timers.tick(10000);
  await settle();
  assert.equal(model.state.loading, false);
  assert.equal(model.state.data.memory.state, "unreachable");
  recovery.resolve(ok({ ...status(null), memory: { state: "ready" } }));
  await settle();
  assert.equal(model.state.data.memory.state, "ready");
  assert.equal(model.state.error, "");
});

test("running work refreshes preparation through the same polling loop", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let current = task({ status: "collecting", draft: null, can_apply: false });
  let statusReads = 0;
  let taskReads = 0;
  const model = createVirtualPersonState({
    status: async () => {
      statusReads++;
      if (statusReads > 1) current = task({ status: "analyzing", draft: null, can_apply: false });
      return ok({ ...status(current), memory: { state: statusReads > 1 ? "ready" : "no_identity" } });
    },
    task: async () => { taskReads++; return ok(current); },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.selectedProviderId = "model-2";
  for (let index = 0; index < 4; index++) {
    t.mock.timers.tick(2000);
    await settle();
  }
  assert.equal(taskReads, 4);
  assert.equal(statusReads, 1);
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(model.state.data.memory.state, "ready");
  assert.equal(model.state.task.status, "analyzing");
  assert.equal(model.state.selectedProviderId, "model-2");
  assert.equal(model.state.loading, false);
  assert.equal(statusReads, 2);
  assert.equal(taskReads, 4);
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(taskReads, 5);
});

test("a manual refresh supersedes a slow preparation read without overlapping polls or losing edits", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const stale = deferred();
  let reads = 0;
  let oldSignal;
  const model = createVirtualPersonState({
    status: async signal => {
      reads++;
      if (reads === 2) {
        oldSignal = signal;
        return stale.promise;
      }
      return ok({ ...status(), memory: { state: reads > 2 ? "ready" : "no_identity" } });
    },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = "My reviewed wording";
  model.state.memoryFactIds = ["fact-2"];
  model.state.selectedProviderId = "model-2";
  model.state.reviewOpen = true;
  t.mock.timers.tick(10000);
  await settle();
  assert.equal(model.state.loading, false);
  t.mock.timers.tick(60000);
  await settle();
  assert.equal(reads, 2);
  await model.load();
  assert.equal(oldSignal.aborted, true);
  stale.resolve(ok(status()));
  await settle();
  assert.equal(model.state.data.memory.state, "ready");
  assert.equal(model.state.personaPrompt, "My reviewed wording");
  assert.deepEqual(Array.from(model.state.memoryFactIds), ["fact-2"]);
  assert.equal(model.state.selectedProviderId, "model-2");
  assert.equal(model.state.reviewOpen, true);
  t.mock.timers.tick(10000);
  await settle();
  assert.equal(reads, 4);
});

test("a replacement card session ignores a disposed session's late preparation response", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const late = deferred();
  let oldReads = 0;
  let newReads = 0;
  let oldSignal;
  const old = createVirtualPersonState({
    status: async signal => {
      if (++oldReads === 1) return ok(status(null));
      oldSignal = signal;
      return late.promise;
    },
  });
  t.after(() => old.dispose());
  await old.load();
  t.mock.timers.tick(10000);
  await settle();
  old.dispose();
  const next = createVirtualPersonState({
    status: async () => {
      newReads++;
      return ok({ ...status(null), memory: { state: newReads > 1 ? "ready" : "no_identity" } });
    },
  });
  t.after(() => next.dispose());
  await next.load();
  late.resolve(ok({ ...status(null), memory: { state: "ready" } }));
  await settle();
  assert.equal(oldSignal.aborted, true);
  assert.equal(old.state.data.memory.state, "no_identity");
  assert.equal(next.state.data.memory.state, "no_identity");
  t.mock.timers.tick(10000);
  await settle();
  assert.equal(oldReads, 2);
  assert.equal(newReads, 2);
  assert.equal(next.state.data.memory.state, "ready");
});

test("saving displays all output states immediately, including before any parallel output starts", () => {
  assert.equal(virtualPersonHasOutputs(task({ status: "applying" })), true);
  assert.equal(virtualPersonHasOutputs(task()), false);
  assert.equal(virtualPersonHasOutputs(null), false);
  const partial = task({ status: "partial" });
  partial.outputs.memory.status = "failed";
  assert.equal(virtualPersonHasOutputs(partial), true);
  const analyzing = task({ status: "analyzing" });
  analyzing.outputs.knowledge_base.status = "processing";
  assert.equal(virtualPersonHasOutputs(analyzing), true);
});

test("parallel output polling retains each output's progress and failure without completing the whole run", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const initial = task({ status: "applying", stage: "applying", can_apply: false });
  const progressed = task({
    ...initial,
    progress: {
      analysis: { completed: 45, failed: 0, total: 45 },
      merge: { completed: 44, failed: 0, total: 44 },
      knowledge_base: { completed: 120, failed: 1, total: 191 },
      memory: { completed: 40, failed: 0, total: 80 },
    },
    outputs: {
      persona: { status: "completed", completed: 1, failed: 0, id: "persona-1", error: null },
      knowledge_base: { status: "processing", completed: 120, failed: 1, id: "kb-1", error: null },
      memory: { status: "processing", completed: 40, failed: 0, id: "memory-1", error: null },
    },
  });
  let reads = 0;
  const model = createVirtualPersonState({
    status: async () => ok(status(initial)),
    task: async () => { reads++; return ok(progressed); },
  });
  t.after(() => model.dispose());
  await model.load();
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(model.state.task.stage, "applying");
  assert.equal(model.state.task.outputs.persona.status, "completed");
  assert.equal(model.state.task.outputs.knowledge_base.status, "processing");
  assert.equal(model.state.task.outputs.knowledge_base.failed, 1);
  assert.equal(model.state.task.progress.knowledge_base.completed, 120);
  assert.equal(model.state.task.progress.memory.completed, 40);
  assert.equal(model.state.task.status, "applying");
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(reads, 2);
});

test("a failed run displays paused outputs and retains real counts without continuing task polls", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const initial = task({ status: "applying", stage: "applying", can_apply: false });
  const terminal = task({
    ...initial,
    status: "failed",
    stage: "ACCOUNT_CHANGED",
    can_retry: true,
    progress: { ...initial.progress, knowledge_base: { completed: 3, failed: 0, total: 8 } },
    outputs: {
      ...initial.outputs,
      knowledge_base: { status: "paused", completed: 3, failed: 0, id: "kb-1", error: "OUTPUT_INTERRUPTED" },
    },
  });
  let reads = 0;
  let current = initial;
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    task: async () => { reads++; current = terminal; return ok(current); },
  });
  t.after(() => model.dispose());
  await model.load();
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(model.state.task.status, "failed");
  assert.equal(model.state.task.outputs.knowledge_base.status, "paused");
  assert.equal(model.state.task.progress.knowledge_base.completed, 3);
  assert.equal(model.state.task.progress.knowledge_base.total, 8);
  assert.equal(virtualPersonRunning(model.state.task), false);
  t.mock.timers.tick(20000);
  await settle();
  assert.equal(reads, 1);
  assert.equal(model.state.task.status, "failed");
  assert.equal(model.state.task.progress.knowledge_base.completed, 3);
});

test("only the manual reinitialization action requests missing outputs", async () => {
  const calls = [];
  const generated = {
    client: { setConfig() {} },
    startVirtualPersonTask: (options) => { calls.push(["start", options]); return Promise.resolve(ok(task())); },
    useCollectedVirtualPersonTask: (options) => { calls.push(["useCollected", options]); return Promise.resolve(ok(task())); },
  };
  const facade = { exports: {}, require(name) {
    if (name === './generated/openapi-v1') return generated;
    if (name === './http') return { httpClient: {} };
    throw new Error(`Unexpected facade import: ${name}`);
  } };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(new URL('../src/api/v1.ts', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, facade);
  const signal = new AbortController().signal;
  await facade.exports.virtualPersonApi.start('model-2', '3m', signal);
  await facade.exports.virtualPersonApi.start('model-2', '3m', signal, true);
  await facade.exports.virtualPersonApi.useCollected('initialization-1', 'model-1', signal);
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    ['start', { body: { provider_id: 'model-2', collection_range: '3m' }, signal: {} }],
    ['start', { body: { provider_id: 'model-2', collection_range: '3m', missing_only: true }, signal: {} }],
    ['useCollected', { path: { task_id: 'initialization-1' }, body: { provider_id: 'model-1' }, signal: {} }],
  ]);
  assert.equal(calls[0][1].signal, signal);
  assert.equal(calls[1][1].signal, signal);
  assert.equal(calls[2][1].signal, signal);
});

test("reinitialize after a partial result runs once and leaves application to the server", async t => {
  const requests = [];
  const started = deferred();
  const previous = task({ status: "partial", can_apply: false, can_retry: false, collection_range: "6m" });
  const model = createVirtualPersonState({
    status: async () => ok(status(previous)),
    start: async (...args) => { requests.push(args); return started.promise; },
  });
  t.after(() => model.dispose());
  await model.load();
  const first = model.reinitialize();
  await model.reinitialize();
  assert.equal(requests.length, 1);
  assert.deepEqual(requests[0].slice(0, 2), ["model-1", "6m"]);
  assert.equal(requests[0][3], true);
  started.resolve(ok(task({ id: "manual", missing_outputs: ["persona"], can_apply: false })));
  await first;
  assert.equal(virtualPersonRunning(model.state.task), true);
  await model.reinitialize();
  assert.equal(requests.length, 1);
});

test("the default profile can be resynchronized when no model is online", async t => {
  const calls = [];
  const model = createVirtualPersonState({
    status: async () => ok({ ...status(null), providers: [] }),
    start: async (id, range, signal, missing) => {
      calls.push([id, missing]);
      return ok(task({ status: "completed", missing_outputs: [], can_apply: false }));
    },
  });
  t.after(() => model.dispose());
  await model.load();
  await model.reinitialize();
  assert.deepEqual(calls, [[null, true]]);
  assert.equal(virtualPersonRunning(model.state.task), false);
});

test("applying sends the reviewed prompt, explicit facts and revision while retaining partial results for retry", async (t) => {
  const requests = [];
  const partial = task({
    status: "partial",
    can_apply: false,
    can_retry: true,
    review: { persona_prompt: "My approved persona wording.", memory_fact_ids: ["fact-2"], apply_to_employee: false },
    outputs: {
      persona: { status: "completed", id: "my-persona", completed: 1, failed: 0, error: null },
      knowledge_base: { status: "completed", id: "my-kb", completed: 4, failed: 0, error: null },
      memory: { status: "unavailable", id: null, completed: 0, failed: 1, error: "MEMORY_NOT_ENABLED" },
    },
  });
  const model = createVirtualPersonState({
    status: async () => ok(status()),
    async apply(id, payload) {
      requests.push({ id, payload: JSON.parse(JSON.stringify(payload)) });
      return ok(partial);
    },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.reviewOpen = true;
  model.state.personaPrompt = "My approved persona wording.";
  model.state.memoryFactIds = ["fact-2"];
  assert.equal("applyToEmployee" in model.state, false);

  await model.apply();

  assert.deepEqual(requests, [{ id: "initialization-1", payload: {
    persona_prompt: "My approved persona wording.",
    memory_fact_ids: ["fact-2"],
    expected_revision: "a".repeat(64),
  } }]);
  assert.equal(model.state.task.status, "partial");
  assert.equal(model.state.task.outputs.persona.id, "my-persona");
  assert.equal(model.state.task.outputs.memory.status, "unavailable");
  assert.equal(model.state.reviewOpen, true);
  assert.equal(model.state.busy, "");
});

test("selecting a different model cannot silently save an online draft produced by the original model", async (t) => {
  const calls = [];
  const model = createVirtualPersonState({
    status: async () => ok(status()),
    async apply(id, body) { calls.push([id, body]); return ok(task({status: 'completed', can_apply: false})); },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.selectedProviderId = 'model-2';
  await model.apply();
  assert.deepEqual(calls, []);
  assert.equal(model.state.task.provider_id, 'model-1');
  model.state.selectedProviderId = 'model-1';
  await model.apply();
  assert.equal(calls.length, 1);
  assert.equal(model.state.task.status, 'completed');
});

test("a status read started before apply cannot replace its completed result", async (t) => {
  const stale = deferred();
  let reads = 0;
  let oldSignal;
  const model = createVirtualPersonState({
    status: async (signal) => {
      if (++reads === 1) return ok(status());
      oldSignal = signal;
      return stale.promise;
    },
    apply: async () => ok(task({ status: "completed", can_apply: false })),
  });
  t.after(() => model.dispose());
  await model.load();
  const oldRead = model.load();
  await model.apply();
  stale.resolve(ok(status()));
  await oldRead;

  assert.equal(model.state.task.status, "completed");
  assert.equal(oldSignal.aborted, true);
});

test("active work polls real task state and stops task polls once the draft is ready", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const requests = [];
  let current = task({ status: "collecting", draft: null, can_apply: false });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    async task(id) {
      requests.push(id);
      current = requests.length === 1
        ? task({ status: "analyzing", draft: null, can_apply: false })
        : task();
      return ok(current);
    },
  });
  t.after(() => model.dispose());
  await model.load();

  t.mock.timers.tick(2000);
  await settle();
  assert.deepEqual(requests, ["initialization-1"]);
  assert.equal(model.state.task.status, "analyzing");

  t.mock.timers.tick(2000);
  await settle();
  assert.equal(model.state.task.status, "ready");
  t.mock.timers.tick(20000);
  await settle();
  assert.equal(requests.length, 2);
  assert.equal(model.state.task.status, "ready");
});

test("one click starts the selected configured chat model even with memory disabled, and repeated clicks do not duplicate work", async (t) => {
  const started = deferred();
  const providers = [];
  const model = createVirtualPersonState({
    status: async () => ok(status(null)),
    start: async (providerId, collectionRange) => {
      providers.push(providerId, collectionRange);
      return started.promise;
    },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.selectedProviderId = "model-2";

  const first = model.start();
  const second = model.start();
  assert.deepEqual(providers, ["model-2", "3m"]);
  started.resolve(ok(task({ status: "collecting", provider_id: "model-2", draft: null, can_apply: false })));
  await Promise.all([first, second]);
  assert.equal(model.state.task.provider_id, "model-2");
  assert.equal(model.state.data.memory.state, "no_identity");
});

test("cancel retains completed output receipts and retry acts on the same task", async (t) => {
  const calls = [];
  const outputs = {
    ...task().outputs,
    persona: { status: "completed", id: "existing-persona", completed: 1, failed: 0, error: null },
  };
  const model = createVirtualPersonState({
    status: async () => ok(status(task({ status: "applying", outputs, can_apply: false }))),
    async cancel(id) {
      calls.push(["cancel", id]);
      return ok(task({ status: "cancelled", outputs, can_apply: false, can_retry: true }));
    },
    async retry(id) {
      calls.push(["retry", id]);
      return ok(task({ status: "applying", outputs, can_apply: false }));
    },
  });
  t.after(() => model.dispose());
  await model.load();

  await model.cancel();
  assert.equal(model.state.task.status, "cancelled");
  assert.equal(model.state.task.outputs.persona.id, "existing-persona");
  await model.retry();
  assert.deepEqual(calls, [["cancel", "initialization-1"], ["retry", "initialization-1"]]);
  assert.equal(model.state.task.outputs.persona.id, "existing-persona");
});

test("using collected data follows server eligibility and sends one request without another review", async (t) => {
  const requested = deferred();
  const calls = [];
  const current = task({ status: "collecting", stage: "messages", draft: null, can_apply: false });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    async useCollected(...args) {
      calls.push(args);
      return requested.promise;
    },
  });
  t.after(() => model.dispose());
  await model.load();
  await model.useCollected();
  assert.equal(calls.length, 0);
  model.state.task.can_use_collected = true;
  model.state.selectedProviderId = "model-2";
  model.state.reviewOpen = true;
  const first = model.useCollected();
  const repeated = model.useCollected();
  assert.equal(model.state.busy, "useCollected");
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], current.id);
  assert.equal(calls[0][1], "model-2");
  assert.equal(calls[0].length, 3);
  assert.ok(calls[0][2] instanceof AbortSignal);
  requested.resolve(ok({ ...current, provider_id: "model-2", stage: "finishing_collection", can_use_collected: false, use_collected: true }));
  await Promise.all([first, repeated]);
  assert.equal(model.state.reviewOpen, false);
  assert.equal(model.state.task.use_collected, true);
  assert.equal(model.state.task.stage, "finishing_collection");
  assert.equal(model.state.task.provider_id, "model-2");
  assert.deepEqual(JSON.parse(JSON.stringify(model.state.task.issues)), current.issues);
  assert.equal(model.state.busy, "");
  await model.useCollected();
  assert.equal(calls.length, 1);
});

test("stopping an approved extraction leaves the saved choice with the service", async (t) => {
  const calls = [];
  const current = task({ status: "analyzing", stage: "analyzing", draft: null, can_apply: false, can_use_collected: true, use_collected: true, apply_to_employee: false });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    async useCollected(...args) {
      calls.push(args);
      return ok({ ...current, can_use_collected: false });
    },
  });
  t.after(() => model.dispose());
  await model.load();
  await model.stop();
  assert.equal(calls.length, 1);
  assert.equal(calls[0][1], "model-1");
  assert.ok(calls[0][2] instanceof AbortSignal);
});

test("saved materials without a selected model require an explicit configured model before continuing", async (t) => {
  const calls = [];
  const current = task({ provider_id: null, provider_name: null, provider_available: false, status: "paused", stage: "paused", draft: null, can_apply: false, can_use_collected: true });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    async useCollected(id, providerId) {
      calls.push([id, providerId]);
      return ok({ ...current, provider_id: providerId, status: "analyzing", stage: "analyzing", can_use_collected: false, use_collected: true });
    },
  });
  t.after(() => model.dispose());
  await model.load();
  assert.equal(model.state.selectedProviderId, '');
  await model.useCollected();
  assert.deepEqual(calls, []);
  model.state.selectedProviderId = 'removed-model';
  await model.useCollected();
  assert.deepEqual(calls, []);
  model.state.selectedProviderId = 'model-2';
  await model.useCollected();
  assert.deepEqual(calls, [[current.id, 'model-2']]);
  assert.equal(model.state.task.provider_id, 'model-2');
  assert.deepEqual(JSON.parse(JSON.stringify(model.state.task.counts)), current.counts);
});

test("direct processing keeps polling through its ready checkpoint and preserves partial output failures", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let polls = 0;
  let current = task({ status: "ready", use_collected: true, can_apply: false });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    async task() {
      polls++;
      current = polls === 1
        ? task({ status: "applying", stage: "memory", use_collected: true, can_apply: false })
        : task({ status: "partial", stage: "finished", use_collected: true, can_apply: false, can_retry: true,
          outputs: { ...task().outputs, memory: { status: "failed", id: null, completed: 0, failed: 1, error: "MEMORY_WRITE_FAILED" } } });
      return ok(current);
    },
  });
  t.after(() => model.dispose());
  await model.load();
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(model.state.task.status, "applying");
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(model.state.task.status, "partial");
  assert.equal(model.state.task.outputs.memory.error, "MEMORY_WRITE_FAILED");
  assert.equal(model.state.task.issues.length, 1);
  assert.equal(model.state.task.can_retry, true);
  t.mock.timers.tick(20000);
  await settle();
  assert.equal(polls, 2);
  assert.equal(model.state.task.status, "partial");
  assert.equal(model.state.task.outputs.memory.error, "MEMORY_WRITE_FAILED");
});

test("a rejected use-collected request retains material counts and reports the stable error without claiming success", async (t) => {
  const current = task({ status: "paused", stage: "EMPLOYEE_UNAVAILABLE", draft: null, can_apply: false, can_use_collected: true });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    async useCollected() {
      throw { isAxiosError: true, response: { data: { data: { code: "EMPLOYEE_UNAVAILABLE" }, message: "Private upstream detail" } } };
    },
  });
  t.after(() => model.dispose());
  await model.load();
  await model.useCollected();
  assert.equal(model.state.task.status, "paused");
  assert.equal(model.state.task.use_collected, false);
  assert.deepEqual(JSON.parse(JSON.stringify(model.state.task.counts)), current.counts);
  assert.equal(model.state.error, "useCollected");
  assert.equal(model.state.errorCode, "EMPLOYEE_UNAVAILABLE");
  assert.equal(model.state.busy, "");
});

test("a status read started before use-collected cannot replace its accepted task", async (t) => {
  const stale = deferred();
  let reads = 0;
  let oldSignal;
  const current = task({ status: "collecting", stage: "messages", draft: null, can_apply: false, can_use_collected: true });
  const model = createVirtualPersonState({
    async status(signal) {
      if (++reads === 1) return ok(status(current));
      oldSignal = signal;
      return stale.promise;
    },
    useCollected: async () => ok({ ...current, stage: "finishing_collection", can_use_collected: false, use_collected: true }),
  });
  t.after(() => model.dispose());
  await model.load();
  const oldRead = model.load();
  await model.useCollected();
  stale.resolve(ok(status(current)));
  await oldRead;
  assert.equal(oldSignal.aborted, true);
  assert.equal(model.state.task.use_collected, true);
  assert.equal(model.state.task.stage, "finishing_collection");
});

test("evidence links allow web URLs without credentials and do not execute imported content", () => {
  assert.equal(virtualPersonEvidenceUrl("https://example.feishu.cn/docx/fixture"), "https://example.feishu.cn/docx/fixture");
  for (const url of [null, "", "/api/v1/config", "javascript:alert(1)", "data:text/html,example", "https://user:pass@example.com/"])
    assert.equal(virtualPersonEvidenceUrl(url), undefined);
});

test("an apply conflict keeps reviewed edits and exposes only the stable error code", async (t) => {
  const model = createVirtualPersonState({
    status: async () => ok(status()),
    async apply() {
      throw { isAxiosError: true, response: { data: { data: { code: "DRAFT_CHANGED" }, message: "Raw upstream content must stay hidden" } } };
    },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = "Keep my reviewed wording.";
  model.state.reviewOpen = true;

  await model.apply();

  assert.equal(model.state.errorCode, "DRAFT_CHANGED");
  assert.equal(model.state.error, "apply");
  assert.equal(model.state.personaPrompt, "Keep my reviewed wording.");
  assert.equal(model.state.reviewOpen, true);
  assert.equal(model.state.busy, "");
});

test("cold-start recovery keeps observing a paused task while its employee connection becomes available", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const model = createVirtualPersonState({
    status: async () => ok(status(task({ status: "paused", stage: "waiting_employee", draft: null, can_apply: false, can_retry: true }))),
    task: async () => ok(task({ status: "collecting", stage: "messages", draft: null, can_apply: false })),
  });
  t.after(() => model.dispose());
  await model.load();

  t.mock.timers.tick(2000);
  await settle();

  assert.equal(model.state.task.status, "collecting");
});

test("leaving the page aborts observation without cancelling server work or accepting a late response", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const response = deferred();
  let calls = 0;
  let signal;
  let cancellations = 0;
  const model = createVirtualPersonState({
    status: async () => ok(status(task({ status: "collecting", draft: null, can_apply: false }))),
    async task(_id, currentSignal) {
      calls++;
      signal = currentSignal;
      return response.promise;
    },
    async cancel() { cancellations++; },
  });
  await model.load();
  t.mock.timers.tick(2000);
  await settle();

  model.dispose();
  response.resolve(ok(task()));
  await settle();
  t.mock.timers.tick(20000);
  await settle();

  assert.equal(signal.aborted, true);
  assert.equal(model.state.task.status, "collecting");
  assert.equal(calls, 1);
  assert.equal(cancellations, 0);
});

test("declining regeneration keeps edited persona and fact selections without sending a retry", async (t) => {
  let requests = 0;
  let confirmations = 0;
  const model = createVirtualPersonState({
    status: async () => ok(status(task({ can_retry: true }))),
    retry: async () => { requests++; return ok(task({ draft: null, status: "collecting", can_apply: false })); },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = "My unsaved reviewed prompt.";
  model.state.memoryFactIds = ["fact-2"];

  await model.retry(async () => { confirmations++; return false; });

  assert.equal(confirmations, 1);
  assert.equal(requests, 0);
  assert.equal(model.state.personaPrompt, "My unsaved reviewed prompt.");
  assert.deepEqual(Array.from(model.state.memoryFactIds), ["fact-2"]);
  assert.equal(model.state.task.status, "ready");
  assert.equal(model.state.busy, "");
});

test("confirming changed fact selection permits regeneration, while unchanged drafts retry without confirmation", async (t) => {
  for (const edited of [true, false]) {
    let confirmations = 0;
    let requests = 0;
    const model = createVirtualPersonState({
      status: async () => ok(status(task({ can_retry: true }))),
      async retry(id) {
        assert.equal(id, "initialization-1");
        requests++;
        return ok(task({ status: "collecting", draft: null, can_apply: false }));
      },
    });
    t.after(() => model.dispose());
    await model.load();
    if (edited) model.state.memoryFactIds = [];

    await model.retry(async () => { confirmations++; return true; });

    assert.equal(confirmations, edited ? 1 : 0);
    assert.equal(requests, 1);
    assert.equal(model.state.task.status, "collecting");
  }
});

test("rebuilding the page restores the applied review including an intentionally empty fact selection", async (t) => {
  const saved = task({
    status: "completed",
    can_apply: false,
    review: { persona_prompt: "The employee's actual reviewed wording.", memory_fact_ids: [], apply_to_employee: true },
  });
  const firstPage = createVirtualPersonState({ status: async () => ok(status(saved)) });
  await firstPage.load();
  firstPage.dispose();

  const rebuilt = createVirtualPersonState({ status: async () => ok(status(saved)) });
  t.after(() => rebuilt.dispose());
  await rebuilt.load();

  assert.equal(rebuilt.state.personaPrompt, "The employee's actual reviewed wording.");
  assert.deepEqual(Array.from(rebuilt.state.memoryFactIds), []);
  assert.equal(rebuilt.state.draftRevision, "a".repeat(64));
  assert.equal(rebuilt.state.task.draft.persona_prompt, "Use concise, clear work replies.");
});

test("an existing submitted review cannot be applied again as a newly edited draft", async (t) => {
  let applications = 0;
  const model = createVirtualPersonState({
    status: async () => ok(status(task({
      review: { persona_prompt: "Already reviewed wording.", memory_fact_ids: ["fact-2"], apply_to_employee: true },
    }))),
    apply: async () => { applications++; return ok(task()); },
  });
  t.after(() => model.dispose());
  await model.load();

  await model.apply();

  assert.equal(applications, 0);
  assert.equal(model.state.personaPrompt, "Already reviewed wording.");
  assert.deepEqual(Array.from(model.state.memoryFactIds), ["fact-2"]);
});

test("polling restores the submitted review while the original draft revision stays unchanged", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const review = { persona_prompt: "Actual stored wording.", memory_fact_ids: [] };
  const model = createVirtualPersonState({
    status: async () => ok(status()),
    apply: async () => ok(task({ status: "applying", stage: "memory", can_apply: false, review })),
    task: async () => ok(task({ status: "completed", can_apply: false, review })),
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = "Actual stored wording.";
  model.state.memoryFactIds = [];
  await model.apply();
  model.state.personaPrompt = "A stale local value";

  t.mock.timers.tick(2000);
  await settle();

  assert.equal(model.state.personaPrompt, "Actual stored wording.");
  assert.deepEqual(Array.from(model.state.memoryFactIds), []);
  assert.equal(model.state.draftRevision, "a".repeat(64));
  assert.equal(model.state.task.status, "completed");
});

test("a retired run keeps its review, stops writes and explains how to continue in every locale", async (t) => {
  let writes = 0;
  const model = createVirtualPersonState({
    status: async () => ok(status(task({
      status: "failed", stage: "TASK_SUPERSEDED", can_apply: false, can_retry: false,
      review: { persona_prompt: "Historical reviewed wording.", memory_fact_ids: [], apply_to_employee: true },
      issues: [{ source: "task", code: "TASK_SUPERSEDED", count: 1 }],
    }))),
    apply: async () => { writes++; },
    retry: async () => { writes++; },
  });
  t.after(() => model.dispose());
  await model.load();
  await model.retry();
  await model.apply();
  assert.equal(writes, 0);
  assert.equal(model.state.personaPrompt, "Historical reviewed wording.");
  assert.deepEqual(Array.from(model.state.memoryFactIds), []);

  const expected = {
    "zh-CN": {
      TASK_SUPERSEDED: "本轮已停用，不能继续或重试：它的资料来自旧版本（没有按一年窗口采集），或已有更新的一轮初始化接替。请点“重新初始化”；已经保存到人格、知识库和记忆的内容不受影响。",
      APPLICATION_PUBLISH_FAILED: "本次资源保存未能开始，请稍后重试。",
      DOCUMENT_CONFLICT: "工作知识文档已被手工修改，原文已保留，请先处理冲突。",
    },
    "en-US": {
      TASK_SUPERSEDED: "This run is retired and cannot continue or retry: its materials come from an older version (not collected within the one-year window), or a newer run took over. Use Initialize again. Content already saved to the persona, knowledge base and memory is unaffected.",
      APPLICATION_PUBLISH_FAILED: "Resource saving could not start. Please retry later.",
      DOCUMENT_CONFLICT: "A work knowledge document was edited manually. Its content is preserved; resolve the conflict before continuing.",
    },
    "ja-JP": {
      TASK_SUPERSEDED: "この実行は停止済みで、続行や再試行はできません。旧バージョンの資料（1 年の期間で取得されていない）か、より新しい実行に引き継がれています。「再初期化」を使ってください。人格・ナレッジベース・記憶に保存済みの内容は影響を受けません。",
      APPLICATION_PUBLISH_FAILED: "リソースの保存を開始できませんでした。後でもう一度お試しください。",
      DOCUMENT_CONFLICT: "業務ナレッジベースの文書に手動の変更があります。内容は保持されています。先に競合を解消してください。",
    },
    "ru-RU": {
      TASK_SUPERSEDED: "Этот запуск остановлен и не может продолжиться или повториться: его материалы собраны старой версией (не за годовой период) либо его заменил более новый запуск. Нажмите «Инициализировать повторно». Уже сохранённые персона, база знаний и память не затрагиваются.",
      APPLICATION_PUBLISH_FAILED: "Не удалось начать сохранение ресурсов. Повторите попытку позже.",
      DOCUMENT_CONFLICT: "Рабочий документ базы знаний изменён вручную. Его содержимое сохранено; сначала разрешите конфликт.",
    },
  };
  const localeLoaders = Object.fromEntries(Object.keys(expected).map(locale => [locale, async () => ({
    features: { welcome: JSON.parse(fs.readFileSync(new URL(`../src/i18n/locales/${locale}/features/welcome.json`, import.meta.url), "utf8")) },
  })]));
  const i18n = { exports: {}, require: name => name === "./translations" ? { localeLoaders } : createRequire(import.meta.url)(name) };
  const translatorSource = fs.readFileSync(new URL("../src/i18n/composables.ts", import.meta.url), "utf8");
  vm.runInNewContext(ts.transpileModule(translatorSource, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, i18n);
  for (const [locale, messages] of Object.entries(expected)) {
    await i18n.exports.initI18n(locale);
    const { tm } = i18n.exports.useModuleI18n("features/welcome");
    for (const [code, message] of Object.entries(messages))
      assert.equal(tm(`virtualPerson.issues.${code}`), message);
  }
});

test("persona length counts characters the way the server limits them", () => {
  assert.equal(virtualPersonCharacters("我确认下😀"), 5);
  assert.equal("我确认下😀".length, 6);
  assert.equal(virtualPersonCharacters(null), 0);
});

test("a sole available model is selected on every status refresh, including after the task model goes offline", async (t) => {
  const current = status(task({ provider_available: false }));
  current.providers = [{ id: 'model-2', name: 'Only model', model: 'Only model' }];
  const model = createVirtualPersonState({ status: async () => ok(current) });
  t.after(() => model.dispose());
  await model.load();
  assert.equal(model.state.selectedProviderId, 'model-2');
  current.providers = [{ id: 'model-3', name: 'Replacement', model: 'Replacement' }];
  current.memory.state = 'unreachable';
  await model.load();
  assert.equal(model.state.selectedProviderId, 'model-3');
  assert.equal(model.state.data.memory.state, 'unreachable');
});

test("zero models clears a stale selection and cannot start a request", async (t) => {
  let writes = 0;
  let current = status(null);
  const model = createVirtualPersonState({ status: async () => ok(current), start: async () => { writes++; } });
  t.after(() => model.dispose());
  await model.load();
  current = { ...current, providers: [] };
  await model.load();
  await model.start();
  assert.equal(model.state.selectedProviderId, '');
  assert.equal(writes, 0);
});

test("provider labels show the model only when it differs from the name", () => {
  assert.equal(virtualPersonProviderLabel({ id: 'private/id', name: 'gpt-6.1-sol', model: 'gpt-6.1-sol' }), 'gpt-6.1-sol');
  assert.equal(virtualPersonProviderLabel({ id: 'private/id', name: 'Work', model: 'gpt-6.1-sol' }), 'Work · gpt-6.1-sol');
});

test("retry requires server eligibility and the live task model flag, independent of the cached providers", async (t) => {
  for (const canRetry of [false, true]) for (const available of [false, true]) {
    let writes = 0;
    const current = task({ status: 'partial', can_apply: false, can_retry: canRetry, provider_available: available });
    const model = createVirtualPersonState({
      status: async () => ok(status(current)),
      retry: async () => { writes++; return ok(current); },
    });
    t.after(() => model.dispose());
    await model.load();
    await model.retry();
    assert.equal(writes, Number(canRetry && available));
  }
  assert.equal(virtualPersonCanRetry(task({ status: 'analyzing', can_retry: true })), false);
});

test("a task poll can take a model offline without refreshing the provider list", async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const current = task({ status: 'analyzing', stage: 'analyzing', can_apply: false });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    task: async () => ok({ ...current, status: 'partial', provider_available: false, can_retry: true }),
  });
  t.after(() => model.dispose());
  await model.load();
  t.mock.timers.tick(2000);
  await settle();
  assert.equal(model.state.data.providers[0].id, 'model-1');
  assert.equal(model.state.task.provider_available, false);
  assert.equal(virtualPersonCanRetry(model.state.task), false);
});

test("the single stop action preserves collected-data eligibility and prevents duplicate requests", async (t) => {
  for (const phase of [
    { status: 'collecting', stage: 'messages' },
    { status: 'analyzing', stage: 'analyzing' },
    { status: 'applying', stage: 'memory' },
    { status: 'paused', stage: 'waiting_employee' },
    { status: 'ready', stage: 'ready', use_collected: true },
  ]) for (const canUseCollected of [false, true]) {
    const response = deferred();
    const calls = [];
    const current = task({ ...phase, can_apply: false, can_use_collected: canUseCollected });
    const model = createVirtualPersonState({
      status: async () => ok(status(current)),
      cancel: async id => { calls.push(['cancel', id]); return response.promise; },
      useCollected: async (id, providerId) => { calls.push(['useCollected', id, providerId]); return response.promise; },
    });
    t.after(() => model.dispose());
    await model.load();
    const first = model.stop();
    const second = model.stop();
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], canUseCollected ? 'useCollected' : 'cancel');
    response.resolve(ok({ ...current, status: 'partial', stage: 'finished', can_use_collected: false }));
    await Promise.all([first, second]);
    assert.equal(model.state.busy, '');
  }
});

test("stop cannot regenerate an offline ready draft after automatically or manually selecting a replacement model", async t => {
  for (const singleReplacement of [false, true]) {
    const current = task({ provider_available: false, can_use_collected: true });
    const data = status(current);
    data.providers = [data.providers[1], { id: 'model-3', name: 'Third provider', model: 'Third model' }];
    if (singleReplacement) data.providers = [data.providers[0]];
    const calls = [];
    const model = createVirtualPersonState({
      status: async () => ok(data),
      useCollected: async () => { calls.push('useCollected'); return ok(current); },
      cancel: async () => { calls.push('cancel'); return ok(current); },
    });
    t.after(() => model.dispose());
    await model.load();
    if (singleReplacement) assert.equal(model.state.selectedProviderId, 'model-2');
    else {
      assert.equal(model.state.selectedProviderId, '');
      model.state.selectedProviderId = 'model-3';
    }
    model.state.personaPrompt = 'Keep my reviewed draft';
    model.state.memoryFactIds = ['fact-2'];
    model.state.reviewOpen = true;
    const draft = JSON.stringify(model.state.task.draft);
    await Promise.all([model.stop(), model.stop()]);
    assert.deepEqual(calls, []);
    assert.equal(model.state.task.id, current.id);
    assert.equal(JSON.stringify(model.state.task.draft), draft);
    assert.equal(model.state.personaPrompt, 'Keep my reviewed draft');
    assert.deepEqual(Array.from(model.state.memoryFactIds), ['fact-2']);
    assert.equal(model.state.reviewOpen, true);
    assert.equal(model.state.busy, '');
    assert.equal(model.state.error, '');
  }
});

test("online ready drafts and other nonrunning tasks cannot be stopped regardless of collected-material eligibility", async t => {
  for (const current of [null, task({ can_use_collected: true }),
    ...['cancelled', 'failed', 'paused', 'partial', 'completed'].map(taskStatus => task({
      status: taskStatus, stage: taskStatus, can_apply: false, can_use_collected: true,
    }))]) {
    const calls = [];
    const model = createVirtualPersonState({
      status: async () => ok(status(current)),
      useCollected: async () => { calls.push('useCollected'); return ok(current); },
      cancel: async () => { calls.push('cancel'); return ok(current); },
    });
    t.after(() => model.dispose());
    await model.load();
    for (const providerId of ['model-1', 'model-2']) {
      model.state.selectedProviderId = providerId;
      await model.stop();
    }
    assert.deepEqual(calls, []);
    assert.equal(model.state.task?.status, current?.status);
    assert.equal(model.state.busy, '');
    assert.equal(model.state.error, '');
  }
});

test("start keeps an unsubmitted review protected and never starts during an active read", async (t) => {
  let writes = 0;
  const model = createVirtualPersonState({ status: async () => ok(status()), start: async () => { writes++; } });
  t.after(() => model.dispose());
  await model.load();
  await model.start();
  model.state.task = null;
  model.state.loading = true;
  await model.start();
  assert.equal(writes, 0);
});

test("only an unsaved ready draft with an offline task model bypasses the review lock", () => {
  assert.equal(virtualPersonCanRestartDraft(task({ provider_available: false })), true);
  for (const current of [null, task(), task({ status: 'analyzing', provider_available: false }),
    task({ status: 'partial', provider_available: false }), task({ provider_available: false, draft: null }),
    task({ provider_available: false, review: { persona_prompt: 'Saved', memory_fact_ids: [], apply_to_employee: true } })]) {
    assert.equal(virtualPersonCanRestartDraft(current), false);
  }
});

test("declining an offline draft restart leaves edits intact and sends no mutation", async (t) => {
  let writes = 0;
  let confirmations = 0;
  const current = task({ provider_available: false, can_use_collected: true });
  const data = status(current);
  data.providers = [data.providers[1]];
  const model = createVirtualPersonState({
    status: async () => ok(data),
    start: async () => { writes++; }, cancel: async () => { writes++; }, useCollected: async () => { writes++; },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = 'My unsaved edited persona';
  model.state.memoryFactIds = ['fact-2'];
  model.state.reviewOpen = true;
  const draft = JSON.stringify(model.state.task.draft);
  await model.start(async () => { confirmations++; return false; });
  assert.equal(confirmations, 1);
  assert.equal(writes, 0);
  assert.equal(model.state.task.id, current.id);
  assert.equal(JSON.stringify(model.state.task.draft), draft);
  assert.equal(model.state.personaPrompt, 'My unsaved edited persona');
  assert.deepEqual(Array.from(model.state.memoryFactIds), ['fact-2']);
  assert.equal(model.state.reviewOpen, true);
  assert.equal(model.state.busy, '');
  await model.start();
  assert.equal(writes, 0, 'A missing confirmation handler cannot discard a draft');
});

test("confirming an offline ready restart sends only one start request, with one confirmation under repeated clicks", async (t) => {
  const confirmation = deferred();
  const response = deferred();
  const requests = [];
  let confirmations = 0;
  // Re-initializing reuses the time range the replaced run collected.
  const data = status(task({ provider_available: false, can_use_collected: true, collection_range: '6m' }));
  data.providers = [data.providers[1]];
  const model = createVirtualPersonState({
    status: async () => ok(data),
    start: async (providerId, collectionRange, signal) => { requests.push(['start', providerId, signal, collectionRange]); return response.promise; },
    cancel: async () => { requests.push(['cancel']); },
    useCollected: async () => { requests.push(['useCollected']); },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = 'Unsaved changes';
  const confirm = async () => { confirmations++; return confirmation.promise; };
  const first = model.start(confirm);
  const second = model.start(confirm);
  await model.apply();
  assert.equal(model.state.busy, 'start');
  assert.equal(confirmations, 1);
  assert.equal(requests.length, 0);
  confirmation.resolve(true);
  await settle();
  const third = model.start(confirm);
  assert.equal(requests.length, 1);
  assert.equal(requests[0][0], 'start');
  assert.equal(requests[0][1], 'model-2');
  assert.ok(requests[0][2] instanceof AbortSignal);
  assert.equal(requests[0][3], '6m');
  response.resolve(ok(task({ id: 'new-run', status: 'collecting', can_apply: false, draft: null, provider_id: 'model-2', provider_name: 'Another model' })));
  await Promise.all([first, second, third]);
  assert.equal(confirmations, 1);
  assert.equal(model.state.task.id, 'new-run');
  assert.equal(model.state.personaPrompt, '');
  assert.equal(model.state.busy, '');
});

test("running and other eligible-review locks still block restart even when the task model is offline", async (t) => {
  for (const current of [task(), task({ status: 'analyzing', provider_available: false }),
    task({ provider_available: false, use_collected: true }), task({ status: 'partial', provider_available: false })]) {
    let writes = 0;
    let confirmations = 0;
    const model = createVirtualPersonState({ status: async () => ok(status(current)), start: async () => { writes++; } });
    t.after(() => model.dispose());
    await model.load();
    await model.start(async () => { confirmations++; return true; });
    assert.equal(writes, 0);
    assert.equal(confirmations, 0);
  }
});

test("disposing while restart confirmation is open prevents a late approval from starting work", async () => {
  const confirmation = deferred();
  let writes = 0;
  const model = createVirtualPersonState({
    status: async () => ok(status(task({ provider_available: false }))),
    start: async () => { writes++; },
  });
  await model.load();
  const pending = model.start(async () => confirmation.promise);
  model.dispose();
  confirmation.resolve(true);
  await pending;
  assert.equal(writes, 0);
});

test("an offline ready draft saves the same reviewed content once without selecting its model or starting model work", async t => {
  for (const hasReplacement of [false, true]) {
    const current = task({ provider_available: false, can_use_collected: true });
    const data = status(current);
    data.providers = hasReplacement ? [data.providers[1]] : [];
    const response = deferred();
    const calls = [];
    const model = createVirtualPersonState({
      status: async () => ok(data),
      apply: async (id, body, signal) => { calls.push(['apply', id, JSON.parse(JSON.stringify(body)), signal]); return response.promise; },
      start: async () => { calls.push(['start']); }, cancel: async () => { calls.push(['cancel']); }, useCollected: async () => { calls.push(['useCollected']); },
    });
    t.after(() => model.dispose());
    await model.load();
    model.state.personaPrompt = 'Reviewed before the model went offline';
    model.state.memoryFactIds = ['fact-2'];
    const first = model.apply();
    const second = model.apply();
    let confirmations = 0;
    await model.start(async () => { confirmations++; return true; });
    assert.equal(confirmations, 0);
    assert.equal(model.state.busy, 'apply');
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], 'apply');
    assert.equal(calls[0][1], current.id);
    assert.deepEqual(calls[0][2], {
      persona_prompt: 'Reviewed before the model went offline', memory_fact_ids: ['fact-2'],
      expected_revision: current.draft.revision,
    });
    assert.ok(calls[0][3] instanceof AbortSignal);
    response.resolve(ok({ ...current, status: 'completed', can_apply: false, review: {
      persona_prompt: calls[0][2].persona_prompt, memory_fact_ids: calls[0][2].memory_fact_ids, apply_to_employee: true,
    } }));
    await Promise.all([first, second]);
    await model.apply();
    assert.equal(calls.length, 1);
    assert.equal(model.state.task.id, current.id);
    assert.equal(model.state.task.provider_id, current.provider_id);
    assert.equal(model.state.task.draft.revision, current.draft.revision);
  }
});

test("offline model availability never bypasses other-state, frozen-review or server eligibility guards", async t => {
  const invalid = ['collecting', 'analyzing', 'applying', 'completed', 'partial', 'failed', 'cancelled', 'paused']
    .map(taskStatus => task({ status: taskStatus, provider_available: false }));
  invalid.push(task({ provider_available: false, can_apply: false }), task({ provider_available: false, draft: null }),
    task({ provider_available: false, use_collected: true }), task({ provider_available: false, stage: 'waiting_employee' }),
    task({ provider_available: false, review: { persona_prompt: 'Frozen', memory_fact_ids: [], apply_to_employee: true } }));
  for (const current of invalid) {
    let calls = 0;
    const model = createVirtualPersonState({ status: async () => ok(status(current)), apply: async () => { calls++; } });
    t.after(() => model.dispose());
    await model.load();
    await model.apply();
    assert.equal(calls, 0, `${current.status}/${current.stage}`);
  }
});

test("an offline draft identity rejection retains the reviewed draft and restores busy state", async t => {
  const current = task({ provider_available: false });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    apply: async () => { throw { isAxiosError: true, response: { data: { data: { code: 'ACCOUNT_CHANGED' } } } }; },
  });
  t.after(() => model.dispose());
  await model.load();
  model.state.personaPrompt = 'Preserve my review';
  await model.apply();
  assert.equal(model.state.errorCode, 'ACCOUNT_CHANGED');
  assert.equal(model.state.error, 'apply');
  assert.equal(model.state.busy, '');
  assert.equal(model.state.personaPrompt, 'Preserve my review');
  assert.equal(model.state.task.id, current.id);
});

test("leaving during an offline draft save aborts the request and ignores its late result", async () => {
  const response = deferred();
  let signal;
  const current = task({ provider_available: false });
  const model = createVirtualPersonState({
    status: async () => ok(status(current)),
    apply: async (_id, _body, requestSignal) => { signal = requestSignal; return response.promise; },
  });
  await model.load();
  const pending = model.apply();
  model.dispose();
  response.resolve(ok({ ...current, status: 'completed', can_apply: false }));
  await pending;
  assert.equal(signal.aborted, true);
  assert.equal(model.state.task.status, 'ready');
});
