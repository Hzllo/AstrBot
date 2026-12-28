import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { vueSetup } from "./helpers/vueSetup.mjs";

const ok = data => ({ data: { status: "ok", data } });

function page(runs, getRaw = () => null) {
  let logout;
  const { binding } = vueSetup("views/CronJobPage.vue", {
    cronApi: { runs },
    useTheme: () => ({}),
    useModuleI18n: () => ({ tm: key => key, getRaw }),
    onBeforeUnmount() {},
    getAuthSession: () => null,
    onAuthSessionChange: fn => { logout = fn; },
    AbortController,
    window: { setTimeout() {}, clearTimeout() {} },
  });
  return { ...binding, logout };
}

test("schedule errors are translated when displayed without changing the draft", () => {
  for (const language of ["zh-CN", "en-US", "ja-JP", "ru-RU"]) {
    const messages = JSON.parse(readFileSync(
      new URL(`../src/i18n/locales/${language}/features/cron.json`, import.meta.url), "utf8",
    ).trimStart());
    const p = page(undefined, key => key.split(".").reduce((m, k) => m?.[k], messages));
    p.newJob.value.note = "Tea";
    p.toast("CRON_UNIQUE_TARGET_REQUIRED", "error");
    assert.equal(p.snackbarMessage.value, messages.errors.CRON_UNIQUE_TARGET_REQUIRED);
    assert.ok(p.snackbarMessage.value);
    p.toast("CRON_UNKNOWN", "error");
    assert.equal(p.snackbarMessage.value, "messages.operationFailed");
    assert.equal(p.newJob.value.note, "Tea");
  }
});

test("agent schedules need a session while workbench scripts keep their own target", () => {
  const p = page();
  Object.assign(p.newJob.value, { name: "Tea", note: "Mention everyone", run_at: "2099-12-28T09:45" });
  assert.equal(p.validateJobForm(), false);
  assert.equal(p.snackbar.value.message, "messages.sessionRequired");
  p.newJob.value.session = "bot:GroupMessage:room";
  assert.equal(p.validateJobForm(), true);
  const payload = p.buildPayload();
  assert.equal(payload.session, p.newJob.value.session);
  assert.equal(payload.run_once, true);
  assert.equal("reminder_title" in payload, false);
  assert.equal("operation" in payload, false);
  assert.equal("group" in payload, false);
  p.jobs.value = [{ job_id: "script", job_type: "basic", name: "Script", description: "Run", cron_expression: "0 8 * * *" }];
  p.openEdit(p.jobs.value[0]);
  assert.equal(p.validateJobForm(), true);
  assert.equal("session" in p.buildPayload(), false);
});

test("paused tasks require new instructions in the normal editor and keep their session", () => {
  const p = page();
  const job = {
    job_id: "paused", job_type: "active_agent", status: "needs_confirmation", enabled: false,
    name: "Review", note: "Old summary", payload: { origin: "tool", session: "bot:FriendMessage:owner" },
    cron_expression: "*/2 * * * *",
  };
  p.jobs.value = [job];
  p.openEdit(job);
  assert.equal(p.dialogSubmitText.value, "actions.confirm");
  assert.equal(p.newJob.value.note, "");
  assert.equal(p.validateJobForm(), false);
  p.newJob.value.note = "Review the latest items every two minutes";
  assert.equal(p.validateJobForm(), true);
  const payload = p.buildPayload();
  assert.equal(payload.enabled, true);
  assert.equal(payload.session, job.payload.session);
  assert.equal(payload.cron_expression, job.cron_expression);
  assert.equal("operation" in payload, false);
  assert.equal("group" in payload, false);
});

test("run history paginates by run ID and cannot restore results after sign-out", async () => {
  const rows = Array.from({ length: 27 }, (_, i) => ({ id: 27 - i, job_id: "same", status: "completed" }));
  let resolve, signal;
  const p = page((limit, before, request) => {
    if (rows.length) return ok(rows.filter(r => !before || r.id < before).slice(0, limit));
    signal = request;
    return new Promise(finish => { resolve = finish; });
  });
  await p.loadRuns();
  assert.equal(p.runs.value.length, 25);
  assert.equal(p.moreRuns.value, true);
  await p.loadRuns(true);
  assert.deepEqual(Array.from(p.runs.value, r => r.id), rows.map(r => r.id));
  assert.equal(p.moreRuns.value, false);
  rows.length = 0;
  const pending = p.loadRuns();
  p.logout();
  assert.ok(signal.aborted);
  resolve(ok([{ id: 28, status: "running" }]));
  await pending;
  assert.equal(p.runs.value.length, 0);
  assert.equal(p.loadingRuns.value, false);
});
