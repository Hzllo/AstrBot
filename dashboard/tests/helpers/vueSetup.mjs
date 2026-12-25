import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, createSSRApp, h, ref } from 'vue';
import { compileTemplate, parse } from 'vue/compiler-sfc';
import { renderToString } from 'vue/server-renderer';

export function vueSetup(path, globals = {}, locale = 'zh-CN') {
  const { descriptor } = parse(readFileSync(new URL(`../../src/${path}`, import.meta.url), 'utf8'));
  const program = ts.createSourceFile(path, descriptor.scriptSetup.content, ts.ScriptTarget.Latest, true);
  const names = [];
  function bindingNames(name) {
    if (ts.isIdentifier(name)) names.push(name.text);
    else for (const element of name.elements) if (ts.isBindingElement(element)) bindingNames(element.name);
  }
  for (const statement of program.statements) {
    if (ts.isVariableStatement(statement)) for (const declaration of statement.declarationList.declarations) bindingNames(declaration.name);
    if (ts.isFunctionDeclaration(statement)) names.push(statement.name.text);
  }
  const messages = JSON.parse(readFileSync(new URL(`../../src/i18n/locales/${locale}/features/welcome.json`, import.meta.url), 'utf8'));
  const raw = key => key.split('.').reduce((value, part) => value?.[part], messages);
  const mounted = [];
  const context = vm.createContext({
    computed, ref,
    onMounted: hook => mounted.push(hook), onUnmounted() {}, watch() {}, defineExpose() {}, defineProps: () => ({}),
    useI18n: () => ({ locale: ref(locale) }),
    useModuleI18n: () => ({ getRaw: raw, tm(key, params = {}) {
      const message = raw(key);
      if (typeof message !== 'string') throw new Error(`Missing translation: ${locale}:${key}`);
      return Object.entries(params).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, value), message);
    } }),
    ...globals,
  });
  const source = program.statements.filter(statement => !ts.isImportDeclaration(statement))
    .map(statement => statement.getText(program)).join('\n');
  vm.runInContext(ts.transpileModule(`${source}\nglobalThis.binding = { ${names.join(', ')} };`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText, context);
  return { binding: { ...globals, ...context.binding }, template: descriptor.template.content, mounted, messages };
}

export function renderUi(component) {
  const surface = tag => ({ setup: (_, { attrs, slots }) => () => h(tag, attrs, slots.default?.()) });
  const components = Object.fromEntries(['VAlert', 'VAvatar', 'VCard', 'VCardText', 'VCardActions', 'VSpacer', 'VCheckbox', 'VTextarea',
    'ArrowUpRight', 'MessageCircleQuestion', 'ShieldCheck', 'Paperclip', 'Star', 'X',
    'VirtualPersonProgress', 'VirtualPersonCuration', 'VirtualPersonEvidenceMeta', 'OverviewStatus', 'OverviewSystemStats',
    'TmsAccountCard', 'TmsProviderNotice', 'MemoryNotice', 'VirtualPersonCard', 'AddNewPlatform'].map(name => [name, surface('div')]));
  Object.assign(components, {
    VIcon: surface('i'), VChip: surface('span'), VProgressCircular: surface('span'), VCardTitle: surface('h2'), VForm: surface('form'),
    VDialog: { props: ['modelValue'], setup: (props, { slots }) => () => [slots.activator?.({ props: { 'aria-haspopup': 'dialog' } }), props.modelValue ? h('div', { role: 'dialog' }, slots.default?.()) : null] },
    VBtn: { props: ['to', 'disabled', 'loading'], setup: (props, { attrs, slots }) => () => h(props.to ? 'a' : 'button', {
      ...attrs, href: props.to, disabled: Boolean(props.disabled || props.loading),
    }, slots.default?.()) },
    VSelect: { props: ['label', 'items', 'modelValue', 'disabled'], setup: (props, { attrs }) => () => h('select', {
      ...attrs, 'aria-label': props.label ?? attrs['aria-label'], disabled: props.disabled,
    }, props.items.map(item => h('option', { value: item.value, selected: item.value === props.modelValue }, item.title))) },
    RouterLink: { props: ['to'], setup: (props, { slots }) => () => h('a', { href: props.to }, slots.default?.()) },
  });
  const compiled = compileTemplate({ source: component.template, filename: 'Unit.vue', id: 'unit-test', ssr: true, ssrCssVars: [],
    compilerOptions: { expressionPlugins: ['typescript'] } });
  if (compiled.errors.length) throw compiled.errors[0];
  const scope = { exports: {}, require: createRequire(import.meta.url) };
  vm.runInNewContext(ts.transpileModule(compiled.code, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText, scope);
  return renderToString(createSSRApp({ ssrRender: scope.exports.ssrRender, components, setup: () => component.binding }));
}
