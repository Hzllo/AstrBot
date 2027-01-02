<template>
  <div class="custom-workbench-page">
    <header class="custom-workbench-page__header">
      <h1 class="dashboard-title">{{ currentApp ? currentApp.name : t('core.navigation.customWorkbench') }}</h1>
      <span v-if="currentStatus" class="workbench-status" :class="currentStatus.kind" role="status">
        <v-progress-circular v-if="currentStatus.kind === 'running'" indeterminate :size="13" :width="2" aria-hidden="true" />
        <CircleCheck v-else-if="currentStatus.kind === 'done'" :size="15" aria-hidden="true" />
        <Info v-else :size="15" aria-hidden="true" />
        {{ statusText }}
      </span>
    </header>

    <!-- shortcut: cap resident streams to leave HTTP/1.1 connections for dashboard APIs -->
    <PluginViewFrame
      v-for="id in residentAppIds"
      :key="`${id}:${frameVersions[id] || 0}`"
      v-show="id === appId"
      class="custom-workbench-page__frame"
      plugin-id="haulbot_workbench"
      view-name="app"
      target="chat_workbench_with_launcher"
      :instance="id"
      workbench-header-status
      @workbench-status="setStatus(id, $event)"
    />
    <v-alert v-if="!currentApp && appId && loaded" type="warning" variant="tonal">{{ tm('missing') }}</v-alert>
    <template v-else-if="!currentApp">
      <p class="dashboard-subtitle mb-4">{{ tm('description') }}</p>
      <p v-if="loaded && !apps.length" class="text-body-2 text-medium-emphasis">{{ tm('empty') }}</p>
      <div v-else class="workbench-grid">
        <article
          v-for="app in apps"
          :key="app.id"
          class="workbench-card dashboard-card"
          :aria-label="app.name"
          :style="{ '--accent': app.icon?.[0]?.fill || '#8eabc5' }"
        >
          <RouterLink :to="`/custom-workbench/${app.id}`" class="workbench-card__link">
            <div class="workbench-card__art" aria-hidden="true">
              <svg class="workbench-card__orbit" viewBox="0 0 312 110" preserveAspectRatio="none">
                <g fill="none" stroke="currentColor">
                  <path d="M-30 84C35 102 48 10 118 48S227 114 258 53 335 38 335 38" stroke-dasharray="3.4 4.8" opacity=".52" />
                  <g opacity=".23" transform="rotate(-17 155 51)">
                    <ellipse cx="155" cy="51" rx="68" ry="20" />
                    <ellipse cx="155" cy="51" rx="89" ry="30" />
                  </g>
                </g>
                <g fill="currentColor" opacity=".75">
                  <circle cx="66" cy="48" r="2.7" />
                  <circle cx="257" cy="55" r="2.8" />
                  <path d="m217 21 1 3 3 1-3 1-1 3-1-3-3-1 3-1ZM90 72l1 3 3 1-3 1-1 3-1-3-3-1 3-1Z" />
                </g>
              </svg>
              <WorkbenchIcon class="workbench-card__icon" :icon="app.icon" :size="81" />
            </div>
            <h2>{{ app.name }}</h2>
            <p v-if="app.schedule" class="text-body-2 text-medium-emphasis">
              {{ tm('scheduled') }}{{ describeCron(app.schedule.cron, tm) || app.schedule.cron }}
            </p>
          </RouterLink>
          <footer class="workbench-card__actions dashboard-tools">
            <v-btn size="small" variant="tonal" color="primary" @click="infoApp = app"><Info :size="16" />{{ tm('details') }}</v-btn>
            <v-btn size="small" variant="tonal" color="primary" @click="openRename(app)"><Pencil :size="16" />{{ tm('rename') }}</v-btn>
            <v-btn size="small" variant="tonal" color="error" @click="remove(app)"><Trash2 :size="16" />{{ tm('delete') }}</v-btn>
          </footer>
        </article>
      </div>
    </template>

    <v-dialog :model-value="!!infoApp" max-width="390" @update:model-value="infoApp = null">
      <v-card v-if="infoApp">
        <v-card-title class="text-h3 pa-4 pb-0 pl-6 text-wrap">{{ infoApp.name }}</v-card-title>
        <v-card-text class="workbench-description">{{ infoApp.description || tm('noDescription') }}</v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="tonal" color="primary" @click="infoApp = null">{{ t('core.common.close') }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
    <v-dialog v-model="renameOpen" max-width="420">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ tm('rename') }}</v-card-title>
        <v-card-text>
          <v-text-field v-model="renameValue" variant="outlined" :label="tm('name')" maxlength="60" autofocus @keydown.enter="saveRename" />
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
defineOptions({ name: 'CustomWorkbenchPage' });

