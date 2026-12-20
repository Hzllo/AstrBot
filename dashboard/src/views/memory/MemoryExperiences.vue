<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { getAuthSession } from "@/api/http";
import {
  memoryApi,
  type MemoryExperience,
  type MemoryExperienceDetail,
} from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import {
  appendMemoryPage,
  displayMemoryPath,
  memoryRoots,
  createMemoryRequest,
  memoryData,
  memoryError,
} from "./memoryState";

const session = getAuthSession();
const { tm: t } = useModuleI18n("features/memory");
const props = defineProps<{ userRoot?: string | null }>();
const roots = computed(() => memoryRoots(props.userRoot, t));
const show = (uri: string) => displayMemoryPath(uri, roots.value);
const items = ref<MemoryExperience[]>([]);
const detail = ref<MemoryExperienceDetail>();
const selected = ref("");
const loading = ref(false);
const hasMore = ref(false);
let offset = 0;
const detailLoading = ref(false);
const error = ref("");
const detailError = ref("");
const sourceDialog = ref(false);
const sourceContent = ref("");
const sourceUri = ref("");
const sourceLoading = ref(false);
const sourceError = ref("");
const listRequest = createMemoryRequest(session);
const detailRequest = createMemoryRequest(session);
const sourceRequest = createMemoryRequest(session);
async function load(append = false) {
  const nextOffset = append ? offset + 50 : 0;
  const signal = listRequest.start();
  loading.value = true;
  error.value = "";
  try {
    const data = memoryData(
      await memoryApi.experiences(signal, nextOffset, session),
    );
    if (listRequest.current(signal)) {
      items.value = append
        ? appendMemoryPage(items.value, data.items)
        : data.items;
      hasMore.value = data.has_more;
      offset = nextOffset;
    }
  } catch (err) {
    if (listRequest.current(signal))
      error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (listRequest.current(signal)) loading.value = false;
  }
}
async function select(item: MemoryExperience) {
  const signal = detailRequest.start();
  detailLoading.value = true;
  detailError.value = "";
  detail.value = undefined;
  selected.value = item.uri;
  try {
    const data = memoryData(
      await memoryApi.experience(item.uri, signal, session),
    );
    if (detailRequest.current(signal)) detail.value = data;
  } catch (err) {
    if (detailRequest.current(signal))
      detailError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (detailRequest.current(signal)) detailLoading.value = false;
  }
}
async function openSource(uri: string) {
  const signal = sourceRequest.start();
  sourceDialog.value = true;
  sourceUri.value = show(uri);
  sourceContent.value = "";
  sourceError.value = "";
  sourceLoading.value = true;
  try {
    const data = memoryData(await memoryApi.file(uri, signal, session));
    if (sourceRequest.current(signal)) sourceContent.value = data.content;
  } catch (err) {
    if (sourceRequest.current(signal))
      sourceError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (sourceRequest.current(signal)) sourceLoading.value = false;
  }
}
onMounted(() => void load());
onBeforeUnmount(() => {
  listRequest.cancel();
  detailRequest.cancel();
  sourceRequest.cancel();
});
</script>

