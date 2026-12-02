<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useTheme } from "vuetify";
import VueApexCharts from "vue3-apexcharts";
import type { ApexOptions } from "apexcharts";
import { memoryApi, type MemoryStats } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import {
  createMemoryRequest,
  memoryActivityCells,
  memoryData,
  memoryError,
} from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const theme = useTheme();
const stats = ref<MemoryStats>();
const loading = ref(false);
const error = ref("");
const requests = createMemoryRequest();
const number = (value: number) => new Intl.NumberFormat().format(value);
const days = computed(() => stats.value?.daily_usage.items || []);
const activity = computed(() =>
  stats.value ? memoryActivityCells(stats.value.activity) : [],
);
const activityMax = computed(() =>
  Math.max(1, ...activity.value.map((day) => day.count || 0)),
);
const activityTotal = computed(() =>
  activity.value.reduce((total, day) => total + (day.count || 0), 0),
);
const series = computed(() => [
  { name: t("stats.vlmInput"), data: days.value.map((day) => day.vlm_input) },
  { name: t("stats.vlmOutput"), data: days.value.map((day) => day.vlm_output) },
  {
    name: t("stats.embeddingInput"),
    data: days.value.map((day) => day.embedding_input),
  },
]);
const chartOptions = computed<ApexOptions>(() => ({
  chart: {
    type: "area",
    background: "transparent",
    fontFamily: "inherit",
    toolbar: { show: false },
    zoom: { enabled: false },
    animations: { enabled: false },
  },
  theme: { mode: theme.global.current.value.dark ? "dark" : "light" },
  colors: [
    theme.global.current.value.colors.primary,
    theme.global.current.value.colors.secondary,
    theme.global.current.value.colors.success,
  ],
  stroke: { curve: "straight", width: 2 },
  dataLabels: { enabled: false },
  fill: { type: "solid", opacity: 0.1 },
  legend: { position: "top", horizontalAlign: "left" },
  xaxis: {
    categories: days.value.map((day) => day.date),
    labels: {
      formatter: (value: string | number | undefined) =>
        String(value ?? "").slice(5),
    },
  },
  yaxis: { min: 0, labels: { formatter: (value: number) => number(value) } },
  tooltip: {
    theme: theme.global.current.value.dark ? "dark" : "light",
    x: {
      formatter: (_, options) => days.value[options.dataPointIndex]?.date || "",
    },
  },
  noData: { text: t("stats.noRecords") },
}));
function activityLevel(count: number | null) {
  if (count === null) return "missing";
  if (!count) return "0";
  return String(Math.min(4, Math.ceil((count / activityMax.value) * 4)));
}
async function load() {
  const signal = requests.start();
  loading.value = true;
  error.value = "";
  try {
    const data = memoryData(await memoryApi.stats(signal));
    if (requests.current(signal)) stats.value = data;
  } catch (err) {
    if (requests.current(signal))
      error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (requests.current(signal)) loading.value = false;
  }
}
onMounted(() => void load());
onBeforeUnmount(() => requests.cancel());
</script>