import { computed, onMounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { CircleCheck, Info, Pencil, Trash2 } from '@lucide/vue';
import PluginViewFrame from '@/components/plugins/PluginViewFrame.vue';
import WorkbenchIcon from '@/components/shared/WorkbenchIcon.vue';
import { describeCron } from '@/utils/cronText.mjs';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import {
  deleteCustomWorkbenchApp,
  lastSavedWorkbenchAppId,
  renameCustomWorkbenchApp,
  useCustomWorkbenchApps,
  type CustomWorkbenchApp,
  workbenchSaveCount,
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
const openedAppIds = ref<string[]>([]);
// Moving a mounted iframe reloads it. Keep DOM order independent of recent use.
const residentAppIds = computed(() => [...openedAppIds.value].sort());
const frameVersions = ref<Record<string, number>>({});
const MAX_RESIDENT_WORKBENCHES = 5;
const infoApp = ref<CustomWorkbenchApp | null>(null);
type WorkbenchStatus = { kind: 'running' | 'done' | 'empty'; label: string };
const statuses = ref(new Map<string, WorkbenchStatus>());
const currentStatus = computed(() => currentApp.value && statuses.value.get(currentApp.value.id));
const statusText = computed(() => {
  const status = currentStatus.value;
  if (!status) return '';
  if (status.kind === 'empty') return tm('noNewData');
  if (!status.label) return tm('finished');
  return status.kind === 'running' ? tm('running', { label: status.label }) : tm('done', { label: status.label });
});
const renameOpen = ref(false);
const renameValue = ref('');
const renaming = ref<CustomWorkbenchApp | null>(null);
const error = ref('');

function setStatus(id: string, status: WorkbenchStatus | null) {
  if (status) statuses.value.set(id, status);
  else statuses.value.delete(id);
}

function rememberCurrentApp() {
  if (!currentApp.value) return;
  const currentId = currentApp.value.id;
  const ids = openedAppIds.value.filter((id) => id !== currentId);
  openedAppIds.value = [...ids, currentId].slice(-MAX_RESIDENT_WORKBENCHES);
}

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
  openedAppIds.value = openedAppIds.value.filter((id) => id !== app.id);
  if (appId.value === app.id) await router.push('/custom-workbench');
}

watch([appId, apps], rememberCurrentApp, { immediate: true });
watch(workbenchSaveCount, () => {
  const savedId = lastSavedWorkbenchAppId.value;
  if (!savedId || !openedAppIds.value.includes(savedId)) return;
  frameVersions.value = {
    ...frameVersions.value,
    [savedId]: (frameVersions.value[savedId] || 0) + 1,
  };
});

onMounted(async () => {
  await refresh();
  loaded.value = true;
});
</script>

<style scoped>
.custom-workbench-page { height: 100%; display: flex; flex-direction: column; max-width: 1400px; margin: 0 auto; padding: 16px 12px 12px; background: transparent; }
.custom-workbench-page__header { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; margin-bottom: 16px; overflow-wrap: anywhere; }
.custom-workbench-page__frame { flex: 1; min-height: 520px; }
.workbench-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  font-size: 13px;
  font-weight: 500;
  line-height: 18px;
  background: var(--haulbot-blue-bg);
  color: var(--haulbot-blue-ink);
  border-radius: var(--astrbot-radius-pill);
}
.workbench-status.done { color: var(--haulbot-health-text); background: var(--haulbot-health-bg); }
.workbench-status.empty { color: var(--haulbot-sub); background: var(--haulbot-subtle); }
.workbench-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 290px), 1fr));
  gap: 16px;
}
.workbench-card {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.workbench-card__link {
  flex: 1;
  padding: 14px 15px;
  color: var(--haulbot-ink);
  text-decoration: none;
  overflow-wrap: anywhere;
}
.workbench-card__link:focus-visible { outline-offset: -3px; }
.workbench-card__link h2 { margin: 12px 2px 0; font-size: 16px; font-weight: 600; line-height: 24px; }
.workbench-card__link p { margin: 4px 2px 0; }
.workbench-card__art {
  display: grid;
  place-items: center;
  position: relative;
  height: 106px;
  overflow: hidden;
  border-radius: 12px;
  color: color-mix(in srgb, var(--accent) 50%, var(--haulbot-link));
  background: linear-gradient(130deg, var(--haulbot-blue-bg), color-mix(in srgb, var(--accent) 14%, var(--haulbot-blue-bg)));
}
.workbench-card__orbit { position: absolute; width: 100%; height: 100%; }
.workbench-card:nth-child(even) .workbench-card__orbit { transform: scaleX(-1); }
.workbench-card__icon { position: relative; }
.workbench-card__actions {
  margin: 0 16px;
  padding: 13px 0;
  border-top: 1px solid var(--haulbot-line);
}
.workbench-card__actions .v-btn { flex: 1 0 auto; padding-inline: 8px; }
.workbench-card__actions :deep(.v-btn__content) { gap: 5px; }
.workbench-description { white-space: pre-line; overflow-wrap: anywhere; }
</style>
