import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { createSSRApp, h, nextTick, ref, watch } from 'vue';
import { parse } from 'vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';

test('confirmation labels reset between uses and dismissal keeps the form', async () => {
  const { descriptor } = parse(readFileSync(new URL('../src/components/ConfirmDialog.vue', import.meta.url), 'utf8'));
  const program = ts.createSourceFile('confirm.js', descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const script = program.statements.filter(node => !ts.isImportDeclaration(node))
    .map(node => node.getText(program)).join('\n');
  const stops = [];
  const context = vm.createContext({ ref, watch: (...args) => { const stop = watch(...args); stops.push(stop); },
    useI18n: () => ({ t: key => key }), defineExpose() {} });
  vm.runInContext(`${script}\nglobalThis.dialog = { isOpen, title, message, cancelText, confirmText, open, handleCancel, handleConfirm };`, context);
  const dialog = context.dialog;
  const pending = dialog.open({ title: 'Leave?', message: 'Discard unsaved changes?',
    cancelText: 'Keep editing', confirmText: 'Discard and connect' });
  const view = createSSRApp({ template: descriptor.template.content,
    components: { VDialog: { setup: (_, { slots }) => () => h('div', slots.default?.()) } },
    setup: () => ({ ...dialog, t: key => key }) });
  view.config.compilerOptions.isCustomElement = tag => tag.startsWith('v-') && tag !== 'v-dialog';
  const html = await renderToString(view);
  assert.ok(html.includes('Keep editing'));
  assert.ok(html.includes('Discard and connect'));
  dialog.handleCancel();
  assert.equal(await pending, false);
  await nextTick();
  const next = dialog.open({ message: 'Another action' });
  assert.equal(dialog.cancelText.value, '');
  assert.equal(dialog.confirmText.value, '');
  dialog.handleConfirm();
  assert.equal(await next, true);
  await nextTick();
  const dismissed = dialog.open({ message: 'Leave?' });
  await nextTick();
  dialog.isOpen.value = false;
  assert.equal(await dismissed, false);
  stops.forEach(stop => stop());
});