<template>
  <section>
    <div class="d-flex align-start ga-3 mb-4">
      <div class="flex-grow-1">
        <p class="text-body-2 text-medium-emphasis">
          {{ t("stats.description") }}
        </p>
        <p v-if="stats" class="text-caption text-medium-emphasis mt-1">
          {{ t("stats.timezone", { timezone: stats.timezone }) }}
        </p>
      </div>
      <v-btn
        variant="text"
        prepend-icon="mdi-refresh"
        :loading="loading"
        @click="load"
        >{{ t("refresh") }}</v-btn
      >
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
    <v-alert
      v-if="stats && !stats.enabled"
      type="info"
      variant="tonal"
      class="mb-4"
      >{{ t("stats.disabled") }}</v-alert
    >
    <template v-if="stats?.summary">
      <div class="memory-stat-grid mb-5">
        <v-card variant="outlined" class="rounded-lg">
          <v-card-text>
            <h2 class="text-h5 text-medium-emphasis mb-2">
              {{ t("stats.contexts") }}
            </h2>
            <div class="text-h2 mb-3">
              {{ number(stats.summary.context_counts.total) }}
            </div>
            <dl class="memory-stat-details">
              <div>
                <dt>{{ t("stats.files") }}</dt>
                <dd>{{ number(stats.summary.context_counts.files) }}</dd>
              </div>
              <div>
                <dt>{{ t("stats.skills") }}</dt>
                <dd>{{ number(stats.summary.context_counts.skills) }}</dd>
              </div>
              <div>
                <dt>{{ t("stats.memories") }}</dt>
                <dd>{{ number(stats.summary.context_counts.memories) }}</dd>
              </div>
            </dl>
          </v-card-text>
        </v-card>
        <v-card variant="outlined" class="rounded-lg">
          <v-card-text>
            <h2 class="text-h5 text-medium-emphasis mb-2">
              {{ t("stats.todayTokens") }}
            </h2>
            <div class="text-h2 mb-3">
              {{ number(stats.summary.today_tokens.total) }}
            </div>
            <dl class="memory-stat-details">
              <div>
                <dt>{{ t("stats.vlmInput") }}</dt>
                <dd>{{ number(stats.summary.today_tokens.vlm_input) }}</dd>
              </div>
              <div>
                <dt>{{ t("stats.vlmOutput") }}</dt>
                <dd>{{ number(stats.summary.today_tokens.vlm_output) }}</dd>
              </div>
              <div>
                <dt>{{ t("stats.embeddingInput") }}</dt>
                <dd>
                  {{ number(stats.summary.today_tokens.embedding_input) }}
                </dd>
              </div>
            </dl>
          </v-card-text>
        </v-card>
        <v-card variant="outlined" class="rounded-lg">
          <v-card-text>
            <h2 class="text-h5 text-medium-emphasis mb-2">
              {{ t("stats.todayRetrievals") }}
            </h2>
            <div class="text-h2 mb-3">
              {{ number(stats.summary.today_retrievals.total) }}
            </div>
            <dl class="memory-stat-details">
              <div>
                <dt>find</dt>
                <dd>{{ number(stats.summary.today_retrievals.find) }}</dd>
              </div>
              <div>
                <dt>search</dt>
                <dd>{{ number(stats.summary.today_retrievals.search) }}</dd>
              </div>
            </dl>
          </v-card-text>
        </v-card>
      </div>
    </template>
    <v-card
      v-else-if="stats && !loading"
      variant="outlined"
      class="rounded-lg pa-8 text-center text-medium-emphasis mb-5"
      >{{ t("stats.noRecords") }}</v-card
    >
    <v-card variant="outlined" class="rounded-lg mb-5">
      <v-card-text>
        <h2 class="text-h4 mb-3">{{ t("stats.tokenTrend") }}</h2>
        <template v-if="stats?.enabled && days.length">
          <VueApexCharts
            type="area"
            height="280"
            :options="chartOptions"
            :series="series"
            :aria-label="t('stats.tokenTrend')"
          />
          <details class="mt-3">
            <summary>{{ t("stats.viewData") }}</summary>
            <v-table density="compact" class="mt-3">
              <thead>
                <tr>
                  <th scope="col">{{ t("stats.date") }}</th>
                  <th scope="col">{{ t("stats.vlmInput") }}</th>
                  <th scope="col">{{ t("stats.vlmOutput") }}</th>
                  <th scope="col">{{ t("stats.embeddingInput") }}</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="day in days" :key="day.date">
                  <th scope="row">{{ day.date }}</th>
                  <td>{{ number(day.vlm_input) }}</td>
                  <td>{{ number(day.vlm_output) }}</td>
                  <td>{{ number(day.embedding_input) }}</td>
                </tr>
              </tbody>
            </v-table>
          </details>
        </template>
        <p v-else class="py-8 text-center text-medium-emphasis">
          {{ t("stats.noRecords") }}
        </p>
      </v-card-text>
    </v-card>
    <v-card variant="outlined" class="rounded-lg">
      <v-card-text>
        <div class="d-flex flex-wrap justify-space-between ga-2 mb-4">
          <h2 class="text-h4">{{ t("stats.activity") }}</h2>
          <span
            v-if="stats?.enabled && stats.activity.items.length"
            class="text-body-2 text-medium-emphasis"
            >{{
              t("stats.activityTotal", { count: number(activityTotal) })
            }}</span
          >
        </div>
        <template v-if="stats?.enabled && stats.activity.items.length">
          <p class="text-caption text-medium-emphasis mb-3">
            {{ stats.activity.start_date }} — {{ stats.activity.end_date }}
          </p>
          <div class="memory-activity-scroll">
            <div class="memory-activity" :aria-label="t('stats.activity')">
              <span
                v-for="day in activity"
                :key="day.date"
                class="memory-activity-day"
                :data-level="activityLevel(day.count)"
                role="img"
                :title="`${day.date}: ${
                  day.count === null ? t('stats.noRecords') : number(day.count)
                }`"
                :aria-label="`${day.date}: ${
                  day.count === null ? t('stats.noRecords') : number(day.count)
                }`"
              />
            </div>
          </div>
          <div
            class="d-flex align-center justify-end ga-2 mt-3 text-caption text-medium-emphasis"
          >
            <span>{{ t("stats.less") }}</span
            ><span
              v-for="level in [0, 1, 2, 3, 4]"
              :key="level"
              class="memory-activity-day"
              :data-level="level"
              aria-hidden="true"
            /><span>{{ t("stats.more") }}</span>
          </div>
        </template>
        <p v-else class="py-8 text-center text-medium-emphasis">
          {{ t("stats.noRecords") }}
        </p>
      </v-card-text>
    </v-card>
  </section>
</template>

<style scoped>
.memory-stat-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}
.memory-stat-details > div {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-top: 5px;
}
.memory-stat-details dt {
  color: rgba(var(--v-theme-on-surface), 0.65);
}
.memory-stat-details dd {
  font-variant-numeric: tabular-nums;
}
.memory-activity-scroll {
  overflow-x: auto;
  padding-bottom: 4px;
}
.memory-activity {
  display: grid;
  grid-auto-flow: column;
  grid-template-rows: repeat(7, 13px);
  grid-auto-columns: 13px;
  gap: 4px;
  width: max-content;
}
.memory-activity-day {
  display: inline-block;
  flex-shrink: 0;
  width: 13px;
  height: 13px;
  border-radius: 3px;
  background: rgba(var(--v-theme-primary), 0.08);
}
.memory-activity-day[data-level="missing"] {
  background: transparent;
  border: 1px dashed rgba(var(--v-theme-on-surface), 0.15);
}
.memory-activity-day[data-level="1"] {
  background: rgba(var(--v-theme-primary), 0.3);
}
.memory-activity-day[data-level="2"] {
  background: rgba(var(--v-theme-primary), 0.5);
}
.memory-activity-day[data-level="3"] {
  background: rgba(var(--v-theme-primary), 0.75);
}
.memory-activity-day[data-level="4"] {
  background: rgb(var(--v-theme-primary));
}
@media (max-width: 800px) {
  .memory-stat-grid {
    grid-template-columns: 1fr;
  }
}
</style>
