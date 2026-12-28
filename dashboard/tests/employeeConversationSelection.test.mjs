import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, createSSRApp, h, reactive, ref, watch } from "vue";
import { parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";
import { platformLabel, platformSummary } from "../src/utils/platformTemplates.mjs";

const common = JSON.parse(readFileSync(new URL("../src/i18n/locales/zh-CN/core/common.json", import.meta.url), "utf8"));
const translate = (key, params = {}) => {
  const value = key.replace(/^core\.common\./, "").split(".").reduce((value, part) => value?.[part], common) || key;
  return value.replace(/\{(\w+)\}/g, (_match, key) => params[key] ?? "");
};
const response = (data) => ({ data: { status: "ok", data } });
const plain = (value) => JSON.parse(JSON.stringify(value));
const settle = async () => { for (let index = 0; index < 10; index++) await Promise.resolve(); };

function source(file) {
  const { descriptor } = parse(readFileSync(new URL(`../src/components/${file}.vue`, import.meta.url), "utf8"));
  const program = ts.createSourceFile(file, (descriptor.scriptSetup || descriptor.script).content, ts.ScriptTarget.Latest, true);
  const script = program.statements.filter((node) => !ts.isImportDeclaration(node)).map((node) => node.getText(program)).join("\n");
  return { template: descriptor.template.content, script: ts.transpile(script, { target: ts.ScriptTarget.ESNext, module: ts.ModuleKind.ESNext }) };
}
const selectorSource = source("shared/UmoSelector");
const displaySource = source("shared/UmoDisplay");
const mappingsSource = source("config/SessionMappingsDialog");
const display = vm.runInNewContext(displaySource.script.replace("export default", "globalThis.component =") + "\ncomponent", {
  useI18n: () => ({ t: translate }), PlatformLogo: { template: "<span />" },
});
display.template = displaySource.template;

async function render(template, bindings) {
  const app = createSSRApp({ template, setup: () => bindings, components: {
    UmoDisplay: display,
    HoverCopyButton: { props: ["text"], template: '<button class="copy">{{ text }}</button>' },
  } });
  for (const tag of new Set(`${template}\n${displaySource.template}`.match(/v-[\w-]+(?=[\s/>])/g))) {
    if (tag === "v-data-table") continue;
    app.component(tag, { inheritAttrs: false, setup: (_props, { attrs, slots }) =>
      () => h("div", attrs, [slots.default?.(), slots.prepend?.(), slots.append?.(), slots["append-inner"]?.()]),
    });
  }
  app.component("v-data-table", { props: ["items"], setup: (props, { slots }) =>
    () => h("div", props.items.flatMap((item) => [slots["item.target"]?.({ item })])),
  });
  for (const name of ["UmoSelector", "SessionOverrides", "SessionGroupsDialog"])
    app.component(name, { template: "<span />" });
  app.config.globalProperties.$vuetify = { display: { width: 1200 } };
  return renderToString(app);
}

const employeeId = "feishu_employee-3fdba53b-161e-4e97-84ab-6db05381f358";
const person = `${employeeId}:FriendMessage:ou_contact`;
const group = `${employeeId}:GroupMessage:oc_group`;
const unknown = `${employeeId}:FriendMessage:ou_unknown`;
const other = "lark-bot:FriendMessage:ou_other";
const infos = [
  { umo: person, user_alias: "林小舟（华南）", auto_name: "林小舟", display_name: `林小舟 (${person})` },
  { umo: group, auto_name: "运输群", display_name: `运输群 (${group})` },
  { umo: other, auto_name: "Other contact" },
];

test("shared status and proactive platform labels change only for employee bots", async () => {
  const employee = { id: employeeId, type: "feishu_employee", name: "运输助手", display_name: "飞书数字员工" };
  const ordinary = { id: "lark-bot", type: "lark", name: "lark", display_name: "Feishu" };
  const bindings = { platformLabel, platformTm: () => "飞书数字员工", tm: (key) => key };
  const statusTemplate = source("overview/OverviewStatus").template.match(/<article v-for[\s\S]*?<\/article>/)[0];
  const status = await render(statusTemplate, { ...bindings, issues: [employee, ordinary] });
  assert.ok(status.includes("运输助手"));
  assert.ok(status.includes("Feishu · lark-bot"));
  assert.ok(!status.includes(employeeId));
  const cronTemplate = source("../views/CronJobPage").template.match(/<div v-if="proactivePlatforms.length"[\s\S]*?(?=<div v-else)/)[0];
  const cron = await render(cronTemplate, { ...bindings, proactivePlatforms: [employee, ordinary].map(platformSummary) });
  assert.ok(cron.includes("运输助手"));
  assert.ok(cron.includes("飞书数字员工"));
  assert.ok(!cron.includes(employeeId));
  assert.ok(cron.indexOf("Feishu") < cron.indexOf("lark-bot"));
  const unnamed = platformSummary({ ...employee, name: "" });
  assert.equal(unnamed.titleKey, "identity.employeeDefaultName");
  const localized = await render(cronTemplate, {
    ...bindings, platformTm: () => "Feishu employee", proactivePlatforms: [unnamed],
  });
  assert.ok(localized.includes("Feishu employee") && !localized.includes(employeeId));
});

test("proactive platform loading retains ordinary adapter names when no display name is provided", async () => {
  const proactivePlatforms = ref([]);
  const load = source("../views/CronJobPage").script.match(/async function loadPlatforms\(\)[\s\S]*?\n}/)[0];
  const context = vm.createContext({ proactivePlatforms, platformSummary, getAuthSession: () => "owner", botApi: { stats: async () => response({ platforms: [
    { id: employeeId, name: "运输助手", meta: { name: "feishu_employee", support_proactive_message: true } },
    { id: "lark-bot", name: "Ignored", meta: { name: "lark", support_proactive_message: true } },
    { id: "custom-bot", type: "custom", meta: { support_proactive_message: true } },
  ] }) } });
  await vm.runInContext(`${load}\nloadPlatforms()`, context);
  assert.deepEqual(plain(proactivePlatforms.value.map((platform) => platform.title)), ["运输助手", "lark", "custom"]);
});

