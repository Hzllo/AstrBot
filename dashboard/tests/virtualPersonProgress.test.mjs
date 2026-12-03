import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";
import { computed, createSSRApp } from "vue";
import { parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";

const { descriptor } = parse(readFileSync(new URL(
  "../src/components/overview/VirtualPersonProgress.vue", import.meta.url,
), "utf8"));
const program = ts.createSourceFile("progress.ts", descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
const script = ts.transpileModule(program.statements
  .filter(statement => !ts.isImportDeclaration(statement))
  .map(statement => statement.getText(program)).join("\n") + "\nglobalThis.binding = { countText };", {
  compilerOptions: { target: ts.ScriptTarget.ES2022 },
}).outputText;

async function render(progress, locale = "zh-CN") {
  const messages = JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}/features/welcome.json`, import.meta.url), "utf8")).virtualPerson;
  const props = { label: messages.progressStages.analysis, unit: "batches", progress };
  const context = vm.createContext({
    computed,
    defineProps: () => props,
    useI18n: () => ({ locale: { value: locale } }),
    useModuleI18n: () => ({ tm(key, params = {}) {
      const message = key.replace(/^virtualPerson\./, "").split(".").reduce((value, part) => value[part], messages);
      return Object.entries(params).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, value), message);
    } }),
  });
  vm.runInContext(script, context);
  return renderToString(createSSRApp({
    template: descriptor.template.content,
    setup: () => ({ ...props, props, ...context.binding }),
  }));
}

test("known phase totals show the actual count with a labelled native progress element", async () => {
  const html = await render({ completed: 45, failed: 0, total: 100 });
  assert.match(html, /已完成 45 \/ 100 批/);
  assert.match(html, /<progress[^>]*aria-label="分批归纳"[^>]*value="45"[^>]*max="100"/);
  assert.doesNotMatch(html, /45%|100%/);
});

test("retained checkpoints with unknown totals show completed work without inventing a percentage", async () => {
  const html = await render({ completed: 45, failed: 0, total: null });
  assert.match(html, /已完成 45 批 · 失败 0，总数待计算/);
  assert.doesNotMatch(html, /<progress|NaN|Infinity|%/);
});

test("a known empty phase shows zero counts without an invalid max-zero progress element", async () => {
  const html = await render({ completed: 0, failed: 0, total: 0 });
  assert.match(html, /已完成 0 \/ 0 批/);
  assert.doesNotMatch(html, /<progress|NaN|Infinity/);
});

test("phase count labels are localized while the original task counts stay unchanged", async () => {
  const progress = { completed: 1234, failed: 0, total: null };
  for (const locale of ["zh-CN", "en-US", "ja-JP", "ru-RU"]) {
    const html = await render(progress, locale);
    assert.ok(html.includes((1234).toLocaleString(locale)));
    assert.doesNotMatch(html, /virtualPerson\.|undefined|<progress|%/);
  }
  assert.deepEqual(progress, { completed: 1234, failed: 0, total: null });
});

test("failed batches remain visible and are included in the progress text alternative", async () => {
  const html = await render({ completed: 54, failed: 1, total: 331 });
  assert.match(html, /失败 1/);
  assert.match(html, /aria-valuetext="[^"]*54[^"]*331[^"]*1/);
  assert.match(html, /value="54"[^>]*max="331"/);
  assert.doesNotMatch(html, /已完成 331|100%/);
});
