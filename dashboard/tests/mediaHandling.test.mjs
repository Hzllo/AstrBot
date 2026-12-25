import assert from 'node:assert/strict';
import { File } from 'node:buffer';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import { computed, ref, shallowRef } from 'vue';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const threshold = 32 * 1024 * 1024;
const ok = data => ({ data: { status: 'ok', data } });
const flush = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };

function setup(locale = 'zh-CN') {
  const requests = [], notices = [], revoked = [], chunked = [];
  const messages = JSON.parse(read(`../src/i18n/locales/${locale}/features/chat.json`).trimStart());
  const context = vm.createContext({
    exports: {}, ref, shallowRef, computed, FormData, crypto: undefined,
    console: { error() {} },
    URL: { createObjectURL: file => `blob:${file.name}`, revokeObjectURL: url => revoked.push(url) },
    useModuleI18n: () => ({ tm: (key, params) => key.split('.').reduce((value, part) => value[part], messages)
      .replace('{name}', params.name) }),
    useToast: () => ({ error: message => notices.push(message) }),
    fileApi: {
      upload: form => new Promise((resolve, reject) => requests.push({ file: form.get('file'), resolve, reject })),
      initUpload: payload => new Promise((resolve, reject) => chunked.push({ payload, resolve, reject })),
      abortUpload: async () => ok({}),
    },
  });
  for (const file of ['useChunkedUpload', 'useMediaHandling']) {
    const program = ts.createSourceFile(`${file}.ts`, read(`../src/composables/${file}.ts`), ts.ScriptTarget.Latest, true);
    const source = program.statements.filter(node => !ts.isImportDeclaration(node)).map(node => node.getText(program)).join('\n');
    vm.runInContext(ts.transpileModule(source, { compilerOptions: {
      target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS,
    } }).outputText, context);
  }
  return { media: context.exports.useMediaHandling(), requests, notices, revoked, chunked, messages };
}

for (const locale of ['zh-CN', 'en-US', 'ja-JP', 'ru-RU']) {
  test(`small upload HTTP failure reports the attachment exactly once in ${locale} and permits retry`, async () => {
    const { media, requests, notices, messages } = setup(locale);
    const file = new File(['small'], 'qa-small.txt', { type: 'text/plain' });
    const pending = media.processAndUploadFile(file);
    await flush();
    assert.equal(await media.processAndUploadFile(file), undefined);
    assert.equal(requests.length, 1);
    requests[0].reject(new Error('HTTP 500'));
    assert.equal(await pending, undefined);
    assert.deepEqual(notices, [messages.input.uploadFailed.replace('{name}', file.name)]);
    assert.equal(media.stagedFiles.value.length, 0);
    assert.equal(media.failedUploadViews.value[0].name, file.name);
    const retry = media.processAndUploadFile(file);
    await flush();
    assert.equal(requests.length, 2);
    requests[1].resolve(ok({ attachment_id: 'small-id', filename: 'stored.txt', type: 'file' }));
    assert.equal((await retry).attachment_id, 'small-id');
    assert.equal(media.failedUploadViews.value.length, 0);
    assert.equal(media.stagedFiles.value.length, 1);
    assert.equal(notices.length, 1);
    media.removeFile(0);
    assert.equal(media.stagedFiles.value.length, 0);
  });
}

test('failed uploads can be resumed or dismissed from the input', async () => {
  const { media, requests } = setup();
  const first = media.processAndUploadFile(new File(['fixture'], 'notes.pdf'));
  await flush();
  requests[0].reject(new Error('offline'));
  await first;
  const retry = media.retryFailedUpload(0);
  await flush();
  assert.equal(media.failedUploadViews.value.length, 0);
  requests[1].reject(new Error('offline'));
  await retry;
  assert.equal(media.failedUploadViews.value.length, 1);
  await media.discardFailedUpload(0);
  assert.equal(media.failedUploadViews.value.length, 0);
});

test('failed images and non-ok upload envelopes never become successful attachments or remove prior successes', async () => {
  const { media, requests, notices, revoked } = setup();
  const keep = media.processAndUploadFile(new File(['keep'], 'keep.txt', { type: 'text/plain' }));
  await flush();
  requests[0].resolve(ok({ attachment_id: 'keep', filename: 'keep.txt', type: 'file' }));
  await keep;
  const bad = media.processAndUploadImage(new File(['image'], 'failed.png', { type: 'image/png' }));
  await flush();
  requests[1].resolve({ data: { status: 'error', message: 'Rejected', data: {} } });
  assert.equal(await bad, undefined);
  assert.equal(notices.length, 1);
  assert.match(notices[0], /failed\.png/);
  assert.equal(media.stagedFiles.value.length, 1);
  assert.equal(media.stagedFiles.value[0].attachment_id, 'keep');
  media.removeFile(0);
  assert.deepEqual(revoked, ['blob:keep.txt']);
});

test('paste uses the shared failure feedback and continues to the next image', async () => {
  const { media, requests, notices } = setup();
  const files = ['bad.png', 'good.png'].map(name => new File([name], name, { type: 'image/png' }));
  const pasted = media.handlePaste({ clipboardData: { items: files.map(file => ({ type: file.type, getAsFile: () => file })) } });
  await flush();
  requests[0].reject(new Error('HTTP 500'));
  await flush();
  assert.equal(requests.length, 2);
  requests[1].resolve(ok({ attachment_id: 'image', filename: 'good.png', type: 'image' }));
  await pasted;
  assert.equal(notices.length, 1);
  assert.match(notices[0], /bad\.png/);
  assert.equal(media.stagedImagesUrl.value.length, 1);
});

for (const size of [threshold, threshold + 1]) {
  test(`${size}-byte uploads retain chunked failure cards and removal without an extra toast`, async () => {
    const { media, requests, notices, chunked } = setup();
    const file = { name: 'large.bin', size, type: 'application/octet-stream', lastModified: 1 };
    const pending = media.processAndUploadFile(file);
    await flush();
    assert.equal(requests.length, 0);
    assert.equal(chunked.length, 1);
    chunked[0].reject(new Error('HTTP 500'));
    assert.equal(await pending, undefined);
    assert.equal(notices.length, 0);
    assert.equal(media.failedUploadViews.value.length, 1);
    assert.equal(media.failedUploadViews.value[0].name, file.name);
    assert.match(media.failedUploadViews.value[0].error, /HTTP 500/);
    assert.equal(media.stagedFiles.value.length, 0);
    await media.discardFailedUpload(0);
    assert.equal(media.failedUploadViews.value.length, 0);
  });
}

test('just below the threshold still uses single-request upload', async () => {
  const { media, requests, chunked } = setup();
  const file = new File(['x'], 'edge.txt');
  Object.defineProperty(file, 'size', { value: threshold - 1 });
  const pending = media.processAndUploadFile(file);
  await flush();
  assert.equal(requests.length, 1);
  assert.equal(chunked.length, 0);
  requests[0].resolve(ok({ attachment_id: 'edge', filename: 'edge.txt', type: 'file' }));
  assert.equal((await pending).attachment_id, 'edge');
});
