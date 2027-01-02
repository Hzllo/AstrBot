<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";
import { Eye, FileText, FolderOpen, ScanSearch, Search } from "@lucide/vue";
import { getAuthSession } from "@/api/http";
import {
  memoryApi,
  type MemoryRetrievalInput,
  type MemoryRetrievalItem,
} from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import {
  createMemoryRequest,
  displayMemoryPath,
  memoryData,
  memoryError,
  memoryPathUri,
  memoryRoots,
} from "./memoryState";

const session = getAuthSession();
const { tm: t } = useModuleI18n("features/memory");
const props = defineProps<{ userRoot?: string | null }>();
const roots = computed(() => memoryRoots(props.userRoot, t));
const show = (uri: string) => displayMemoryPath(uri, roots.value);
const modes = ["find", "search"] as const;
const mode = ref<MemoryRetrievalInput["mode"]>("find");
const query = ref("");
const uri = ref("");
const contextType = ref<MemoryRetrievalInput["context_type"]>("all");
const limit = ref(20);
const items = ref<MemoryRetrievalItem[]>([]);
const total = ref(0);
const searched = ref(false);
const loading = ref(false);
const error = ref("");
const contentDialog = ref(false);
const contentUri = ref("");
const content = ref("");
const contentLoading = ref(false);
const contentError = ref("");
const requests = createMemoryRequest(session);
const contentRequest = createMemoryRequest(session);
const contextOptions = computed(() =>
  ["all", "memory", "resource"].map((value) => ({
    value,
    title: t(`retrieval.contextTypes.${value}`),
  })),
);

async function retrieve() {
  if (loading.value) return;
  const count = Number(limit.value);
  if (
    !query.value.trim() ||
    !Number.isInteger(count) ||
    count < 1 ||
    count > 100
  ) {
    error.value = t("retrieval.invalid");
    return;
  }
  const signal = requests.start();
  loading.value = true;
  error.value = "";
  items.value = [];
  searched.value = false;
  try {
    const data = memoryData(
      // The top level means every scope, which the backend expects as no URI.
      await memoryApi.retrieve(
        {
          mode: mode.value,
          query: query.value.trim(),
          uri:
            memoryPathUri(uri.value.trim(), roots.value).replace(
              /^viking:\/\/$/,
              "",
            ) || undefined,
          context_type: contextType.value,
          limit: count,
        },
        signal,
        session,
      ),
    );
    if (requests.current(signal)) {
      items.value = data.items;
      total.value = data.total;
      searched.value = true;
    }
  } catch (err) {
    if (requests.current(signal))
      error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (requests.current(signal)) loading.value = false;
  }
}

function refresh() {
  if (searched.value && query.value.trim()) return retrieve();
}

defineExpose({ refresh });

async function openContent(item: MemoryRetrievalItem) {
  const signal = contentRequest.start();
  contentDialog.value = true;
  contentUri.value = show(item.uri);
  content.value = "";
  contentError.value = "";
  contentLoading.value = true;
  try {
    const data = memoryData(await memoryApi.file(item.uri, signal, session));
    if (contentRequest.current(signal)) content.value = data.content;
  } catch (err) {
    if (contentRequest.current(signal))
      contentError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (contentRequest.current(signal)) contentLoading.value = false;
  }
}
onBeforeUnmount(() => {
  requests.cancel();
  contentRequest.cancel();
});
</script>

