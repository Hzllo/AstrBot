import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, createSSRApp } from 'vue';
import { parse } from 'vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';

const stateSource = readFileSync(new URL('../src/components/overview/virtualPersonState.ts', import.meta.url), 'utf8')
  .replace('import.meta.env.VITE_HAULBOT_VIRTUAL_PERSON_COLLECTION_RANGE', JSON.stringify(process.env.VITE_HAULBOT_VIRTUAL_PERSON_COLLECTION_RANGE || '3m'));
const stateScope = { exports: {}, require: createRequire(import.meta.url), URL };
vm.runInNewContext(ts.transpileModule(stateSource, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, stateScope);

function component(name, props, bindings, locale, components = {}) {
  const { descriptor } = parse(readFileSync(new URL(`../src/components/overview/${name}.vue`, import.meta.url), 'utf8'));
  const program = ts.createSourceFile('component.ts', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const script = ts.transpileModule(program.statements
    .filter(statement => !ts.isImportDeclaration(statement))
    .map(statement => statement.getText(program)).join('\n') + `\nglobalThis.binding = { ${bindings} };`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const messages = JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}/features/welcome.json`, import.meta.url), 'utf8')).virtualPerson;
  const context = vm.createContext({
    computed,
    defineProps: () => props,
    useModuleI18n: () => ({ tm(key, params = {}) {
      const message = key.replace(/^virtualPerson\./, '').split('.').reduce((value, part) => value[part], messages);
      return Object.entries(params).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, value), message);
    } }),
    virtualPersonEvidenceUrl: stateScope.exports.virtualPersonEvidenceUrl,
  });
  vm.runInContext(script, context);
  return { template: descriptor.template.content, components, setup: () => ({ props, ...context.binding }) };
}

const evidence = [
  { source_id: 'messages:1', title: 'Appointment policy', url: 'https://example.com/policy' },
  { source_id: 'messages:2', title: '<unsafe source>', url: 'javascript:alert(1)' },
];

test('curated business content is escaped and provenance never makes executable links', async () => {
  const claim = { source_ids: ['messages:1', 'messages:2'], as_of: '2026-12-03', status: 'historical' };
  const meta = component('VirtualPersonEvidenceMeta', { claim, evidence }, 'calendarDate, sourceTitle, sourceUrl, t', 'en-US');
  const draft = {
    knowledge: [{ id: 'topic-1', title: 'Appointment policy', category: '<script>example()</script>', scope: 'Operations', sections: [
      { ...claim, heading: 'History of changes', text: '<img src=x onerror=alert(1)>\nBook before 16:00.' },
      { ...claim, heading: 'History of changes', text: 'Second dated change.' },
    ] }],
    categories: ['<script>example()</script>'],
    profile: [],
    evidence,
  };
  const review = component('VirtualPersonCuration', { draft }, 't', 'en-US', { VirtualPersonEvidenceMeta: meta });
  const html = await renderToString(createSSRApp(review));
  assert.match(html, /Appointment policy/);
  assert.match(html, /1 topics, 1 categories/);
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.match(html, /&lt;script&gt;example\(\)&lt;\/script&gt;/);
  // Points under the same heading show that heading once.
  assert.equal(html.match(/History of changes/g).length, 1);
  assert.match(html, /href="https:\/\/example.com\/policy"[^>]*rel="noopener noreferrer"/);
  assert.match(html, /&lt;unsafe source&gt;/);
  assert.doesNotMatch(html, /<img|<script|href="javascript:/);
});

test('calendar provenance keeps the same day across timezones and locale switches', async () => {
  const previousTimezone = process.env.TZ;
  try {
    for (const timezone of ['America/Los_Angeles', 'Asia/Shanghai']) {
      process.env.TZ = timezone;
      for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
        const claim = { source_ids: ['messages:1'], as_of: '2026-12-03', status: 'uncertain' };
        const meta = component('VirtualPersonEvidenceMeta', { claim, evidence }, 'calendarDate, sourceTitle, sourceUrl, t', locale);
        const html = await renderToString(createSSRApp(meta));
        assert.match(html, /<time datetime="2026-12-03">2026-12-03<\/time>/);
        assert.doesNotMatch(html, /2026-12-02|virtualPerson\.|undefined/);
      }
    }
  } finally {
    if (previousTimezone === undefined) delete process.env.TZ;
    else process.env.TZ = previousTimezone;
  }
});
