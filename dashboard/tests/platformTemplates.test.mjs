import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_HIDDEN_PLATFORM_TYPES,
  editorPlatformMetadata,
  isHiddenPlatformSetting,
  platformTypeName,
  hasPlatformTemplate,
  parseHiddenPlatformTypes,
  platformTypeOptions,
  safeAuthorizationUrl,
  typeAndStatus,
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

test("new bots hide the build-time platform list, matched by platform type", () => {
  const hidden = parseHiddenPlatformTypes(undefined);
  assert.deepEqual(
    [...hidden],
    DEFAULT_HIDDEN_PLATFORM_TYPES.split(","),
  );
  assert.equal(hidden.size, 10);
  const templates = {
    "飞书（Lark）": { type: "lark" },
    "OneBot v11": { type: "aiocqhttp" },
    Telegram: { type: "telegram" },
    feishu_employee: { type: "feishu_employee" },
  };
  assert.deepEqual(
    platformTypeOptions(templates, {}, hidden).map((item) => item.value),
    ["飞书（Lark）", "Telegram", "feishu_employee"],
  );
  assert.deepEqual(
    [...parseHiddenPlatformTypes(" telegram, ,lark ")],
    ["telegram", "lark"],
  );
  assert.equal(parseHiddenPlatformTypes("").size, 0);
  assert.equal(platformTypeOptions(templates, {}, parseHiddenPlatformTypes("")).length, 4);
});

test("Feishu bots from the connection hide their empty App Secret field", () => {
  const metadata = { platform: { items: { id: { description: "机器人名称" }, app_id: {}, app_secret: { type: "string" } } } };
  const hidden = editorPlatformMetadata(metadata, { type: "lark", feishu_connection: true });
  assert.equal(hidden.platform.items.app_secret.invisible, true);
  assert.equal(hidden.platform.items.feishu_connection.invisible, true);
  assert.equal(hidden.platform.items.name.invisible, true);
  // The bot name is shown once, in its own field, not again as the ID.
  assert.equal(hidden.platform.items.id.invisible, true);
  assert.equal(metadata.platform.items.app_secret.invisible, undefined);
  assert.equal(editorPlatformMetadata(metadata, { type: "lark" }), metadata);
});

test("Connect Feishu bots hide every connection setting, manual Feishu bots show them", () => {
  const keys = ["enable", "app_id", "app_secret", "domain", "lark_connection_mode", "webhook_uuid",
    "lark_encrypt_key", "lark_verification_token"];
  const metadata = { platform: { items: Object.fromEntries(keys.map((key) => [key, { type: "string" }])) } };
  const config = { id: "飞书机器人", type: "lark", enable: true, feishu_connection: true,
    app_id: "cli_x", domain: "https://open.feishu.cn", lark_connection_mode: "socket" };
  const before = JSON.stringify(config);
  const items = editorPlatformMetadata(metadata, config).platform.items;
  const visible = keys.filter((key) => !items[key].invisible);
  assert.deepEqual(visible, ["enable"]);
  // Only the display changes: the bot keeps its values, so saving it keeps them.
  assert.equal(JSON.stringify(config), before);
  assert.ok(keys.every((key) => !metadata.platform.items[key].invisible));
  const manual = { ...config, feishu_connection: undefined };
  assert.equal(editorPlatformMetadata(metadata, manual), metadata);
});

test("settings of hidden platforms are not shown, others stay", () => {
  const hidden = parseHiddenPlatformTypes(undefined);
  assert.equal(isHiddenPlatformSetting("platform_specific.discord.pre_ack_emoji.enable", hidden), true);
  assert.equal(isHiddenPlatformSetting("platform_specific.lark.pre_ack_emoji.enable", hidden), false);
  assert.equal(isHiddenPlatformSetting("platform_specific.discord.pre_ack_emoji.enable", new Set()), false);
  assert.equal(isHiddenPlatformSetting("provider_settings.enable", hidden), false);
});

test("bot lists show the platform name used when creating bots", () => {
  const templates = {
    "飞书（Lark）": { type: "lark" },
    "钉钉（DingTalk）": { type: "dingtalk" },
    feishu_employee: { type: "feishu_employee" },
  };
  const names = { feishu_employee: "飞书数字员工" };
  assert.equal(platformTypeName("lark", templates, names), "飞书（Lark）");
  assert.equal(platformTypeName("dingtalk", templates, names), "钉钉（DingTalk）");
  assert.equal(platformTypeName("feishu_employee", templates, names), "飞书数字员工");
  assert.equal(platformTypeName("matrix", templates, names), "matrix");
  assert.equal(platformTypeName("", templates, names), "");
});

test("type and status read the same everywhere, with one space around the dot", () => {
  assert.equal(typeAndStatus("飞书（Lark）", "运行中"), "飞书（Lark） · 运行中");
  assert.equal(typeAndStatus("飞书数字员工", ""), "飞书数字员工");
  assert.equal(typeAndStatus("", "运行中"), "运行中");
});
