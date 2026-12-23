<template>
  <div class="custom-workbench-page">
    <header class="custom-workbench-page__header">
      <h1 class="text-h2">{{ currentApp ? currentApp.name : t('core.navigation.customWorkbench') }}</h1>
      <div v-if="currentApp" class="d-flex ga-2">
        <v-btn variant="text" prepend-icon="mdi-pencil-outline" @click="openRename(currentApp)">
          {{ tm('rename') }}
        </v-btn>
        <v-btn variant="text" color="error" prepend-icon="mdi-delete-outline" @click="remove(currentApp)">
          {{ tm('delete') }}
        </v-btn>
      </div>
    </header>

    <PluginViewFrame
      v-if="currentApp"
      :key="currentApp.id"
      class="custom-workbench-page__frame"
      plugin-id="haulbot_workbench"
      view-name="app"
      target="chat_workbench_with_launcher"
      :instance="currentApp.id"
    />
    <v-alert v-else-if="appId && loaded" type="warning" variant="tonal">{{ tm('missing') }}</v-alert>
    <template v-else>
      <p class="text-body-1 text-medium-emphasis mb-4">{{ tm('description') }}</p>
      <p v-if="loaded && !apps.length" class="text-body-2 text-medium-emphasis">{{ tm('empty') }}</p>
      <v-list v-else lines="two">
        <v-list-item
          v-for="app in apps"
          :key="app.id"
          :title="app.name"
          :to="`/custom-workbench/${app.id}`"
        >
          <template v-if="app.schedule" #subtitle>
            {{ tm('scheduled') }}<template v-if="describeCron(app.schedule.cron, tm)">{{ describeCron(app.schedule.cron, tm) }}</template><code v-else class="custom-workbench-page__cron">{{ app.schedule.cron }}</code>
          </template>
          <template #append>
            <v-btn icon="mdi-pencil-outline" variant="text" size="small" :aria-label="tm('rename')" @click.prevent="openRename(app)" />
            <v-btn icon="mdi-delete-outline" variant="text" size="small" color="error" :aria-label="tm('delete')" @click.prevent="remove(app)" />
          </template>
        </v-list-item>
      </v-list>
    </template>

    <v-dialog v-model="renameOpen" max-width="420">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ tm('rename') }}</v-card-title>
        <v-card-text>
          <v-text-field v-model="renameValue" :label="tm('name')" maxlength="60" autofocus @keydown.enter="saveRename" />
          <p v-if="error" class="text-error text-body-2">{{ error }}</p>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="renameOpen = false">{{ tm('cancel') }}</v-btn>
          <v-btn variant="tonal" color="primary" :disabled="!renameValue.trim()" @click="saveRename">{{ tm('save') }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import PluginViewFrame from '@/components/plugins/PluginViewFrame.vue';
import { describeCron } from '@/utils/cronText.mjs';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import {
  deleteCustomWorkbenchApp,
  renameCustomWorkbenchApp,
  useCustomWorkbenchApps,
  type CustomWorkbenchApp,
} from '@/composables/useCustomWorkbenchApps';
import { askForConfirmation, useConfirmDialog } from '@/utils/confirmDialog';

const { t } = useI18n();
const { tm } = useModuleI18n('features/custom-workbench');
const route = useRoute();
const router = useRouter();
const confirmDialog = useConfirmDialog();
const { apps, refresh } = useCustomWorkbenchApps();
const loaded = ref(false);
const appId = computed(() => String(route.params.appId || ''));
const currentApp = computed(() => apps.value.find((app) => app.id === appId.value) || null);
const renameOpen = ref(false);
const renameValue = ref('');
const renaming = ref<CustomWorkbenchApp | null>(null);
const error = ref('');

function openRename(app: CustomWorkbenchApp) {
  renaming.value = app;
  renameValue.value = app.name;
  error.value = '';
  renameOpen.value = true;
}

async function saveRename() {
  if (!renaming.value || !renameValue.value.trim()) return;
  try {
    await renameCustomWorkbenchApp(renaming.value.id, renameValue.value.trim());
    renameOpen.value = false;
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  }
}

async function remove(app: CustomWorkbenchApp) {
  if (!(await askForConfirmation(tm('deleteConfirm', { name: app.name }), confirmDialog))) return;
  await deleteCustomWorkbenchApp(app.id);
  if (appId.value === app.id) await router.push('/custom-workbench');
}

onMounted(async () => {
  await refresh();
  loaded.value = true;
});
</script>

<style scoped>
.custom-workbench-page { height: 100%; display: flex; flex-direction: column; max-width: 1400px; margin: 0 auto; padding: 16px 12px 12px; background: transparent; }
.custom-workbench-page__header { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-bottom: 16px; }
.custom-workbench-page__frame { flex: 1; min-height: 520px; }
</style>
