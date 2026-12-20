import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, ref } from 'vue';
import { parse } from 'vue/compiler-sfc';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const locales = ['zh-CN', 'en-US', 'ja-JP', 'ru-RU'];
function translator(locale, module) {
  const messages = JSON.parse(read(`../src/i18n/locales/${locale}/features/${module}.json`).replace(/^\uFEFF/, ''));
  return (key, params = {}) => Object.entries(params).reduce((text, [name, value]) =>
    text.replaceAll(`{${name}}`, String(value)), key.split('.').reduce((value, part) => value[part], messages));
}

function templateNode(path, tag) {
  const visit = node => node.tag === tag ? node : (node.children || []).map(visit).find(Boolean);
  const node = visit(parse(read(path)).descriptor.template.ast);
  assert.ok(node, `missing ${tag}`);
  return node;
}
const bound = (node, name) => node.props.find(prop => prop.type === 7 && prop.name === 'bind' && prop.arg?.content === name).exp.content;

function scriptDeclaration(path, name) {
  const descriptor = parse(read(path)).descriptor;
  const program = ts.createSourceFile(path, (descriptor.scriptSetup || descriptor.script).content, ts.ScriptTarget.Latest, true);
  let result;
  const visit = node => {
    if ((ts.isVariableDeclaration(node) || ts.isFunctionDeclaration(node)) && node.name?.getText(program) === name) result = node;
    ts.forEachChild(node, visit);
  };
  visit(program);
  assert.ok(result, `missing ${name}`);
  return ts.isVariableDeclaration(result) ? result.initializer.getText(program) : result.getText(program);
}

test('knowledge-base model labels use actual dimensions in every locale without changing provider IDs', () => {
  const expression = bound(templateNode('../src/views/knowledge-base/KBList.vue', 'v-select'), 'item-title');
  for (const locale of locales) {
    const label = vm.runInNewContext(`(${expression})`, { t: translator(locale, 'knowledge-base/index') });
    for (const dimensions of [256, 1024]) {
      const provider = { id: 'haulbot_local_embedding', embedding_dimensions: dimensions };
      assert.match(label(provider), new RegExp(String(dimensions)));
      assert.equal(provider.id, 'haulbot_local_embedding');
    }
    assert.match(label({ id: 'haulbot_local_embedding' }), /—/);
    assert.equal(label({ id: 'remote', embedding_model: 'configured-model' }), 'configured-model');
  }
});

test('the clarified daily Token card still reads tokens independently of call counts', () => {
  const expression = scriptDeclaration('../src/views/stats/StatsPage.vue', 'overviewCards');
  for (const locale of locales) {
    const providerStats = ref({ today_total_tokens: 12345, today_total_calls: 9 });
    const cards = vm.runInNewContext(expression, {
      computed, ref, providerStats, baseStats: ref({}), uptimeLabel: ref('—'),
      formatNumber: String, formatCompactNumber: Number, formatMemory: String,
      t: translator(locale, 'stats'),
    });
    assert.equal(cards.value[2].value, 12345);
    providerStats.value.today_total_calls = 300;
    assert.equal(cards.value[2].value, 12345);
    providerStats.value.today_total_tokens = 67890;
    assert.equal(cards.value[2].value, 67890);
  }
});

test('red conversation deletion still requires confirmation and retains server rejection handling', async () => {
  const source = scriptDeclaration('../src/views/conversation/ConversationWorkspacePage.vue', 'deleteSelected');
  for (const decision of [false, true, 'rejected']) {
    const requests = [], confirmations = [], notices = [];
    const item = { user_id: 'original-user', cid: 'original-conversation' };
    const context = vm.createContext({
      selectedItems: ref([item]), selectedByKey: ref({ selected: item }), actionLoading: ref(false),
      conversations: ref([item]), page: ref(1), activeConversation: ref(null),
      conversationKey: item => `${item.user_id}/${item.cid}`,
      tm: translator('zh-CN', 'conversation'), confirmDialog: Symbol('existing-confirmation'),
      askForConfirmationDialog: async (...args) => { confirmations.push(args); return decision !== false; },
      conversationApi: { batchDelete: async payload => {
        requests.push(JSON.parse(JSON.stringify(payload)));
        return { data: decision === 'rejected' ? { status: 'error', message: 'Permission denied' } : { status: 'ok', data: { deleted_count: 1 } } };
      } },
      fetchConversations: async () => {}, closePreview() {}, notify: (...args) => notices.push(args),
    });
    vm.runInContext(ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText, context);
    await context.deleteSelected();
    assert.equal(confirmations[0][2].color, 'error');
    assert.equal(confirmations[0][2].confirmText, '删除');
    assert.equal(confirmations[0][1], context.confirmDialog);
    assert.equal(context.actionLoading.value, false);
    if (decision === false) assert.deepEqual(requests, []);
    else assert.deepEqual(requests, [{ conversations: [{ user_id: item.user_id, cid: item.cid }] }]);
    if (decision === 'rejected') {
      assert.equal(notices[0][0], 'Permission denied');
      assert.ok(context.selectedByKey.value.selected);
    }
  }
});

test('current raw history remains read-only while legacy history retains its JSON editor', () => {
  const current = templateNode('../src/views/conversation/ConversationWorkspacePage.vue', 'VueMonacoEditor');
  const legacy = templateNode('../src/views/ConversationPage.vue', 'VueMonacoEditor');
  const currentOptions = vm.runInNewContext(`(${bound(current, 'options')})`);
  const legacyOptions = vm.runInNewContext(`(${bound(legacy, 'options')})`);
  assert.equal(currentOptions.readOnly, true);
  assert.equal(currentOptions.domReadOnly, true);
  assert.notEqual(legacyOptions.readOnly, true);
  assert.equal(legacy.props.find(prop => prop.type === 7 && prop.name === 'model').exp.content, 'editedHistory');
});
