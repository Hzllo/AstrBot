import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, ref } from "vue";
import isEqual from "lodash/isEqual.js";
import * as identity from "../src/utils/platformTemplates.mjs";

const apiProgram = ts.createSourceFile("api.ts", readFileSync(
  new URL("../src/api/v1.ts", import.meta.url), "utf8",
), ts.ScriptTarget.Latest, true);
const validator = apiProgram.statements.find((node) =>
  ts.isFunctionDeclaration(node) && node.name?.text === "validateBotConfig");
const validatorScript = ts.transpileModule(validator.getText(apiProgram).replace("export ", ""), {
  compilerOptions: { target: ts.ScriptTarget.ESNext, module: ts.ModuleKind.ESNext },
}).outputText;

function withValidation(globals) {
  const context = vm.createContext({ platformConfigForm: { value: null }, ...globals });
  vm.runInContext(validatorScript, context);
  return context;
}

function componentScript(file) {
  const source = readFileSync(new URL(file, import.meta.url), "utf8")
    .match(/<script(?: setup)?[^>]*>([\s\S]*?)<\/script>/)[1];
  return ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
}

function canonicalConfig(config) {
  return Object.fromEntries(
    ["type", "id", "name", "enable", "group_targets", "private_targets"]
      .map((key) => [key, key === "name" ? config.name.trim() : config[key]]),
  );
}

function addForm({ validate = async (config) => ({ data: {
  status: "ok", data: { config: canonicalConfig(config) },
} }), nativeAppReady = true } = {}) {
  const calls = [];
  const program = componentScript("../src/components/platform/AddNewPlatform.vue");
  const script = program.statements
    .filter((node) => !ts.isImportDeclaration(node))
    .map((node) => node.getText(program))
    .join("\n")
    .replace("export default", "globalThis.component =");
  const context = withValidation({
    ...identity,
    isEqual,
    VCard: {}, VDialog: {}, AstrBotConfig: {}, AstrBotCoreConfigWrapper: {},
    ConfigProfileDrawer: {}, PlatformRegistrationAction: {}, FeishuEmployeeSettings: {}, UmoSelector: {},
    getPlatformDescription: () => "",
    pluginExtensionApi: {
      get: async (path) => {
        calls.push(["account", path]);
        return { data: { status: "ok", data: { native_app_ready: nativeAppReady } } };
      },
      post: async (path, config) => {
        calls.push(["validate", path, structuredClone(config)]);
        return validate(config);
      },
    },
    botApi: Object.fromEntries(["create", "update"].map((method) => [method, async (...args) => {
      calls.push([method, ...args.map((value) => structuredClone(value))]);
      return { data: { status: "ok", message: "Saved" } };
    }])),
  });
  vm.runInContext(script, context);
  const component = context.component;
  const app = {
    ...component.data(),
    updatingMode: false,
    embedded: true,
    show: true,
    config_data: { platform: [] },
    metadata: { platform_group: { metadata: { platform: { config_template: {
      feishu_employee: { id: "feishu_employee", type: "feishu_employee", group_targets: [], private_targets: [] },
      lark: { id: "custom-lark", type: "lark", enable: false },
    } } } } },
    $route: { path: "/platforms" },
    $router: { push: async (to) => calls.push(["route", to]) },
    $emit: (...args) => calls.push(["emit", ...args]),
    tm: (key) => key,
  };
  for (const [key, method] of Object.entries(component.methods)) app[key] = method.bind(app);
  for (const [key, computed] of Object.entries(component.computed)) {
    Object.defineProperty(app, key, typeof computed === "function"
      ? { get: computed.bind(app) }
      : { get: computed.get.bind(app), set: computed.set.bind(app) });
  }
  return {
    app, calls,
    select(type) {
      app.selectedPlatformType = type;
      component.watch.selectedPlatformType.call(app, type);
    },
  };
}

test("selecting employee then naming and renaming preserves one generated identity", () => {
  const { app, select } = addForm();
  select("feishu_employee");
  app.botName = "助手 A";
  const id = app.selectedPlatformConfig.id;
  app.botName = "助手 B";
  assert.equal(app.selectedPlatformConfig.name, "助手 B");
  assert.equal(app.selectedPlatformConfig.id, id);
  assert.equal(app.canSave, true);
  app.botName = "  ";
  assert.equal(app.canSave, false);
});

