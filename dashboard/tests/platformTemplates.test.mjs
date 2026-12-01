import assert from "node:assert/strict";
import test from "node:test";
import {
  hasPlatformTemplate,
  platformTypeOptions,
  safeAuthorizationUrl,
} from "../src/utils/platformTemplates.mjs";

test("dynamic display names do not become persisted bot settings", () => {
  const templates = {
    feishu_employee: { type: "feishu_employee", app_secret: "" },
  };
  assert.deepEqual(
    platformTypeOptions(templates, { feishu_employee: "Employee account" }),
    [{ value: "feishu_employee", title: "Employee account" }],
  );
  assert.equal(templates.feishu_employee.display_name, undefined);
});

test("unavailable plugin templates lock existing platform configuration", () => {
  assert.equal(hasPlatformTemplate({ type: "missing" }, {}), false);
  assert.equal(
    hasPlatformTemplate({ type: "custom" }, { friendly: { type: "custom" } }),
    true,
  );
});

test("authorization links reject script and credential URLs", () => {
  assert.equal(safeAuthorizationUrl("javascript:alert(1)"), "");
  assert.equal(safeAuthorizationUrl("https://secret@example.com/"), "");
  assert.equal(
    safeAuthorizationUrl("https://accounts.feishu.cn/authorize"),
    "https://accounts.feishu.cn/authorize",
  );
});
