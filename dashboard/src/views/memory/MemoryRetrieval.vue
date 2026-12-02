<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";
import {
  memoryApi,
  type MemoryRetrievalInput,
  type MemoryRetrievalItem,
} from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { createMemoryRequest, memoryData, memoryError } from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const modes = ["find", "search", "grep", "glob"] as const;
const mode = ref<MemoryRetrievalInput["mode"]>("find");
const query = ref("");
const uri = ref("");
const contextType = ref<MemoryRetrievalInput["context_type"]>("all");
const limit = ref(20);
const caseInsensitive = ref(false);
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
const requests = createMemoryRequest();
const contentRequest = createMemoryRequest();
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
      await memoryApi.retrieve(
        {
          mode: mode.value,
          query: query.value.trim(),
          uri: uri.value.trim() || undefined,
          context_type: contextType.value,
          limit: count,
          case_insensitive: mode.value === "grep" && caseInsensitive.value,
        },
        signal,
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
async function openContent(item: MemoryRetrievalItem) {
  const signal = contentRequest.start();
  contentDialog.value = true;
  contentUri.value = item.uri;
  content.value = "";
  contentError.value = "";
  contentLoading.value = true;
  try {
    const data = memoryData(await memoryApi.file(item.uri, signal));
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
  <section>
    <p class="text-body-2 text-medium-emphasis mb-4">
      {{ t("retrieval.description") }}
    </p>
    <v-card variant="outlined" class="rounded-lg mb-5">
      <v-card-text>
        <form @submit.prevent="retrieve">
          <v-btn-toggle
            v-model="mode"
            mandatory
            divided
            variant="outlined"
            color="primary"
            class="mb-3"
            :aria-label="t('retrieval.mode')"
            :disabled="loading"
          >
            <v-btn v-for="item in modes" :key="item" :value="item">{{
              item
            }}</v-btn>
          </v-btn-toggle>
          <p class="text-body-2 text-medium-emphasis mb-4">
            {{ t(`retrieval.modeHints.${mode}`) }}
          </p>
          <v-text-field
            v-model="query"
            :label="t(`retrieval.queryLabels.${mode}`)"
            variant="outlined"
            :disabled="loading"
            required
            autofocus
          />
          <div class="retrieval-controls">
            <v-text-field
              v-model="uri"
              :label="t('retrieval.scope')"
              :placeholder="t('retrieval.allScopes')"
              variant="outlined"
              :disabled="loading"
            />
            <v-select
              v-model="contextType"
              :items="contextOptions"
              :label="t('retrieval.context')"
              variant="outlined"
              :disabled="loading"
            />
            <v-text-field
              v-model.number="limit"
              :label="t('retrieval.limit')"
              type="number"
              min="1"
              max="100"
              step="1"
              variant="outlined"
              :disabled="loading"
            />
          </div>
          <div class="d-flex align-center flex-wrap ga-3">
            <v-checkbox
              v-if="mode === 'grep'"
              v-model="caseInsensitive"
              :label="t('retrieval.caseInsensitive')"
              hide-details
              density="compact"
              :disabled="loading"
            />
            <v-spacer />
            <v-btn
              type="submit"
              color="primary"
              variant="tonal"
              prepend-icon="mdi-magnify"
              :loading="loading"
              :disabled="!query.trim()"
              >{{ t("retrieval.submit") }}</v-btn
            >
          </div>
        </form>
      </v-card-text>
    </v-card>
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
      <p class="text-body-2 text-medium-emphasis mb-3" role="status">
        {{ t("retrieval.resultCount", { shown: items.length, total }) }}
      </p>
      <v-card
        v-if="!items.length"
        variant="outlined"
        class="pa-8 text-center text-medium-emphasis"
        >{{ t("files.noResults") }}</v-card
      >
      <v-list v-else bg-color="transparent" class="retrieval-results">
        <v-list-item
          v-for="(item, index) in items"
          :key="`${item.uri}:${item.line ?? index}`"
          :title="item.name"
          :subtitle="item.uri"
          class="mb-3 rounded-lg"
          @click="openContent(item)"
        >
          <div class="d-flex flex-wrap ga-2 mt-3 mb-2">
            <v-chip size="x-small" variant="tonal">{{
              t(`retrieval.contextTypes.${item.context_type}`)
            }}</v-chip>
            <v-chip
              v-if="Number.isFinite(item.score)"
              size="x-small"
              variant="tonal"
              >{{
                t("retrieval.score", { score: Number(item.score).toFixed(3) })
              }}</v-chip
            >
            <span
              v-if="item.line != null"
              class="text-caption text-medium-emphasis"
              >{{ t("retrieval.line", { line: item.line }) }}</span
            >
          </div>
          <p v-if="item.abstract" class="text-body-2 retrieval-abstract">
            {{ item.abstract }}
          </p>
          <pre v-if="item.match" class="retrieval-match mt-2">{{
            item.match
          }}</pre>
          <template #append
            ><v-icon icon="mdi-chevron-right" aria-hidden="true"
          /></template>
        </v-list-item>
      </v-list>
    </template>
    <v-card
      v-else-if="!loading && !error"
      variant="outlined"
      class="pa-8 text-center text-medium-emphasis"
      >{{ t("retrieval.empty") }}</v-card
    >
    <v-dialog
      v-model="contentDialog"
      max-width="960"
      aria-labelledby="memory-retrieval-content"
      @update:model-value="!$event && contentRequest.cancel()"
    >
      <v-card>
        <v-card-title
          id="memory-retrieval-content"
          class="text-h3 pa-4 pb-0 pl-6"
          >{{ t("retrieval.content") }}</v-card-title
        >
        <v-card-text class="pt-5">
          <p class="text-caption text-medium-emphasis text-break mb-3">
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
          <pre v-else-if="!contentLoading" class="retrieval-content">{{
            content
          }}</pre>
        </v-card-text>
        <v-card-actions class="pa-4"
          ><v-spacer /><v-btn
            variant="text"
            @click="
              contentDialog = false;
              contentRequest.cancel();
            "
            >{{ t("close") }}</v-btn
          ></v-card-actions
        >
      </v-card>
    </v-dialog>
  </section>
</template>

<style scoped>
.retrieval-controls {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(140px, 1fr) minmax(110px, 0.6fr);
  gap: 16px;
}
.retrieval-results :deep(.v-list-item) {
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  padding: 16px;
}
.retrieval-results :deep(.v-list-item-subtitle) {
  white-space: normal;
  overflow-wrap: anywhere;
}
.retrieval-abstract,
.retrieval-match,
.retrieval-content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.retrieval-match {
  color: rgb(var(--v-theme-primary));
  font-size: 0.8rem;
}
.retrieval-content {
  max-height: 65vh;
  overflow-y: auto;
}
@media (max-width: 700px) {
  .retrieval-controls {
    grid-template-columns: 1fr;
    gap: 0;
  }
}
</style>