test("connection entry detects actual new form changes and compares onboarding edits against the saved bot", () => {
  const { app, select } = addForm();
  select("feishu_employee");
  assert.equal(app.hasUnsavedChanges, false);
  app.botName = "New employee bot";
  assert.equal(app.hasUnsavedChanges, true);
  app.botName = "";
  assert.equal(app.hasUnsavedChanges, false);
  app.selectedPlatformConfig = Object.fromEntries(Object.entries(app.selectedPlatformConfig).reverse());
  assert.equal(app.hasUnsavedChanges, false);
  app.selectedPlatformConfig.enable = false;
  assert.equal(app.hasUnsavedChanges, true);
  app.selectedPlatformConfig.enable = true;
  app.selectedAbConfId = "other-profile";
  assert.equal(app.hasUnsavedChanges, true);

  const saved = { id: "employee-1", type: "feishu_employee", name: "Saved", enable: false,
    group_targets: [], private_targets: [] };
  app.updatingMode = true;
  app.embedded = true;
  app.config_data.platform = [structuredClone(saved)];
  app.originalUpdatingPlatformId = saved.id;
  app.updatingPlatformConfig = Object.fromEntries(Object.entries(saved).reverse());
  assert.equal(app.hasUnsavedChanges, false);
  app.updatingPlatformConfig.private_targets = [{ id: "ou_person", name: "Person" }];
  assert.equal(app.hasUnsavedChanges, true);
  app.updatingPlatformConfig = structuredClone(saved);
  assert.equal(app.hasUnsavedChanges, false);
});

test("editor dirty state ignores object key order and tracks actual config and route changes", () => {
  const program = componentScript("../src/components/platform/PlatformEditor.vue");
  const dirty = program.statements.find(node => ts.isVariableStatement(node) &&
    node.declarationList.declarations.some(declaration => declaration.name.getText(program) === "isModified"));
  const original = { id: "employee-1", name: "Saved", enable: false };
  const context = vm.createContext({ computed, isEqual,
    draft: ref(Object.fromEntries(Object.entries(original).reverse())),
    initialConfigSnapshot: ref(JSON.stringify(original)),
    currentRouteSnapshot: ref("saved-routes"), initialRouteSnapshot: ref("saved-routes"),
  });
  vm.runInContext(`${dirty.getText(program)}\nglobalThis.dirty = isModified;`, context);
  assert.equal(context.dirty.value, false);
  context.draft.value.name = "Changed";
  assert.equal(context.dirty.value, true);
  context.draft.value.name = original.name;
  assert.equal(context.dirty.value, false);
  context.currentRouteSnapshot.value = "changed-routes";
  assert.equal(context.dirty.value, true);
});

for (const editing of [false, true]) {
  test(`scope validation precedes ${editing ? "updating" : "creating"} a bot and blocks a rejected scope`, async () => {
    for (const rejected of [false, true]) {
      const form = addForm({ validate: async (config) => ({ data: {
        status: rejected ? "error" : "ok", message: "This group already belongs to A",
        data: { config: canonicalConfig(config) },
      } }) });
      form.select("feishu_employee");
      form.app.botName = " 助手 B ";
      form.app.selectedPlatformConfig.group_targets = [{ id: "oc_group", name: "Group" }];
      form.app.selectedPlatformConfig.temporary = "Discard this field";
      const config = structuredClone(form.app.selectedPlatformConfig);
      if (editing) {
        form.app.updatingMode = true;
        form.app.updatingPlatformConfig = config;
        await form.app.updatePlatform();
      } else {
        await form.app.savePlatform();
      }
      const operations = form.calls.filter(([method]) => ["validate", "create", "update"].includes(method));
      assert.deepEqual(operations.map(([method]) => method), rejected
        ? ["validate"] : ["validate", editing ? "update" : "create"]);
      assert.equal(operations[0][1], "haulbot_feishu_employee/validate");
      assert.equal(operations[0][2].name, " 助手 B ");
      assert.equal(operations[0][2].id, config.id);
      assert.deepEqual(operations[0][2].group_targets, config.group_targets);
      if (!rejected) {
        const saved = operations[1].at(-1);
        assert.equal(saved.name, "助手 B");
        assert.equal(saved.temporary, undefined);
        assert.equal(saved.id, config.id);
      }
    }
  });
}

