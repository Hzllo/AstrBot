<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { configProfileApi, memoryApi, type MemoryStatus } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import MemoryFiles from "./MemoryFiles.vue";
import MemoryArranger from "./MemoryArranger.vue";
import MemoryExperiences from "./MemoryExperiences.vue";
import MemoryStats from "./MemoryStats.vue";
import MemoryRetrieval from "./MemoryRetrieval.vue";
import { createMemoryRequest, memoryData, memoryError } from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const status = ref<MemoryStatus>();
const loading = ref(true);
const saving = ref(false);
const error = ref("");
const tab = ref("stats");
const profiles = ref<{ id: string; name: string }[]>([]);
const requests = createMemoryRequest();
let active = true;
let timer: ReturnType<typeof setInterval> | undefined;
const profileOptions = computed(() =>
  profiles.value.map((profile) => ({
    id: profile.id,
    title: profile.id === "default" ? t("defaultProfile") : profile.name,
  })),
);
const opened = ref(false);
const panels = {
  stats: MemoryStats,
  files: MemoryFiles,
  arranger: MemoryArranger,
  retrieval: MemoryRetrieval,
  experiences: MemoryExperiences,
};
const panel = computed(() => panels[tab.value as keyof typeof panels]);
const ready = computed(() => status.value?.state === "ready");
const stateColor = computed(() =>
  ready.value
    ? "success"
    : status.value?.state === "error"
    ? "error"
    : "secondary",
);

async function refresh() {
  if (saving.value) return;
  const signal = requests.start();
  try {
    const next = memoryData(await memoryApi.status(signal));
    if (!requests.current(signal)) return;
    status.value = next;
    if (next.state === "ready") opened.value = true;
    error.value = "";
  } catch (err) {
    if (requests.current(signal))
      error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (requests.current(signal)) loading.value = false;
  }
}

async function saveSettings(enabled: boolean, profileId: string) {
  if (saving.value) return;
  saving.value = true;
  requests.cancel();
  try {
    const next = memoryData(
      await memoryApi.settings({ enabled, profile_id: profileId }),
    );
    if (active) {
      status.value = next;
      if (next.state === "ready") opened.value = true;
      error.value = "";
    }
  } catch (err) {
    if (active) error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (active) {
      saving.value = false;
      loading.value = false;
    }
  }
}

onMounted(async () => {
  void refresh();
  try {
    const data = memoryData(await configProfileApi.list());
    if (active)
      profiles.value = data.info_list.map((profile) => ({
        id: String(profile.id),
        name: String(profile.name || profile.id),
      }));
  } catch (err) {
    if (active) error.value = memoryError(err, t("requestFailed"));
  }
  if (active) timer = setInterval(() => void refresh(), 5000);
});
onBeforeUnmount(() => {
  active = false;
  requests.cancel();
  clearInterval(timer);
});
</script>

<template>
  <div class="memory-page">
    <header class="memory-heading">
      <div>
        <h1 class="text-h2">{{ t("title") }}</h1>
        <p class="text-body-2 text-medium-emphasis mt-2">
          {{ t("description") }}
        </p>
      </div>
      <v-btn
        variant="text"
        prepend-icon="mdi-refresh"
        :loading="loading"
        @click="refresh"
        >{{ t("refresh") }}</v-btn
      >
    </header>

    <v-alert
      v-if="error"
      type="error"
      variant="tonal"
      class="mb-4"
      role="alert"
      >{{ error }}</v-alert
    >
    <v-progress-linear
      v-if="loading"
      indeterminate
      color="primary"
      :aria-label="t('loading')"
    />
    <v-card v-if="status" variant="outlined" class="rounded-lg mb-5">
      <v-card-text class="memory-settings">
        <div>
          <div class="d-flex align-center ga-2 mb-2">
            <h2 class="text-h5">{{ t("status") }}</h2>
            <v-chip :color="stateColor" size="small" variant="tonal">{{
              t(`states.${status.state}`)
            }}</v-chip>
          </div>
          <div class="text-body-2 text-medium-emphasis">
            {{
              t("queue", {
                pending: status.pending_count,
                failed: status.failed_count,
              })
            }}
          </div>
        </div>
        <v-switch
          :model-value="status.enabled"
          :label="t('enabled')"
          color="primary"
          hide-details
          inset
          :disabled="saving"
          :loading="saving"
          @update:model-value="saveSettings(Boolean($event), status.profile_id)"
        />
        <v-select
          :model-value="status.profile_id"
          :items="profileOptions"
          item-title="title"
          item-value="id"
          :label="t('profile')"
          variant="outlined"
          density="compact"
          hide-details
          :disabled="saving || !profiles.length"
          @update:model-value="saveSettings(status.enabled, $event)"
        />
        <div class="memory-model">
          <div class="text-caption text-medium-emphasis">{{ t("model") }}</div>
          <div>{{ status.model.model || t("notConfigured") }}</div>
          <div class="text-caption text-medium-emphasis">
            {{ t("followsProfile") }}
          </div>
        </div>
        <div class="memory-model">
          <div class="text-caption text-medium-emphasis">
            {{ t("embedding") }}
          </div>
          <div>
            {{ status.embedding.model }} ·
            {{ t("dimensions", { count: status.embedding.dimension }) }}
          </div>
          <div class="text-caption text-medium-emphasis">
            {{ t("sharedEmbedding") }}
          </div>
        </div>
      </v-card-text>
    </v-card>
    <v-alert
      v-if="status && !ready"
      :type="status.state === 'error' ? 'error' : 'info'"
      variant="tonal"
      class="mb-4"
    >
      {{ status.error || t(`stateHints.${status.state}`) }}
    </v-alert>
    <v-alert
      v-if="status?.embedding.error"
      type="warning"
      variant="tonal"
      class="mb-4"
      >{{ status.embedding.error }}</v-alert
    >
    <v-tabs v-model="tab" color="primary" class="mb-4" :aria-label="t('title')">
      <v-tab value="stats">{{ t("tabs.stats") }}</v-tab>
      <v-tab value="files">{{ t("tabs.files") }}</v-tab>
      <v-tab value="arranger">{{ t("tabs.arranger") }}</v-tab>
      <v-tab value="retrieval">{{ t("tabs.retrieval") }}</v-tab>
      <v-tab value="experiences">{{ t("tabs.experiences") }}</v-tab>
    </v-tabs>
    <div v-if="opened" v-show="ready">
      <KeepAlive><component :is="panel" /></KeepAlive>
    </div>
  </div>
</template>

<style scoped>
.memory-page {
  width: 100%;
  max-width: 1440px;
  margin: 0 auto;
  padding: 16px 12px 32px;
}
.memory-heading {
  display: flex;
  justify-content: space-between;
  align-items: start;
  gap: 16px;
  margin-bottom: 24px;
}
.memory-settings {
  display: grid;
  grid-template-columns: minmax(150px, 1fr) auto minmax(190px, 1fr);
  align-items: center;
  gap: 24px;
}
.memory-model {
  min-width: 0;
  overflow-wrap: anywhere;
}
@media (max-width: 800px) {
  .memory-settings {
    grid-template-columns: 1fr;
    gap: 16px;
  }
}
</style>