async function selector(extra = {}) {
  const responseInfos = extra.responseInfos || infos;
  const props = reactive({ modelValue: person, multiple: false, label: "", platformId: employeeId,
    employeeBotName: "运输助手", excludedUmos: [], items: null, allowManual: false,
    clearable: true, readonly: false, disabled: false, ...extra });
  const events = [], requests = [], stops = [];
  const context = vm.createContext({
    computed, ref, defineProps: () => props, defineEmits: () => (...event) => events.push(event),
    defineExpose() {}, useI18n: () => ({ t: translate }), onBeforeUnmount() {},
    watch: (...args) => { const stop = watch(...args); stops.push(stop); return stop; },
    // A bot without conversation history is still named from bot_names.
    conversationApi: { filterOptions: async () => response({ bots: [], bot_names: { [employeeId]: "QA测试员工" } }) },
    sessionApi: { activeUmos: async (params) => {
      requests.push(params);
      return response({ umos: [...responseInfos.map((info) => info.umo), unknown], umo_infos: responseInfos });
    } },
  });
  const binding = vm.runInContext(`${selectorSource.script}\n;({ t, dialog, draft, infos, search, mode, manual, manualError, loading, failed,
    visibleLimit, botTypes, botNames, selectedValues, selectionText, filteredUmos, sessionName, loadUmos, openDialog, toggleUmo, addManual, confirmSelection, emit })`, context);
  binding.openDialog();
  await settle();
  return { ...binding, props, events, requests,
    render: () => render(selectorSource.template, { ...props, ...binding }),
    stop: () => stops.forEach((stop) => stop()),
  };
}

test("employee conversation picker renders human names and types without IDs, while search and save retain original UMOs", async () => {
  const app = await selector();
  const html = await app.render();
  assert.ok(html.includes("运输助手"));
  assert.ok(html.includes("林小舟（华南）"));
  assert.ok(html.includes("运输群"));
  assert.ok(html.includes("群聊"));
  assert.ok(html.includes("私聊"));
  assert.ok(html.includes("未命名会话"));
  for (const raw of [employeeId, "ou_contact", "oc_group", "ou_unknown", "UMO", "/sid", 'class="copy"'])
    assert.ok(!html.includes(raw), raw);
  assert.equal(app.selectionText.value, "林小舟（华南）");
  assert.equal(app.botNames.value[employeeId], "QA测试员工");
  app.search.value = "oc_group";
  assert.deepEqual(plain(app.filteredUmos.value), [group]);
  app.toggleUmo(group);
  app.confirmSelection();
  assert.deepEqual(app.events.at(-1), ["update:modelValue", group]);
  assert.ok(app.requests.every((params) => params.platform_id === employeeId));
  app.stop();
});

