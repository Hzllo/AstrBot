import assert from 'node:assert/strict';
import test from 'node:test';
import { setImmediate } from 'node:timers/promises';
import { reactive, watch } from 'vue';
import { vueSetup } from './helpers/vueSetup.mjs';

test('the dialog opens the latest bundled HaulBot release and clears missing notes', async () => {
  const props = reactive({ modelValue: false });
  const versions = ['4.30.10', '4.30.4'];
  const ok = data => ({ data: { status: 'ok', data } });
  const { binding } = vueSetup('components/shared/ChangelogDialog.vue', {
    watch,
    defineProps: () => props,
    defineEmits() {},
    useTheme() {},
    enableKatex() {},
    enableMermaid() {},
    useI18n: () => ({ t: key => key }),
    changelogApi: {
      listVersions: async () => ok({ versions }),
      get: async version => ok({ content: `HaulBot v${version}` }),
    },
  });

  props.modelValue = true;
  await setImmediate();
  assert.equal(binding.changelogContent.value, 'HaulBot v4.30.10');
  binding.selectedVersion.value = '4.30.4';
  await setImmediate();
  assert.equal(binding.changelogContent.value, 'HaulBot v4.30.4');

  props.modelValue = false;
  await setImmediate();
  versions.length = 0;
  props.modelValue = true;
  await setImmediate();
  assert.equal(binding.selectedVersion.value, '');
  assert.equal(binding.changelogContent.value, '');
  assert.equal(binding.changelogError.value, 'core.navigation.changelogDialog.notFound');
});
