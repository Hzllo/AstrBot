<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import {
  Activity, Brain, FilePlus, FolderClosed, RefreshCw, ScanSearch, Search, UsersRound,
} from "@lucide/vue";
import { getAuthSession, onAuthSessionChange } from "@/api/http";
import { memoryApi, type MemoryStatus } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import MemoryFiles from "./MemoryFiles.vue";
import MemoryRetrieval from "./MemoryRetrieval.vue";
import { createMemoryRequest, type FileTab, memoryData, memoryError } from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const status = ref<MemoryStatus>();
const loading = ref(true);
const error = ref("");
const tab = ref<FileTab | "retrieval">("memories");
const files = ref<InstanceType<typeof MemoryFiles>>();
const retrieval = ref<InstanceType<typeof MemoryRetrieval>>();
let session = getAuthSession();
let requests = createMemoryRequest(session);
const generation = ref(0);
let active = true;
let timer: ReturnType<typeof setInterval> | undefined;
const opened = ref(false);
const ready = computed(() => status.value?.state === "ready");
const stateColor = computed(() =>
  ready.value
    ? "success"
    : status.value?.state === "unreachable"
    ? "warning"
    : "secondary",
);

function resetSession() {
  requests.cancel();
  session = getAuthSession();
  requests = createMemoryRequest(session);
  generation.value++;
  opened.value = false;
  status.value = undefined;
  error.value = "";
  loading.value = true;
}
const stopSessionWatch = onAuthSessionChange(() => {
  if (session === getAuthSession()) return;
  resetSession();
  if (active) void refresh();
});

async function refresh() {
  if (!active) return;
  if (session !== getAuthSession()) resetSession();
  const signal = requests.start();
  try {
    const next = memoryData(await memoryApi.status(signal, session));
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

function refreshPage() {
  void refresh();
  if (ready.value) {
    const panel = tab.value === "retrieval" ? retrieval : files;
    void panel.value?.refresh();
  }
}

onMounted(() => {
  void refresh();
  timer = setInterval(() => void refresh(), 5000);
});
onBeforeUnmount(() => {
  active = false;
  stopSessionWatch();
  requests.cancel();
  clearInterval(timer);
});
</script>

<template>
  <div class="memory-page dashboard-page dashboard-shell pa-4 pa-md-6">
    <header class="dashboard-header">
      <div>
        <h1 class="dashboard-title">{{ t("title") }}</h1>
        <p class="dashboard-subtitle">{{ t(`description.${tab}`) }}</p>
      </div>
      <div class="dashboard-header-actions">
        <div v-if="status" class="dashboard-card dashboard-tools memory-status">
          <Activity :size="16" />{{ t("status") }}
          <strong :class="`text-${stateColor}`">{{ t(`states.${status.state}`) }}</strong>
          <span>{{ t("pending") }}
            <b :class="{ 'text-warning': status.pending_count }">{{ status.pending_count }}</b>
          </span>
          <span>{{ t("failed") }}
            <b :class="{ 'text-error': status.failed_count }">{{ status.failed_count }}</b>
          </span>
        </div>
        <v-btn variant="tonal" :loading="loading" @click="refreshPage">
          <RefreshCw :size="16" class="mr-2" />{{ t("refresh") }}
        </v-btn>
      </div>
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
    <v-alert
      v-if="status && !ready"
      :type="status.state === 'unreachable' ? 'warning' : 'info'"
      variant="tonal"
      class="mb-4"
    >
      {{ t(`stateHints.${status.state}`) }}
      <span v-if="status.error"> · {{ status.error }}</span>
    </v-alert>
    <div class="dashboard-header-actions justify-space-between mb-4">
      <v-tabs v-model="tab" :aria-label="t('title')">
        <v-tab value="memories"><Brain :size="16" class="mr-2" />{{ t("roots.memories") }}</v-tab>
        <v-tab value="resources"><FolderClosed :size="16" class="mr-2" />{{ t("roots.resources") }}</v-tab>
        <v-tab value="shared"><UsersRound :size="16" class="mr-2" />{{ t("roots.shared") }}</v-tab>
        <v-tab value="search"><Search :size="16" class="mr-2" />{{ t("tabs.search") }}</v-tab>
        <v-tab value="retrieval"><ScanSearch :size="16" class="mr-2" />{{ t("tabs.retrieval") }}</v-tab>
      </v-tabs>
      <v-btn
        v-if="ready && tab !== 'search' && tab !== 'retrieval'"
        variant="flat"
        color="primary"
        :disabled="files?.busy"
        @click="files?.newFile()"
      >
        <FilePlus :size="16" class="mr-2" />{{ t("files.new") }}
      </v-btn>
    </div>
    <div v-if="opened" v-show="ready">
      <KeepAlive :key="generation + '-' + status?.user_root">
        <MemoryRetrieval v-if="tab === 'retrieval'" ref="retrieval" :user-root="status?.user_root" />
        <MemoryFiles v-else ref="files" :user-root="status?.user_root" :tab="tab" @navigate="tab = $event" />
      </KeepAlive>
    </div>
  </div>
</template>

<style scoped>
.memory-status {
  padding: 8px 16px;
  border-radius: var(--astrbot-radius-control);
  font-size: 13px;
}
.memory-status strong::before {
  content: "";
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: currentColor;
  margin-inline: 6px;
}
.memory-status span {
  margin-inline-start: 12px;
  padding-inline-start: 18px;
  border-inline-start: 1px solid var(--haulbot-line);
  color: var(--haulbot-sub);
}
.memory-status b {
  margin-inline-start: 10px;
  font-size: 15px;
  color: var(--haulbot-ink);
}
</style>