test("Lark creation uses the connected Feishu app and ignores employee names", async () => {
  for (const name of ["", "Employee name"]) {
    const form = addForm({ validate: () => { throw new Error("Unexpected employee call"); } });
    form.select("feishu_employee");
    form.app.botName = name;
    form.select("lark");
    form.app.botName = "Ignored";
    assert.equal(form.app.canSave, true);
    await form.app.savePlatform();
    const creation = form.calls.find(([method]) => method === "create");
    // No credentials are entered; the backend takes them from the connection.
    assert.deepEqual(creation[1], {
      id: "custom-lark", type: "lark", enable: false, feishu_connection: true,
      name: "identity.feishuBotDefaultName",
    });
    assert.equal(form.app.platformMetadata, form.app.metadata.platform_group.metadata);
    assert.equal(form.calls.some(([method]) => method === "validate"), false);
  }
});

test("Lark creation without a usable Feishu connection opens Connect Feishu instead", async () => {
  const form = addForm({ nativeAppReady: false });
  form.select("lark");
  await form.app.savePlatform();
  assert.equal(form.calls.some(([method]) => method === "create"), false);
  const route = form.calls.find(([method]) => method === "route");
  assert.equal(route?.[1].name, "FeishuEmployee");
});

test("new bots hide build-time hidden platform types but keep Lark", () => {
  const form = addForm();
  form.app.metadata.platform_group.metadata.platform.config_template.discord = {
    id: "discord", type: "discord",
  };
  assert.deepEqual(form.app.platformTypeItems.map((item) => item.value), [
    "feishu_employee", "lark",
  ]);
});

test("the shared validator returns other platform configurations by reference without employee calls", async () => {
  const context = withValidation({
    pluginExtensionApi: { post: () => assert.fail("Unexpected employee call") },
  });
  const config = { id: "custom-lark", type: "lark", enable: true };
  assert.equal(await context.validateBotConfig(config, "Unused"), config);
});

test("the shared validator preserves a caller's translated fallback error", async () => {
  const context = withValidation({
    pluginExtensionApi: { post: async () => ({ data: { status: "error" } }) },
  });
  await assert.rejects(
    context.validateBotConfig({ type: "feishu_employee" }, "机器人配置验证失败"),
    (error) => error.message === "机器人配置验证失败",
  );
});

test("the main editor allows changes to existing unnamed integrations", () => {
  const program = componentScript("../src/components/platform/PlatformEditor.vue");
  const canSave = program.statements.find((node) => ts.isVariableStatement(node) &&
    node.declarationList.declarations.some((declaration) => declaration.name.getText(program) === "canSave"));
  const context = vm.createContext({
    computed, isModified: { value: true }, loading: { value: false }, saving: { value: false },
    platformAvailable: { value: true }, hasInvalidAdvancedRoute: { value: false },
    draft: { value: { id: "custom-lark", type: "lark", name: "" } },
  });
  vm.runInContext(`${canSave.getText(program)}\nglobalThis.canSave = canSave;`, context);
  assert.equal(context.canSave.value, true);
});

test("the main editor refuses a rejected employee scope before saving routes or configuration", async () => {
  const program = componentScript("../src/components/platform/PlatformEditor.vue");
  const save = program.statements.find((node) =>
    ts.isFunctionDeclaration(node) && node.name?.text === "save").getText(program);
  const errors = [];
  const context = withValidation({
    canSave: { value: true }, saving: { value: false },
    draft: { value: { id: "employee-1", type: "feishu_employee", name: "B" } },
    pluginExtensionApi: { post: async () => ({ data: { status: "error", message: "Overlapping group" } }) },
    botApi: { update: () => assert.fail("A rejected scope must not be saved") },
    showError: (error) => errors.push(error.message),
    tm: (key) => key,
  });
  vm.runInContext(`${save}\nglobalThis.save = save;`, context);
  await context.save();
  assert.deepEqual(errors, ["Overlapping group"]);
  assert.equal(context.saving.value, false);
});

