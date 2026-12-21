import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { createPinia, defineStore } from 'pinia';
import { createSSRApp, effectScope, markRaw, nextTick, reactive, ref, watch } from 'vue';
import { parse } from 'vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';

const source = path => readFileSync(new URL(`../src/${path}`, import.meta.url), 'utf8');
const descriptor = path => parse(source(path)).descriptor;
const chat = descriptor('components/chat/Chat.vue');
const workbench = descriptor('components/chat/ChatWorkbench.vue');
const program = code => ts.createSourceFile('unit.ts', code, ts.ScriptTarget.Latest, true);
const run = (code, context) => vm.runInContext(ts.transpile(code, {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
}), context);
function find(node, predicate) {
  if (predicate(node)) return node;
  for (const child of node.children || []) {
    const match = find(child, predicate);
    if (match) return match;
  }
}
const binding = (node, name) => node.props.find(prop => prop.name === 'bind' && prop.arg?.content === name)?.exp.content;

test('overlay state follows open, expand, restore, viewport and teardown for either chat host', async t => {
  const ast = program(workbench.scriptSetup.content);
  const notifications = ast.statements.filter(node => ts.isExpressionStatement(node) &&
    node.getText(ast).includes('emit("overlay-change"'));
  assert.equal(notifications.length, 2, 'watch changes and clear on teardown');
  const parent = find(chat.template.ast, node => node.tag === 'ChatWorkbench');
  const handler = parent.props.find(prop => prop.name === 'on' && prop.arg?.content === 'overlay-change').exp.content;
  const storeContext = vm.createContext({ defineStore, exports: {} });
  run(program(source('stores/chatHeader.ts')).statements.filter(node => !ts.isImportDeclaration(node))
    .map(node => node.getText()).join('\n'), storeContext);
  for (const chatboxMode of [false, true]) {
    const chatHeader = storeContext.exports.useChatHeaderStore(createPinia());
    const props = reactive({ open: false, active: true, chatboxMode });
    const expanded = ref(false), smAndDown = ref(false);
    const scope = effectScope();
    t.after(() => scope.stop());
    let unmount;
    const context = vm.createContext({ props, expanded, smAndDown, watch,
      onBeforeUnmount: callback => { unmount = callback; },
      emit(name, overlay) {
        assert.equal(name, 'overlay-change');
        run(handler, vm.createContext({ chatHeader, $event: overlay }));
      },
    });
    scope.run(() => run(notifications.map(node => node.getText(ast)).join('\n'), context));
    for (const [open, wideExpanded, mobile, expected] of [
      [false, false, false, false], [true, false, false, false],
      [true, false, true, true], [true, true, true, true],
      [false, true, true, false], [true, true, false, true],
      [true, false, false, false], [true, false, true, true],
      [true, false, false, false], [false, false, true, false],
      [true, false, true, true],
    ]) {
      props.open = open; expanded.value = wideExpanded; smAndDown.value = mobile;
      await nextTick();
      assert.equal(chatHeader.workbenchOverlay, expected);
    }
    const chatAst = program(chat.scriptSetup.content);
    const activeWatcher = chatAst.statements.find(node => ts.isExpressionStatement(node) &&
      ts.isCallExpression(node.expression) && node.expression.expression.getText(chatAst) === 'watch' &&
      node.expression.arguments[0].getText(chatAst).includes('props.active'));
    scope.run(() => run(activeWatcher.getText(chatAst), vm.createContext({ props, chatHeader, watch,
      headerContext: { SET_COMPONENT() {} }, markRaw, ChatToolbarContext: {},
    })));
    props.active = false;
    await nextTick();
    assert.equal(chatHeader.workbenchOverlay, false, 'leaving a resident Chat restores the outer sidebar');
    chatHeader.workbenchOverlay = true;
    unmount();
    assert.equal(chatHeader.workbenchOverlay, false);
    chatHeader.workbenchOverlay = true;
    chatHeader.CLEAR_CONTEXT();
    assert.equal(chatHeader.workbenchOverlay, false);
    scope.stop();
  }
});

test('only covered chat, drawer and resize controls become inert; visible split content stays usable', async () => {
  const main = find(chat.template.ast, node => node.tag === 'main');
  const drawer = find(chat.template.ast, node => node.tag === 'v-navigation-drawer');
  const resize = find(chat.template.ast, node => node.props?.some(prop => prop.value?.content === 'chat-sidebar-resize-handle'));
  const outerDrawer = find(descriptor('layouts/full/vertical-sidebar/VerticalSidebar.vue').template.ast,
    node => node.tag === 'v-navigation-drawer');
  assert.equal(find(main, node => node.tag === 'ChatWorkbench'), undefined, 'the live workbench must stay outside inert content');
  for (const node of [main, drawer, resize, outerDrawer]) {
    const expression = binding(node, 'inert');
    assert.ok(expression);
    for (const overlay of [false, true, false]) {
      const html = await renderToString(createSSRApp({
        template: `<section :inert="${expression}"><button>Background control</button></section>`,
        setup: () => ({ isMobile: false, mobileDrawer: { open: true }, workbenchVisible: true,
          isChatNavigation: true, chatHeader: { workbenchOverlay: overlay } }),
      }));
      assert.equal(/\sinert(?:[ =>])/.test(html), overlay);
      assert.ok(html.includes('Background control'));
    }
  }
});
