<script setup>
import { ref, watch, computed } from 'vue';
import { useTheme } from 'vuetify';
import { changelogApi } from '@/api/v1';
import { useI18n } from '@/i18n/composables';
import { MarkdownRender, enableKatex, enableMermaid } from 'markstream-vue';
import 'markstream-vue/index.css';
import 'katex/dist/katex.min.css';

enableKatex();
enableMermaid();

const { t } = useI18n();
const theme = useTheme();

const props = defineProps({
  modelValue: {
    type: Boolean,
    default: false
  }
});

const emit = defineEmits(['update:modelValue']);

const dialog = computed({
  get: () => props.modelValue,
  set: (value) => emit('update:modelValue', value)
});

const changelogContent = ref('');
const changelogLoading = ref(false);
const changelogError = ref('');
const selectedVersion = ref('');
const availableVersions = ref([]);
const loadingVersions = ref(false);
const scrollContainer = ref(null);

watch(dialog, async (open, _, onCleanup) => {
  availableVersions.value = [];
  selectedVersion.value = '';
  changelogError.value = '';
  if (!open) return;

  let active = true;
  onCleanup(() => { active = false; });
  loadingVersions.value = true;
  try {
    const { data } = await changelogApi.listVersions();
    if (!active) return;
    if (data.status !== 'ok') {
      changelogError.value = data.message || t('core.navigation.changelogDialog.error');
      return;
    }
    availableVersions.value = data.data.versions || [];
    if (availableVersions.value.length) {
      selectedVersion.value = availableVersions.value[0];
    } else {
      changelogError.value = t('core.navigation.changelogDialog.notFound');
    }
  } catch {
    if (active) changelogError.value = t('core.navigation.changelogDialog.error');
  } finally {
    if (active) loadingVersions.value = false;
  }
});

watch(selectedVersion, async (version, _, onCleanup) => {
  changelogContent.value = '';
  changelogLoading.value = false;
  if (!version) return;

  let active = true;
  onCleanup(() => { active = false; });
  changelogLoading.value = true;
  changelogError.value = '';
  try {
    const { data } = await changelogApi.get(version);
    if (!active) return;
    if (data.status === 'ok') {
      changelogContent.value = data.data.content;
    } else {
      changelogError.value = data.message || t('core.navigation.changelogDialog.error');
    }
  } catch (err) {
    if (!active) return;
    if (err.response?.status === 404 || err.response?.data?.message?.includes('not found')) {
      changelogError.value = t('core.navigation.changelogDialog.notFound');
    } else {
      changelogError.value = t('core.navigation.changelogDialog.error');
    }
  } finally {
    if (active) changelogLoading.value = false;
  }
});

function handleChangelogClick(event) {
  const targetElement = event.target instanceof Element ? event.target : null;
  const anchor = targetElement?.closest('a[href^="#"]');
  if (!anchor) return;

  const rawHref = anchor.getAttribute('href');
  const targetId = rawHref ? decodeURIComponent(rawHref.slice(1)) : '';
  if (!targetId) return;

  const target = scrollContainer.value?.querySelector(
    `#${CSS.escape(targetId)}`,
  );
  if (!target) return;

  event.preventDefault();
  target.scrollIntoView({ behavior: 'smooth', block: 'start' });
}
</script>

<template>
  <v-dialog 
    :model-value="dialog" 
    @update:model-value="dialog = $event"
    :width="$vuetify.display.smAndDown ? '100%' : '800'"
    :fullscreen="$vuetify.display.xs" 
    max-width="1000"
  >
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex justify-space-between align-center">
        <span>{{ t('core.navigation.changelogDialog.title') }}</span>
        <v-btn icon @click="dialog = false" variant="text">
          <v-icon>mdi-close</v-icon>
        </v-btn>
      </v-card-title>
      <v-card-text class="pb-5">
        <!-- 版本选择器 -->
        <div class="mb-4">
          <v-select
            v-model="selectedVersion"
            :items="availableVersions"
            :label="t('core.navigation.changelogDialog.selectVersion')"
            :loading="loadingVersions"
            variant="outlined"
            density="compact"
          >
            <template v-slot:item="{ item, props }">
              <v-list-item v-bind="props" :title="`v${item.value}`">
                <template v-slot:append v-if="item.value === availableVersions[0]">
                  <v-chip size="x-small" color="primary" variant="tonal">
                    {{ t('core.navigation.changelogDialog.latest') }}
                  </v-chip>
                </template>
              </v-list-item>
            </template>
            <template v-slot:selection="{ item }">
              <span>v{{ item.value }}</span>
            </template>
          </v-select>
        </div>
        
        <!-- 更新日志内容 -->
        <div
          ref="scrollContainer"
          style="max-height: 70vh; overflow-y: auto;"
          @click="handleChangelogClick"
        >
          <div v-if="changelogLoading" class="text-center py-8">
            <v-progress-circular indeterminate color="primary"></v-progress-circular>
            <div class="mt-4">{{ t('core.navigation.changelogDialog.loading') }}</div>
          </div>
          <v-alert v-else-if="changelogError" type="error" variant="tonal" border="start">
            {{ changelogError }}
          </v-alert>
          <div v-else-if="changelogContent" class="changelog-content">
            <MarkdownRender :content="changelogContent" :is-dark="theme.global.current.value.dark" :typewriter="false" class="markdown-content" />
          </div>
        </div>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn color="blue-darken-1" variant="text" @click="dialog = false">
          {{ t('core.common.close') }}
        </v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style>
.changelog-content {
  padding: 8px 0;
}
</style>
