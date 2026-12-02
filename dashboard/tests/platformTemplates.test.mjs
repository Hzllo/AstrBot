import assert from "node:assert/strict";
import test from "node:test";
import {
  hasPlatformTemplate,
  platformTypeOptions,
  safeAuthorizationUrl,
} from "../src/utils/platformTemplates.mjs";

test("dynamic display names do not become persisted bot settings", () => {
  const templates = {
    feishu_employee: { type: "feishu_employee", group_targets: [], private_targets: [] },
    lark: { type: "lark" },
  };
  assert.deepEqual(
    platformTypeOptions(templates, { feishu_employee: "飞书数字员工", lark: "Feishu" }),
    [{ value: "feishu_employee", title: "飞书数字员工" }, { value: "lark", title: "lark" }],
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

test("authorization links accept only official Feishu HTTPS endpoints", () => {
  assert.equal(safeAuthorizationUrl("javascript:alert(1)"), "");
  assert.equal(safeAuthorizationUrl("https://secret@example.com/"), "");
  assert.equal(safeAuthorizationUrl("https://example.com/"), "");
  assert.equal(
    safeAuthorizationUrl("https://accounts.feishu.cn.attacker.test/"),
    "",
  );
  assert.equal(safeAuthorizationUrl("https://accounts.feishu.cn:8443/"), "");
  assert.equal(safeAuthorizationUrl("http://accounts.feishu.cn/"), "");
  assert.equal(
    safeAuthorizationUrl("https://accounts.feishu.cn/authorize"),
    "https://accounts.feishu.cn/authorize",
  );
  assert.equal(
    safeAuthorizationUrl("https://open.feishu.cn/page/cli?user_code=test"),
    "https://open.feishu.cn/page/cli?user_code=test",
  );
});
