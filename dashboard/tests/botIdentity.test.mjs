import assert from "node:assert/strict";
import test from "node:test";
import {
  createPlatformConfig,
  platformFormMetadata,
  platformLabel,
} from "../src/utils/platformTemplates.mjs";

test("bot names change labels without changing IDs or adapter metadata", () => {
  const bot = { id: "employee-1", type: "feishu_employee", name: "  订单助手 A  " };
  assert.equal(platformLabel(bot, "飞书员工"), "订单助手 A");
  bot.name = "客服 B";
  assert.equal(platformLabel(bot, "飞书员工"), "客服 B");
  assert.equal(bot.id, "employee-1");
  assert.equal(bot.type, "feishu_employee");
  assert.equal(platformLabel({ id: "telegram-1", type: "telegram" }), "telegram-1");
  assert.equal(
    platformLabel({ id: "feishu_employee", type: "feishu_employee" }, "飞书员工"),
    "飞书员工",
  );
});

test("new employee bots get independent IDs while names and targets remain separate", () => {
  const template = {
    id: "feishu_employee",
    type: "feishu_employee",
    enable: false,
    group_targets: [],
    private_targets: [],
  };
  const first = createPlatformConfig(template, "A");
  const second = createPlatformConfig(template, "A");
  assert.match(first.id, /^feishu_employee-[a-f0-9-]{36}$/);
  assert.notEqual(first.id, second.id);
  assert.equal(first.enable, true);
  first.name = "B";
  first.group_targets.push({ id: "oc_group", name: "Group" });
  assert.equal(first.id.startsWith("feishu_employee-"), true);
  assert.deepEqual(second.group_targets, []);
  assert.deepEqual(template.group_targets, []);
  assert.equal(template.id, "feishu_employee");
});

test("other platform defaults and manually assigned IDs are preserved", () => {
  const template = {
    id: "my-lark-app",
    type: "lark",
    enable: false,
    app_id: "test-app",
    domain: "https://example.invalid",
  };
  assert.deepEqual(createPlatformConfig(template, "Work"), { ...template, name: "Work" });
});

test("platform forms hide the separately edited name and lock only existing IDs", () => {
  const metadata = {
    platform: {
      items: {
        id: { type: "string", description: "Bot ID" },
        app_secret: { secret: true },
      },
    },
  };
  const create = platformFormMetadata(metadata);
  const edit = platformFormMetadata(metadata, true);
  assert.equal(create.platform.items.name.invisible, true);
  assert.equal(edit.platform.items.name.invisible, true);
  assert.equal(create.platform.items.id.readonly, undefined);
  assert.equal(edit.platform.items.id.readonly, true);
  assert.deepEqual(edit.platform.items.app_secret, { secret: true });
  assert.equal(metadata.platform.items.name, undefined);
  assert.equal(metadata.platform.items.id.readonly, undefined);
});
