import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, createSSRApp, h, ref } from "vue";
import { parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

const { descriptor } = parse(
  readFileSync(
    new URL("../src/components/shared/ExtensionCard.vue", import.meta.url),
    "utf8",
  ),
);
const program = ts.createSourceFile(
  "card.ts",
  descriptor.scriptSetup.content,
  ts.ScriptTarget.Latest,
  true,
);
const statements = program.statements.filter(
  (statement) => !ts.isImportDeclaration(statement),
);
const names = statements
  .filter(ts.isVariableStatement)
  .flatMap((statement) => statement.declarationList.declarations)
  .filter((declaration) => ts.isIdentifier(declaration.name))
  .map((declaration) => declaration.name.text);
const script = ts.transpile(
  statements.map((statement) => statement.getText(program)).join("\n") +
    `\nglobalThis.binding = { ${names.join(",")}, tm };`,
  { target: ts.ScriptTarget.ES2022 },
);

function card(reserved) {
  const events = [];
  const props = {
    extension: {
      name: "arbitrary_plugin",
      reserved,
      activated: true,
      repo: "https://github.com/example/plugin",
    },
    marketMode: false,
    isPinned: false,
    highlight: false,
  };
  const context = vm.createContext({
    ref,
    computed,
    watch() {},
    useAttrs: () => ({}),
    defineProps: () => props,
    defineEmits:
      () =>
      (...event) =>
        events.push(event[0]),
    useModuleI18n: () => ({ tm: (key) => key }),
    usePluginI18n: () => ({
      pluginName: (plugin) => plugin.name,
      pluginDesc: () => "Plugin description",
    }),
    defaultPluginIcon: "/icon.png",
  });
  vm.runInContext(script, context);
  const binding = context.binding;
  const app = createSSRApp({
    template: descriptor.template.content,
    setup: () => ({
      ...props,
      ...binding,
      useCustomizerStore: () => ({ uiTheme: "PurpleTheme" }),
    }),
  });
  app.config.globalProperties.$vuetify = { display: { xs: false } };
  app.config.compilerOptions.isCustomElement = (tag) =>
    (tag.startsWith("v-") && tag !== "v-tooltip") ||
    tag === "PluginPlatformChip";
  const slots = {
    setup:
      (_, { slots }) =>
      () =>
        h("div", [slots.activator?.({ props: {} }), slots.default?.()]),
  };
  app.component("VTooltip", slots);
  app.component("StyledMenu", slots);
  app.component("UninstallConfirmDialog", { render: () => null });
  return { app, binding, events };
}

test("built-in cards show enabled status and omit destructive or unsupported actions", async () => {
  const { app, binding, events } = card(true);
  const html = await renderToString(app);
  assert.match(html, /status.enabled/);
  for (const action of ["uninstallPlugin", "reinstall", "changeSource"])
    assert.doesNotMatch(html, new RegExp(`card.actions.${action}`));
  assert.doesNotMatch(html, /<v-switch/);
  assert.match(html, /buttons.viewInfo/);
  binding.toggleActivation();
  binding.updateExtension();
  binding.changePluginSource();
  await binding.uninstallExtension();
  binding.handleUninstallConfirm({ deleteConfig: true, deleteData: true });
  assert.equal(binding.showUninstallDialog.value, false);
  assert.deepEqual(events, []);
});

test("external cards keep activation, reinstall, source and delete actions", async () => {
  const { app, binding, events } = card(false);
  const html = await renderToString(app);
  for (const action of ["uninstallPlugin", "reinstall", "changeSource"])
    assert.match(html, new RegExp(`card.actions.${action}`));
  assert.match(html, /<v-switch/);
  binding.toggleActivation();
  binding.updateExtension();
  binding.changePluginSource();
  await binding.uninstallExtension();
  assert.equal(binding.showUninstallDialog.value, true);
  binding.handleUninstallConfirm({ deleteConfig: false, deleteData: false });
  assert.deepEqual(events, [
    "toggle-activation",
    "update",
    "change-source",
    "uninstall",
  ]);
});