test("a successful editor rename saves canonical configuration under the original ID", async () => {
  const program = componentScript("../src/components/platform/PlatformEditor.vue");
  const save = program.statements.find((node) =>
    ts.isFunctionDeclaration(node) && node.name?.text === "save").getText(program);
  const bot = { id: "employee-1", type: "feishu_employee", name: " B ", enable: true,
    group_targets: [{ id: "oc_group", name: "Group" }], private_targets: [], temporary: true };
  const snapshot = JSON.stringify({ simpleBindings: [] });
  const calls = [];
  const context = withValidation({
    canSave: { value: true }, saving: { value: false }, draft: { value: bot },
    originalPlatformId: { value: bot.id },
    initialRouteSnapshot: { value: snapshot }, currentRouteSnapshot: { value: snapshot },
    initialConfigSnapshot: { value: "" }, boundSessionSet: { value: new Set() },
    routesReady: { value: false },
    pluginExtensionApi: { post: async (_path, config) => ({ data: {
      status: "ok", data: { config: canonicalConfig(config) },
    } }) },
    botApi: { update: async (id, config) => {
      calls.push([id, config]);
      return { data: { status: "ok" } };
    } },
    showError: (error) => assert.fail(error.message), showSuccess: () => {}, emit: () => {},
    tm: (key) => key,
  });
  vm.runInContext(`${save}\nglobalThis.save = save;`, context);
  await context.save();
  assert.equal(calls[0][0], "employee-1");
  assert.equal(calls[0][1].name, "B");
  assert.equal(calls[0][1].temporary, undefined);
  assert.deepEqual(calls[0][1].group_targets, bot.group_targets);
  assert.equal(context.draft.value.id, "employee-1");
  assert.equal(context.initialRouteSnapshot.value, snapshot);
});

test("saving a Connect Feishu bot keeps its hidden connection settings", async () => {
  const program = componentScript("../src/components/platform/PlatformEditor.vue");
  const save = program.statements.find((node) =>
    ts.isFunctionDeclaration(node) && node.name?.text === "save").getText(program);
  const bot = { id: "飞书机器人", type: "lark", name: "飞书机器人", enable: false, feishu_connection: true,
    app_id: "cli_x", app_secret: "", domain: "https://open.feishu.cn", lark_connection_mode: "socket" };
  const snapshot = JSON.stringify({ simpleBindings: [] });
  const calls = [];
  const context = withValidation({
    canSave: { value: true }, saving: { value: false }, draft: { value: { ...bot } },
    originalPlatformId: { value: bot.id },
    initialRouteSnapshot: { value: snapshot }, currentRouteSnapshot: { value: snapshot },
    initialConfigSnapshot: { value: "" }, boundSessionSet: { value: new Set() },
    routesReady: { value: false },
    pluginExtensionApi: { post: async () => assert.fail("only employees are validated by the plugin") },
    botApi: { update: async (id, config) => {
      calls.push([id, config]);
      return { data: { status: "ok" } };
    } },
    showError: (error) => assert.fail(error.message), showSuccess: () => {}, emit: () => {},
    tm: (key) => key,
  });
  vm.runInContext(`${save}\nglobalThis.save = save;`, context);
  await context.save();
  for (const key of ["app_id", "domain", "lark_connection_mode", "feishu_connection"])
    assert.equal(calls[0][1][key], bot[key], key);
});

