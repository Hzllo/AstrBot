import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { loadConfigFromFile } from 'vite';

test('a source WebUI build declares the running Core compatibility version', async () => {
  const loaded = await loadConfigFromFile({ command: 'build', mode: 'production' });
  const plugin = loaded.config.plugins.flat().find(item => item.name === 'haulbot-core-version');
  assert.ok(plugin, 'Source builds must include the Core version marker.');
  const core = await readFile(new URL('../../astrbot/__init__.py', import.meta.url), 'utf8');
  const version = core.match(/^__version__ = "([^"]+)"/m)[1];
  const emitted = [];
  plugin.generateBundle.call({ emitFile: value => emitted.push(value) });
  assert.deepEqual(emitted, [{ type: 'asset', fileName: 'assets/version', source: 'v' + version }]);
});