<template>
  <section>
    <div class="d-flex align-start ga-3 mb-4">
      <p class="text-body-2 text-medium-emphasis flex-grow-1">
        {{ t("experiences.description") }}
      </p>
      <v-btn prepend-icon="mdi-refresh" variant="text" @click="load()">{{
        t("refresh")
      }}</v-btn>
    </div>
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
    <v-card
      v-if="!loading && !error && !items.length"
      variant="outlined"
      class="pa-8 text-center"
    >
      <v-icon
        icon="mdi-lightbulb-outline"
        size="40"
        color="secondary"
        class="mb-4"
      />
      <h2 class="text-h4 mb-2">{{ t("experiences.empty") }}</h2>
      <p class="text-medium-emphasis">{{ t("experiences.emptyHint") }}</p>
    </v-card>
    <div v-else class="experience-columns">
      <v-list lines="two" bg-color="transparent" class="experience-list">
        <v-list-item
          v-for="item in items"
          :key="item.uri"
          :title="item.name"
          :subtitle="item.description || show(item.uri)"
          :active="selected === item.uri"
          color="primary"
          rounded="control"
          @click="select(item)"
        />
        <v-btn
          v-if="hasMore"
          block
          variant="tonal"
          :loading="loading"
          class="mt-3"
          @click="load(true)"
          >{{ t("loadMore") }}</v-btn
        >
      </v-list>
      <v-card variant="outlined" class="rounded-lg">
        <v-card-text>
          <v-progress-linear
            v-if="detailLoading"
            indeterminate
            color="primary"
            :aria-label="t('loading')"
          />
          <v-alert
            v-if="detailError"
            type="error"
            variant="tonal"
            role="alert"
            >{{ detailError }}</v-alert
          >
          <template v-if="detail">
            <h2 class="text-h4 mb-2">{{ t("experiences.content") }}</h2>
            <p class="text-caption text-medium-emphasis text-break mb-4">
              {{ show(detail.uri) }}
            </p>
            <pre class="experience-content">{{ detail.content }}</pre>
            <v-divider class="my-5" />
            <h2 class="text-h4 mb-3">{{ t("experiences.outcomes") }}</h2>
            <div
              v-if="detail.outcomes && Object.keys(detail.outcomes).length"
              class="d-flex flex-wrap ga-2 mb-4"
            >
              <v-chip
                v-for="(count, outcome) in detail.outcomes"
                :key="outcome"
                variant="tonal"
                >{{ t(`outcomes.${outcome}`) }} · {{ count }}</v-chip
              >
            </div>
            <p v-else class="text-body-2 text-medium-emphasis mb-4">
              {{ t("experiences.noOutcomes") }}
            </p>
            <h2 class="text-h4 mb-3">{{ t("experiences.trajectories") }}</h2>
            <v-list
              v-if="detail.trajectories.length"
              lines="two"
              bg-color="transparent"
            >
              <v-list-item
                v-for="trajectory in detail.trajectories"
                :key="trajectory.uri"
                :title="trajectory.name"
                :subtitle="show(trajectory.uri)"
                prepend-icon="mdi-file-link-outline"
                @click="openSource(trajectory.uri)"
              />
            </v-list>
            <p v-else class="text-body-2 text-medium-emphasis">
              {{ t("experiences.noTrajectories") }}
            </p>
          </template>
          <p
            v-else-if="!detailLoading && !detailError"
            class="text-medium-emphasis text-center py-10"
          >
            {{ t("experiences.select") }}
          </p>
        </v-card-text>
      </v-card>
    </div>
    <v-dialog
      v-model="sourceDialog"
      max-width="900"
      aria-labelledby="memory-trajectory-title"
      @after-leave="sourceRequest.cancel()"
    >
      <v-card>
        <v-card-title
          id="memory-trajectory-title"
          class="text-h3 pa-4 pb-0 pl-6"
          >{{ t("experiences.source") }}</v-card-title
        >
        <v-card-text class="pt-5">
          <p class="text-caption text-medium-emphasis mb-4 text-break">
            {{ sourceUri }}
          </p>
          <v-progress-linear
            v-if="sourceLoading"
            indeterminate
            color="primary"
          />
          <v-alert
            v-if="sourceError"
            type="error"
            variant="tonal"
            role="alert"
            >{{ sourceError }}</v-alert
          >
          <pre v-else class="experience-content">{{ sourceContent }}</pre>
        </v-card-text>
        <v-card-actions class="pa-4"
          ><v-spacer /><v-btn variant="text" @click="sourceDialog = false">{{
            t("close")
          }}</v-btn></v-card-actions
        >
      </v-card>
    </v-dialog>
  </section>
</template>

<style scoped>
.experience-columns {
  display: grid;
  grid-template-columns: minmax(220px, 1fr) minmax(0, 2fr);
  gap: 20px;
}
.experience-content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: inherit;
  line-height: 1.7;
  max-height: 60vh;
  overflow: auto;
}
.experience-list {
  padding: 0;
}
.experience-list :deep(.v-list-item) {
  margin-bottom: 8px;
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
}
@media (max-width: 800px) {
  .experience-columns {
    grid-template-columns: 1fr;
  }
}
</style>
