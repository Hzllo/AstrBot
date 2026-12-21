import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { compileStyle, parse } from 'vue/compiler-sfc';

const { descriptor } = parse(readFileSync(new URL('../src/components/platform/PlatformEditor.vue', import.meta.url), 'utf8'));
const compiled = compileStyle({ source: descriptor.styles[0].content, id: 'platform-layout', scoped: true });
const rules = [];
compiled.rawResult.root.walkRules(rule => rules.push(rule));
const value = (rule, property) => rule.nodes.find(node => node.prop === property)?.value;
const selects = (rule, selector) => rule.selector.split(',').some(part => part.trim() === `${selector}[data-v-platform-layout]`);
const base = selector => rules.find(rule => rule.parent.type === 'root' && selects(rule, selector));

test('session configuration responds to editor space, retaining horizontal layouts only in wide editors', () => {
  assert.deepEqual(compiled.errors, []);
  assert.equal(value(base('.bot-editor'), 'container'), 'platform-editor / inline-size');
  assert.equal(value(base('.bot-editor'), 'min-width'), '0');
  const compact = rules.find(rule => selects(rule, '.route-default-card') && rule.parent.type === 'atrule');
  assert.equal(compact.parent.name, 'container');
  assert.equal(compact.parent.params, 'platform-editor (max-width: 600px)');
  assert.equal(value(compact, 'flex-direction'), 'column');
  assert.equal(value(compact, 'align-items'), 'stretch');
  const query = compact.parent;
  const compactRule = selector => rules.find(rule => rule.parent === query && selects(rule, selector));
  assert.equal(value(compactRule('.route-default-card__select'), 'min-width'), '0');
  assert.equal(value(compactRule('.route-default-card__select'), 'flex-basis'), 'auto');
  for (const selector of ['.route-builder__controls', '.route-binding', '.route-pattern']) {
    const singleColumn = compactRule(selector);
    assert.equal(value(singleColumn, 'grid-template-columns'), 'minmax(0, 1fr)');
    assert.ok(value(base(selector), 'grid-template-columns').includes(' auto'));
    assert.ok(!rules.some(rule => rule.parent.name === 'media' && selects(rule, selector)),
      'a viewport breakpoint must not override the editor-width decision');
  }
  assert.equal(value(compactRule('.route-binding__arrow'), 'display'), 'none');
  assert.equal(value(base('.route-default-card__select'), 'flex'), '0 1 280px');
  assert.equal(value(base('.route-default-card__select'), 'min-width'), '220px');
});