test("onboarding validates its independent existing-bot save and uses the canonical response", async () => {
  const program = componentScript("../src/components/onboarding/OnboardingPlatform.vue");
  const save = program.statements.find((node) =>
    ts.isFunctionDeclaration(node) && node.name?.text === "save").getText(program);
  for (const rejected of [false, true]) {
    const calls = [];
    const bot = { id: "employee-1", type: "feishu_employee", name: " B ", enable: true,
      group_targets: [], private_targets: [{ id: "ou_person", name: "Person" }] };
    const context = withValidation({
      canSave: { value: true }, saving: { value: false }, platformError: { value: "" },
      props: { disabled: false }, loading: { value: false }, platformReady: { value: true },
      configuredPlatforms: { value: [{ ...bot, name: "A" }] },
      platformDraft: { value: bot }, selectedPlatformId: { value: bot.id },
      pluginExtensionApi: { post: async (_path, config) => {
        calls.push(["validate"]);
        return { data: { status: rejected ? "error" : "ok", message: "Overlapping private chat",
          data: { config: canonicalConfig(config) } } };
      } },
      botApi: { update: async (id, config) => {
        calls.push(["update", id, config]);
        return { data: { status: "ok" } };
      } },
      loadPlatforms: async () => {}, tm: (key) => key,
    });
    vm.runInContext(ts.transpile(`${save}\nglobalThis.save = save;`), context);
    await context.save();
    assert.deepEqual(calls.map(([method]) => method), rejected ? ["validate"] : ["validate", "update"]);
    if (!rejected) {
      assert.equal(calls[1][1], "employee-1");
      assert.equal(calls[1][2].name, "B");
    }
    assert.equal(context.saving.value, false);
  }
});

test("saving an employee default profile preserves hidden advanced rules and other bots' routes", async () => {
  const program = componentScript("../src/components/platform/PlatformEditor.vue");
  const functions = new Set(["save", "parseUmo", "hasGlob", "isExactSessionPattern", "rewritePatternPlatform"]);
  const script = program.statements.filter((node) =>
    ts.isFunctionDeclaration(node) && functions.has(node.name?.text))
    .map((node) => node.getText(program)).join("\n");
  const bot = { id: "employee-1", type: "feishu_employee", name: "Bot", enable: true,
    group_targets: [], private_targets: [] };
  const advanced = [{ pattern: "employee-1:GroupMessage:oc_*", configId: "group-profile" }];
  const routes = { simpleBindings: [], advancedRoutes: advanced };
  const replacements = [];
  const context = withValidation({
    canSave: { value: true }, saving: { value: false }, draft: { value: bot },
    originalPlatformId: { value: bot.id }, initialConfigSnapshot: { value: "" },
    initialRouteSnapshot: { value: JSON.stringify({ ...routes, fallbackConfigId: "system" }) },
    currentRouteSnapshot: { value: JSON.stringify({ ...routes, fallbackConfigId: "new-profile" }) },
    routesReady: { value: true }, boundSessionSet: { value: new Set() },
    simpleBindings: { value: [] }, savedSessionBindings: { value: {} },
    advancedRoutes: { value: advanced }, fallbackConfigId: { value: "new-profile" },
    SYSTEM_DEFAULT_CONFIG: "system",
    fullRoutingTable: { value: { "employee-1:GroupMessage:oc_*": "group-profile", "other:*:*": "other-profile" } },
    pluginExtensionApi: { post: async (_path, config) => ({ data: {
      status: "ok", data: { config: canonicalConfig(config) },
    } }) },
    botApi: { update: async (id) => {
      assert.equal(id, bot.id);
      return { data: { status: "ok" } };
    } },
    configRouteApi: { replace: async (request) => {
      replacements.push(JSON.parse(JSON.stringify(request)));
      return { data: { status: "ok" } };
    } },
    showError: (error) => assert.fail(error.message), showSuccess: () => {}, emit: () => {},
    tm: (key) => key,
  });
  vm.runInContext(`${script}\nglobalThis.save = save;`, context);
  await context.save();
  assert.deepEqual(replacements, [{ routing: {
    "employee-1:GroupMessage:oc_*": "group-profile",
    "employee-1:*:*": "new-profile",
    "other:*:*": "other-profile",
  } }]);
});

test("a second Feishu bot from the same connection is refused before saving", async () => {
  const form = addForm();
  form.app.config_data = { platform: [{ id: "lark", type: "lark", feishu_connection: true }] };
  form.select("lark");
  assert.equal(form.app.feishuConnectionBotExists, true);
  assert.equal(form.app.canSave, false);
  form.select("feishu_employee");
  form.app.botName = "助手";
  assert.equal(form.app.canSave, true);
});