<template>
  <section class="retrieval">
    <form class="dashboard-card retrieval-form mb-4" @submit.prevent="retrieve">
      <div class="retrieval-query">
        <v-text-field
          :model-value="query"
          :aria-label="t(`retrieval.queryLabels.${mode}`)"
          :placeholder="t(`retrieval.queryLabels.${mode}`)"
          variant="outlined"
          density="compact"
          hide-details
          clearable
          required
          autofocus
          :disabled="loading"
          @update:model-value="query = $event ?? ''"
        >
          <template #prepend-inner><Search :size="18" /></template>
        </v-text-field>
        <v-btn
          type="submit"
          color="primary"
          variant="flat"
          height="40"
          :loading="loading"
          :disabled="!query.trim()"
        >
          <ScanSearch :size="17" class="mr-2" />{{ t("retrieval.submit") }}
        </v-btn>
      </div>
      <div class="retrieval-controls">
        <div>
          <span id="retrieval-mode">{{ t("retrieval.mode") }}</span>
          <v-btn-toggle
            v-model="mode"
            mandatory
            density="compact"
            variant="text"
            class="retrieval-modes"
            role="group"
            aria-labelledby="retrieval-mode"
            :disabled="loading"
          >
            <v-btn
              v-for="item in modes"
              :key="item"
              :value="item"
              :title="t(`retrieval.modeHints.${item}`)"
              :aria-pressed="mode === item"
            >{{ t(`retrieval.modes.${item}`) }}</v-btn>
          </v-btn-toggle>
        </div>
        <div>
          <label for="retrieval-scope">{{ t("retrieval.scope") }}</label>
          <v-text-field
            id="retrieval-scope"
            v-model="uri"
            :placeholder="t('retrieval.allScopes')"
            variant="outlined"
            density="compact"
            hide-details
            :disabled="loading"
          >
            <template #prepend-inner><FolderOpen :size="16" /></template>
          </v-text-field>
        </div>
        <div>
          <label id="retrieval-context-label" for="retrieval-context">{{ t("retrieval.context") }}</label>
          <v-select
            id="retrieval-context"
            aria-labelledby="retrieval-context-label"
            v-model="contextType"
            :items="contextOptions"
            variant="outlined"
            density="compact"
            hide-details
            :disabled="loading"
          />
        </div>
        <div>
          <label for="retrieval-limit">{{ t("retrieval.limit") }}</label>
          <v-text-field
            id="retrieval-limit"
            v-model.number="limit"
            type="number"
            min="1"
            max="100"
            step="1"
            variant="outlined"
            density="compact"
            hide-details
            :disabled="loading"
          />
        </div>
      </div>
    </form>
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
    <template v-if="searched">
      <header class="dashboard-header-actions mb-3">
        <h2 class="dashboard-section-title">{{ t("retrieval.results") }}</h2>
        <span class="dashboard-section-subtitle mt-0" role="status">
          {{
            items.length === total
              ? t("retrieval.count", { count: total })
              : t("retrieval.resultCount", { shown: items.length, total })
          }}
        </span>
        <v-spacer />
        <span class="dashboard-tools dashboard-section-subtitle mt-0">
          <Eye :size="15" />{{ t("retrieval.readOnly") }}
        </span>
      </header>
      <div v-if="!items.length" class="dashboard-card dashboard-empty pa-8 text-center">
        {{ t("files.noResults") }}
      </div>
      <v-list v-else class="dashboard-card retrieval-results py-0">
        <v-list-item
          v-for="(item, index) in items"
          :key="`${item.uri}:${index}`"
          rounded="control"
          class="retrieval-result pa-0"
          @click="openContent(item)"
        >
          <div class="result-row">
            <FileText :size="24" :stroke-width="1.6" class="text-primary" />
            <div class="result-copy">
              <div class="dashboard-header-actions">
                <strong>{{ item.name }}</strong>
                <v-chip
                  size="small"
                  variant="tonal"
                  :color="item.context_type === 'memory' ? 'success' : 'primary'"
                >{{ t(`retrieval.contextTypes.${item.context_type}`) }}</v-chip>
              </div>
              <p v-if="item.abstract" class="mt-2">{{ item.abstract }}</p>
              <p class="dashboard-section-subtitle">{{ show(item.uri) }}</p>
            </div>
            <div class="result-actions">
              <span v-if="Number.isFinite(item.score)" class="text-primary">
                {{ t("retrieval.score", { score: Number(item.score).toFixed(3) }) }}
              </span>
              <v-btn tag="span" variant="tonal" color="primary" size="small">
                <Eye :size="15" class="mr-1" />{{ t("retrieval.view") }}
              </v-btn>
            </div>
          </div>
        </v-list-item>
      </v-list>
    </template>
    <div
      v-else-if="!loading && !error"
      class="dashboard-card dashboard-empty pa-8 text-center"
    >{{ t("retrieval.empty") }}</div>
    <v-dialog
      v-model="contentDialog"
      max-width="960"
      aria-labelledby="memory-retrieval-content"
      @update:model-value="!$event && contentRequest.cancel()"
    >
      <v-card>
        <v-card-title
          id="memory-retrieval-content"
          class="text-h3 pa-4 pb-0 pl-6 dashboard-header-actions"
        >
          <Eye :size="20" />{{ t("retrieval.content") }}
        </v-card-title>
        <v-card-text class="pt-2">
          <p class="dashboard-section-subtitle text-break mb-4">
            {{ contentUri }}
          </p>
          <v-progress-linear
            v-if="contentLoading"
            indeterminate
            color="primary"
            :aria-label="t('loading')"
          />
          <v-alert
            v-if="contentError"
            type="error"
            variant="tonal"
            role="alert"
            >{{ contentError }}</v-alert
          >
          <pre v-else-if="!contentLoading" class="retrieval-content pa-4">{{ content }}</pre>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn
            variant="tonal"
            @click="
              contentDialog = false;
              contentRequest.cancel();
            "
          >{{ t("close") }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </section>
</template>

<style scoped>
.retrieval {
  container-type: inline-size;
}

.retrieval-form {
  padding: 20px;
}

.retrieval-query {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(100px, auto);
  gap: 12px;
  margin-bottom: 12px;
}

.retrieval-controls {
  display: grid;
  grid-template-columns: minmax(200px, auto) 2fr 1.1fr 0.75fr;
  gap: 12px 24px;
  color: var(--haulbot-sub);
  font-size: 13px;
}

.retrieval-controls > div {
  min-width: 0;
  display: grid;
  gap: 6px;
  align-items: center;
}

.retrieval-modes {
  padding: 3px;
  background: var(--haulbot-subtle);
  border: 1px solid var(--haulbot-line);
}

.retrieval-modes .v-btn {
  flex: 1 1 auto;
  border-radius: var(--astrbot-radius-control);
  padding-inline: 10px;
  font-size: 13px;
  line-height: 1.15;
}

.retrieval-modes .v-btn--active {
  background: var(--haulbot-card);
  color: var(--haulbot-blue-ink);
  box-shadow: inset 0 0 0 1px var(--haulbot-line);
}

.retrieval-results {
  padding-inline: 22px;
}

.retrieval-result + .retrieval-result .result-row {
  border-top: 1px solid var(--haulbot-line);
}

.result-row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: start;
  gap: 14px;
  padding: 16px 4px 20px;
  line-height: 1.5;
  font-size: 14px;
}

.result-copy {
  overflow-wrap: anywhere;
}

.result-copy strong {
  color: var(--haulbot-ink);
  font-size: 15px;
}

.result-actions {
  display: flex;
  flex-direction: column;
  gap: 16px;
  align-items: flex-end;
  font-size: 13px;
}

.result-copy p, .retrieval-content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.retrieval-content {
  max-height: 56vh;
  overflow: auto;
  border-radius: var(--astrbot-radius-control);
  background: var(--haulbot-subtle);
  color: var(--haulbot-text);
  font: inherit;
  line-height: 1.7;
}

@container (max-width: 790px) {
  .retrieval-controls {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@container (max-width: 580px) {
  .retrieval-controls {
    grid-template-columns: minmax(0, 1fr);
  }

  .retrieval-results {
    padding-inline: 12px;
  }

  .result-row {
    grid-template-columns: auto minmax(0, 1fr);
    gap: 10px;
  }

  .result-actions {
    grid-column: 2;
    flex-direction: row;
    justify-content: space-between;
    align-items: center;
  }
}
</style>