test("ordinary conversation pickers retain their raw details, copy actions and manual UMO selection", async () => {
  const app = await selector({ modelValue: other, platformId: "lark-bot", employeeBotName: "", allowManual: true });
  const html = await app.render();
  for (const raw of ["lark-bot", other, "UMO", "/sid", 'class="copy"']) assert.ok(html.includes(raw), raw);
  app.manual.value = "lark-bot:GroupMessage:manual-group";
  app.addManual();
  app.confirmSelection();
  assert.deepEqual(app.events.at(-1), ["update:modelValue", "lark-bot:GroupMessage:manual-group"]);
  app.stop();
});

test("webchat private sessions use their title and fall back to untitled", async () => {
  const titled = "webchat:FriendMessage:webchat!user!session-1";
  const untitled = "webchat:FriendMessage:webchat!user!session-2";
  const app = await selector({
    modelValue: titled,
    platformId: "webchat",
    responseInfos: [
      { umo: titled, platform: "webchat", message_type: "FriendMessage", auto_name: "用户聊天", session_title: "运单咨询" },
      { umo: untitled, platform: "webchat", message_type: "FriendMessage", auto_name: "用户聊天", session_title: "" },
    ],
  });
  const html = await app.render();
  assert.ok(html.includes("运单咨询"));
  assert.ok(html.includes("未标题"));
  assert.equal(app.selectionText.value, "运单咨询");
  app.search.value = "运单";
  assert.deepEqual(plain(app.filteredUmos.value), [titled]);
  app.stop();
});

test("employee mapping dialog limits visible conversations and uses names while profile updates retain raw targets", async () => {
  const props = reactive({ modelValue: false, employeeBot: { id: employeeId, name: "运输助手" } });
  const calls = [];
  const context = vm.createContext({
    computed, ref, defineProps: () => props, defineEmits: () => () => {}, defineExpose() {}, watch() {},
    useModuleI18n: (module) => ({ tm: module === "core/common" ? translate : (key) => key }),
    useConfirmDialog: () => ({}), askForConfirmation: async () => true,
    configProfileApi: { list: async () => response({ info_list: [] }) },
    configRouteApi: { list: async () => response({ routing: {} }) },
    sessionApi: {
      listGroups: async () => response({ groups: [] }), listRules: async () => response({ rules: [], total: 0 }),
      upsertRule: async (value) => { calls.push(plain(value)); return response({}); },
    },
  });
  const app = vm.runInContext(`${mappingsSource.script}\n;({ rows, filteredRows, sessionLabel, edit, targetLabel, editTargets, profileChoice, saveProfile,
    view, destination, busy, search, loading, saving, error, headers, groupDialog, groupPicker, groupDraft, groups, tm, configTm,
    close, back, startAdd, remove, changeSelection, load })`, context);
  app.rows.value = [
    ...infos.map((info) => ({ ...info, target: info.umo, target_type: "umo", overrides: {} })),
    { target: `${employeeId}:GroupMessage:*`, target_type: "umop", display_name: "Technical pattern" },
  ];
  assert.deepEqual(plain(app.filteredRows.value.map((row) => row.target)), [person, group]);
  assert.equal(app.sessionLabel(person), "林小舟（华南）");
  const html = await render(mappingsSource.template, { ...props, ...app });
  assert.ok(html.includes("林小舟（华南）"));
  assert.ok(html.includes("运输助手"));
  for (const raw of [employeeId, "ou_contact", "oc_group", "Technical pattern", "lark-bot"])
    assert.ok(!html.includes(raw), raw);
  app.edit(app.filteredRows.value[0], "profile");
  assert.equal(app.targetLabel.value, "林小舟（华南）");
  app.profileChoice.value = "work-profile";
  await app.saveProfile();
  assert.deepEqual(calls, [{ umo: person, rule_key: "config_overrides", rule_value: {}, profile_id: "work-profile" }]);
  props.employeeBot = undefined;
  app.rows.value = [{ target: other, target_type: "umo" }, { target: "lark-bot:GroupMessage:*", target_type: "umop" }];
  assert.equal(app.filteredRows.value.length, 2);
  app.edit(app.rows.value[0], "profile");
  assert.equal(app.targetLabel.value, other);
});
