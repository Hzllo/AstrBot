<template>
  <div class="welcome-page">
    <div class="freight-backdrop" aria-hidden="true">
      <div class="freight-map"></div>
    </div>
    <header class="overview-header">
      <div>
        <div class="overview-brandline">
          <span class="overview-brand"><img src="/haulbot-mark.png" alt="" aria-hidden="true" />HaulGo {{ tm('hero.technology') }}</span>
          <span class="overview-positioning">{{ tm('hero.positioning') }}</span>
        </div>
        <h1 class="overview-greeting">{{ tm('hero.title') }}</h1>
        <p class="overview-intro">{{ tm('hero.description') }}</p>
      </div>
      <OverviewStatus />
    </header>

    <TmsAccountCard />
    <TmsProviderNotice />
    <MemoryNotice />

    <v-alert v-if="statsFailed" type="warning" variant="tonal" class="mb-4">
      {{ tm('metrics.loadFailed') }}
      <template #append><v-btn variant="text" :loading="statsLoading" @click="loadOverview">{{ tm('health.refresh') }}</v-btn></template>
    </v-alert>
    <h2 class="overview-section-title">{{ tm('metrics.title') }}</h2>
    <section class="metrics-grid" :aria-label="tm('metrics.title')" :aria-busy="statsLoading">
      <article v-for="metric in metrics" :key="metric.key" class="metric-card" :class="`metric-card--${metric.tone}`">
        <div class="metric-icon"><v-icon size="24">{{ metric.icon }}</v-icon></div>
        <div class="metric-content">
          <h2 class="metric-label">{{ tm(`metrics.${metric.key}`) }}</h2>
          <div class="metric-value" :title="metric.exact">{{ metric.value }}</div>
          <div class="metric-comparison">
            <span :class="metric.direction ? 'text-success' : 'text-medium-emphasis'">
              <v-icon v-if="metric.direction" size="18">{{ metric.direction > 0 ? 'mdi-arrow-up' : 'mdi-arrow-down' }}</v-icon>
              {{ metric.change }}
            </span>
            <span class="text-medium-emphasis">{{ tm('metrics.vsYesterday') }}</span>
          </div>
        </div>
      </article>
    </section>

    <OverviewSystemStats :system="overview?.system" :system-unavailable="statsFailed" />

    <div v-if="onboardingLoaded && onboardingSteps.some(step => !step.completed)" class="overview-panels">
      <section class="overview-panel">
        <div class="panel-header">
          <div class="panel-icon"><v-icon size="22">mdi-rocket-launch-outline</v-icon></div>
          <div class="panel-heading">
            <h2>{{ tm('onboard.title') }}</h2>
            <p>{{ tm('onboard.subtitle') }}</p>
          </div>
        </div>
        <ol class="onboarding-steps">
          <li v-for="(step, index) in onboardingSteps" :key="step.key" class="onboarding-step">
            <div class="step-marker" :class="{ 'step-marker--completed': step.completed }">
              <v-icon v-if="step.completed" size="16">mdi-check</v-icon>
              <span v-else>{{ index + 1 }}</span>
            </div>
            <div class="step-copy">
              <h3>{{ tm(`onboard.${step.key}Title`) }}</h3>
              <p>{{ tm(`onboard.${step.key}Desc`) }}</p>
            </div>
            <v-btn :color="step.completed ? 'success' : 'primary'" variant="tonal" rounded="pill" size="small"
              :prepend-icon="step.completed ? 'mdi-check' : undefined" :append-icon="step.completed ? undefined : 'mdi-arrow-right'"
              :loading="step.key === 'step2' && loadingPlatformDialog" @click="step.action">
              {{ tm(step.completed ? 'onboard.completed' : 'onboard.configure') }}
            </v-btn>
          </li>
        </ol>
      </section>
    </div>


    <v-dialog v-model="showComputerAccessDialog" max-width="540">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ tm('onboard.step3Title') }}</v-card-title>
        <v-card-text class="pa-6">
          <p class="text-body-2 text-medium-emphasis mb-5">{{ tm('onboard.step3Desc') }}</p>
          <v-select v-model="computerAccessRuntime" :items="computerAccessOptions" item-title="title" item-value="value"
            :label="tm('onboard.step3SelectLabel')" :loading="savingComputerAccess" :disabled="savingComputerAccess"
            hide-details density="comfortable" variant="outlined" />
          <v-btn variant="text" color="primary" class="mt-3" @click="showComputerAccessHelpDialog = true">{{ tm('onboard.learnMore') }}</v-btn>
        </v-card-text>
        <v-card-actions class="px-6 pb-4">
          <v-spacer />
          <v-btn variant="tonal" color="primary" @click="showComputerAccessDialog = false">{{ tm('onboard.step3HelpClose') }}</v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>

    <AddNewPlatform v-model:show="showAddPlatformDialog" :metadata="platformMetadata" :config_data="platformConfigData"
      @refresh-config="loadPlatformConfigBase" />
    <v-dialog v-model="showComputerAccessHelpDialog" max-width="640">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6">
          {{ tm('onboard.step3HelpTitle') }}
        </v-card-title>
        <v-card-text>
          <ol class="computer-access-help-list">
            <li>{{ tm('onboard.step3HelpItem1') }}</li>
            <li>{{ tm('onboard.step3HelpItem2') }}</li>
            <li>{{ tm('onboard.step3HelpItem3') }}</li>
          </ol>
        </v-card-text>
        <v-card-actions class="px-6 pb-4">
          <v-spacer />
          <v-btn color="primary" variant="text" @click="showComputerAccessHelpDialog = false">
            {{ tm('onboard.step3HelpClose') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted, onUnmounted } from 'vue';
import OverviewStatus from '@/components/overview/OverviewStatus.vue';
import OverviewSystemStats from '@/components/overview/OverviewSystemStats.vue';
import TmsAccountCard from '@/components/overview/TmsAccountCard.vue';
import TmsProviderNotice from '@/components/overview/TmsProviderNotice.vue';
import MemoryNotice from '@/components/overview/MemoryNotice.vue';
import type { StatsDailyUsage, StatsSystemResources as SystemStats } from '@/api/generated/openapi-v1';
import AddNewPlatform from '@/components/platform/AddNewPlatform.vue';
import { configProfileApi, systemConfigApi, statsApi } from '@/api/v1';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import { useToast } from '@/utils/toast';

type StepState = 'pending' | 'completed' | 'skipped';
type ComputerAccessRuntime = 'local' | 'none';

const { tm } = useModuleI18n('features/welcome');
const { locale } = useI18n();
const { success: showSuccess, error: showError } = useToast();

const showComputerAccessDialog = ref(false);
const overview = ref<{ daily_usage: { today: StatsDailyUsage; yesterday: StatsDailyUsage }; system: SystemStats } | null>(null);
const statsLoading = ref(false);
const statsFailed = ref(false);
let overviewTimer: ReturnType<typeof setInterval>;
const metrics = computed(() => [
  { key: 'tokens' as const, icon: 'mdi-layers-triple-outline', tone: 'primary' },
  { key: 'messages' as const, icon: 'mdi-chat-outline', tone: 'info' },
  { key: 'active_sessions' as const, icon: 'mdi-account-multiple-outline', tone: 'success' },
].map(metric => {
  const current = overview.value?.daily_usage.today[metric.key];
  const previous = overview.value?.daily_usage.yesterday[metric.key];
  const delta = current !== undefined && previous !== undefined ? current - previous : 0;
  const percentage = previous ? delta / previous * 100 : null;
  return {
    ...metric,
    exact: current?.toLocaleString(locale.value),
    value: current === undefined ? '—' : new Intl.NumberFormat(locale.value, {
      notation: metric.key === 'tokens' && current >= 100000 ? 'compact' : 'standard',
      maximumFractionDigits: 2,
    }).format(current),
    direction: delta === 0 ? 0 : Math.sign(delta),
    change: current === undefined ? '—' : percentage !== null
      ? `${percentage > 0 ? '+' : ''}${percentage.toLocaleString(locale.value, { maximumFractionDigits: 1 })}%`
      : delta > 0 ? tm('metrics.newActivity') : '0%',
  };
}));
const onboardingSteps = computed(() => [
  { key: 'step2', completed: platformStepState.value === 'completed', action: openPlatformDialog },
  { key: 'step3', completed: computerAccessStepState.value === 'completed', action: () => { showComputerAccessDialog.value = true; } },
]);

async function loadOverview() {
  if (statsLoading.value) return;
  statsLoading.value = true;
  try {
    const response = await statsApi.get(undefined, 'daily_usage,system');
    if (response.data.status !== 'ok') throw new Error(response.data.message || 'Failed to load overview');
    overview.value = response.data.data;
    statsFailed.value = false;
  } catch (error) {
    statsFailed.value = true;
    console.error('Failed to load overview metrics:', error);
  } finally {
    statsLoading.value = false;
  }
}

const showAddPlatformDialog = ref(false);
const onboardingLoaded = ref(false);
const showComputerAccessHelpDialog = ref(false);
const loadingPlatformDialog = ref(false);

const platformMetadata = ref<Record<string, any>>({});
const platformConfigData = ref<Record<string, any>>({});
const platformCountBeforeOpen = ref(0);

const platformStepState = ref<StepState>('pending');
const computerAccessStepState = ref<StepState>('pending');
const computerAccessRuntime = ref<ComputerAccessRuntime>('none');
const savedComputerAccessRuntime = ref<ComputerAccessRuntime>('none');
const savingComputerAccess = ref(false);
async function loadPlatformConfigBase() {
  const res = await systemConfigApi.runtime();
  if (res.data.status !== 'ok') throw new Error(res.data.message || tm('onboard.platformLoadFailed'));
  const payload = (res.data.data || {}) as any;
  platformMetadata.value = payload.metadata || {};
  platformConfigData.value = payload.config || {};
}

async function fetchDefaultConfig() {
  const res = await configProfileApi.get('default');
  if (res.data.status !== 'ok') throw new Error(res.data.message || tm('onboard.computerAccessLoadFailed'));
  return (res.data?.data as any)?.config || {};
}

function normalizeComputerAccessRuntime(runtime: unknown): ComputerAccessRuntime {
  return runtime === 'local' || runtime === 'sandbox' ? 'local' : 'none';
}

function syncComputerAccessRuntime(configData: any) {
  const providerSettings = configData?.provider_settings || {};
  const currentRuntime = providerSettings?.computer_use_runtime;
  const normalizedRuntime = normalizeComputerAccessRuntime(currentRuntime);

  computerAccessRuntime.value = normalizedRuntime;
  savedComputerAccessRuntime.value = normalizedRuntime;
  computerAccessStepState.value =
    currentRuntime === 'local' || currentRuntime === 'none' || currentRuntime === 'sandbox'
      ? 'completed'
      : 'pending';
}

const computerAccessOptions = computed(() => [
  { title: tm('onboard.step3Allow'), value: 'local' },
  { title: tm('onboard.step3Deny'), value: 'none' }
]);

async function saveComputerAccessRuntime() {
  savingComputerAccess.value = true;
  try {
    const configData = await fetchDefaultConfig();
    if (!configData.provider_settings) {
      configData.provider_settings = {};
    }

    configData.provider_settings.computer_use_runtime = computerAccessRuntime.value;

    const updateRes = await configProfileApi.update('default', configData);
    if (updateRes.data.status !== 'ok') {
      throw new Error(updateRes.data.message || tm('onboard.computerAccessUpdateFailed'));
    }

    savedComputerAccessRuntime.value = computerAccessRuntime.value;
    computerAccessStepState.value = 'completed';
    showSuccess(
      tm(
        computerAccessRuntime.value === 'local'
          ? 'onboard.computerAccessAllowed'
          : 'onboard.computerAccessDenied'
      )
    );
  } catch (err: any) {
    computerAccessRuntime.value = savedComputerAccessRuntime.value;
    showError(err?.response?.data?.message || err?.message || tm('onboard.computerAccessUpdateFailed'));
  } finally {
    savingComputerAccess.value = false;
  }
}

onMounted(async () => {
  void loadOverview();
  overviewTimer = setInterval(() => { if (!document.hidden) void loadOverview(); }, 30000);

  try {
    await loadPlatformConfigBase();
    if ((platformConfigData.value.platform || []).length > 0) {
      platformStepState.value = 'completed';
    }
  } catch (e) {
    console.error(e);
  }

  try {
    const defaultConfig = await fetchDefaultConfig();
    syncComputerAccessRuntime(defaultConfig);
  } catch (e) {
    console.error(e);
  }
  onboardingLoaded.value = true;
});

onUnmounted(() => clearInterval(overviewTimer));

async function openPlatformDialog() {
  loadingPlatformDialog.value = true;
  try {
    await loadPlatformConfigBase();
    platformCountBeforeOpen.value = (platformConfigData.value.platform || []).length;
    showAddPlatformDialog.value = true;
  } catch (err: any) {
    showError(err?.response?.data?.message || err?.message || tm('onboard.platformLoadFailed'));
  } finally {
    loadingPlatformDialog.value = false;
  }
}

watch(showAddPlatformDialog, async (visible, wasVisible) => {
  if (!wasVisible || visible) return;
  try {
    await loadPlatformConfigBase();
    const newCount = (platformConfigData.value.platform || []).length;
    if (newCount > platformCountBeforeOpen.value) {
      platformStepState.value = 'completed';
    }
  } catch (err: any) {
    showError(err?.response?.data?.message || err?.message || tm('onboard.platformLoadFailed'));
  }
});

watch(computerAccessRuntime, async (value, oldValue) => {
  if (value === oldValue) return;
  if (value === savedComputerAccessRuntime.value) return;
  if (savingComputerAccess.value) return;

  try {
    await saveComputerAccessRuntime();
  } catch {
    computerAccessRuntime.value = savedComputerAccessRuntime.value;
  }
});
</script>

<style scoped>
.welcome-page {
  position: relative;
  isolation: isolate;
  max-width: 1560px;
  margin: 0 auto;
  padding: 28px;
}
.freight-backdrop {
  position: absolute;
  inset: 0 0 auto;
  height: 420px;
  z-index: -1;
  overflow: hidden;
  pointer-events: none;
  border-radius: 24px 24px 0 0;
  background: linear-gradient(110deg, #061e40 4%, transparent 82%),
    linear-gradient(180deg, #071e43, #105096 58%, #89caff);
  mask-image: linear-gradient(#000 42%, transparent);
}
/* Lower 48 cartographic boundaries from US Census Bureau 2017, via us-atlas 3.0.1. */
.freight-map {
  position: absolute;
  right: -2%;
  top: -5%;
  width: max(62%, 540px);
  aspect-ratio: 975 / 610;
  background: url('../components/overview/freight-map.webp') center / contain no-repeat;
  transform: perspective(920px) rotateX(42deg) rotateZ(-6deg);
  transform-origin: center 32%;
  mask-image: linear-gradient(90deg, transparent, black 42%);
}
.freight-map::before, .freight-map::after {
  content: '';
  position: absolute;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: white;
  box-shadow: 0 0 7px 3px #61e4ff;
  offset-path: shape(from 35.2% 44.9%, curve to 65.4% 37% with 50.3% 20%);
  animation: freight-flow 4s infinite;
}
.freight-map::after {
  offset-path: shape(from 49.5% 72.1%, curve to 89.2% 35.4% with 69.4% 22.2%);
  animation-delay: -2s;
}
@keyframes freight-flow {
  0% { offset-distance: 0%; opacity: 0; }
  15%, 85% { opacity: 1; }
  100% { offset-distance: 100%; opacity: 0; }
}
.overview-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 24px; color: white; }
.overview-brandline { display: flex; align-items: center; flex-wrap: wrap; gap: 16px; margin-bottom: 18px; }
.overview-brand { display: inline-flex; align-items: center; gap: 8px; font-size: 18px; font-weight: 800; }
.overview-brand img { width: 22px; height: 22px; }
.overview-positioning { padding-inline-start: 16px; border-inline-start: 1px solid #ffffff50; color: #d4e8ff; font-size: 13px; }
.overview-greeting { font-size: 30px; line-height: 1.3; font-weight: 700; overflow-wrap: anywhere; }
.overview-intro { max-width: 480px; margin-top: 10px; color: #e7f2ff; line-height: 1.7; text-wrap: pretty; }
.overview-section-title { margin-bottom: 12px; font-size: 18px; font-weight: 600; }
.metrics-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-bottom: 20px; }
.metric-card { --metric-color: var(--v-theme-primary); display: flex; flex-direction: row-reverse; justify-content: space-between; align-items: flex-start; gap: 16px; padding: 20px; border-radius: 18px; background: rgba(var(--metric-color), .07); }
.metric-card--info { --metric-color: var(--v-theme-info); }
.metric-card--success { --metric-color: var(--v-theme-success); }
.metric-icon, .panel-icon { display: grid; place-items: center; flex-shrink: 0; width: 44px; height: 44px; border-radius: 50%; background: rgba(var(--metric-color, var(--v-theme-primary)), .09); color: rgb(var(--metric-color, var(--v-theme-primary))); }
.metric-content { min-width: 0; }
.metric-label { font-size: 14px; font-weight: 600; line-height: 1.5; }
.metric-value { font-size: 30px; line-height: 1.25; font-weight: 700; margin: 6px 0; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.metric-comparison { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 13px; }
.overview-panels { display: grid; grid-template-columns: 1fr; gap: 20px; }
.overview-panel { min-width: 0; padding: 20px; }
.welcome-page :is(.metric-card, .overview-panel, .tms-account-card, .system-status-bar) {
  border: 1px solid var(--haulbot-glass-border);
  border-radius: 20px;
  background: var(--haulbot-glass-card);
  backdrop-filter: blur(18px) saturate(135%);
  box-shadow: inset 0 1px 0 var(--haulbot-glass-border), 0 8px 22px #123f6a0c;
}
.metric-card { animation: metric-enter .42s ease-out backwards; }
.metric-card:nth-child(2) { animation-delay: .06s; }
.metric-card:nth-child(3) { animation-delay: .12s; }
@keyframes metric-enter { from { opacity: 0; transform: translateY(8px); } }
@media (prefers-reduced-motion: reduce) {
  .freight-map::before, .freight-map::after { content: none; }
  .metric-card { animation: none; }
}
.panel-header { display: flex; align-items: center; gap: 12px; margin-bottom: 16px; }
.panel-heading { flex: 1; min-width: 0; }
.panel-heading h2 { font-size: 18px; line-height: 1.4; font-weight: 700; }
.panel-heading p, .step-copy p { color: rgba(var(--v-theme-on-surface), .62); font-size: 13px; line-height: 1.6; margin: 4px 0 0; }
.panel-icon { width: 40px; height: 40px; }
.onboarding-steps { list-style: none; padding: 0; margin: 0; }
.onboarding-step { position: relative; display: flex; align-items: center; gap: 12px; padding: 10px 0; min-height: 66px; }
.onboarding-step:not(:last-child)::after { position: absolute; content: ''; top: calc(50% + 13px); bottom: calc(-50% + 13px); left: 13px; width: 2px; background: rgba(var(--v-theme-primary), .13); }
.step-marker { display: grid; place-items: center; flex-shrink: 0; width: 28px; height: 28px; border-radius: 50%; color: rgb(var(--v-theme-on-primary)); background: rgb(var(--v-theme-primary)); font-size: 13px; z-index: 1; }
.step-marker--completed { background: rgb(var(--v-theme-success)); color: #fff; }
.step-copy { flex: 1; min-width: 0; }
.step-copy h3 { font-size: 14px; line-height: 1.5; font-weight: 600; }
.onboarding-step .v-btn { flex-shrink: 0; font-size: 12px; letter-spacing: 0; }
.computer-access-help-list { margin: 0; padding-left: 1.25rem; }
@media (max-width: 1200px) {
  .welcome-page { padding: 24px 20px; }
  .metric-card { padding: 18px; gap: 12px; }
  .metric-icon { width: 40px; height: 40px; }
  .overview-panels { grid-template-columns: 1fr; }
}
@media (max-width: 700px) {
  .welcome-page { padding: 18px 12px; }
  .freight-backdrop { height: 540px; }
  .freight-map { opacity: .4; right: -44%; }
  .overview-brandline { gap: 8px; }
  .overview-positioning { padding: 0; border: 0; }
  .overview-greeting { font-size: 24px; }
  .overview-header { flex-direction: column; align-items: flex-start; gap: 16px; margin-bottom: 20px; }
  .metrics-grid { grid-template-columns: 1fr; gap: 12px; margin-bottom: 20px; }
  .metric-card { padding: 16px; border-radius: 16px; }
  .metric-value { margin: 6px 0; }
  .overview-panel { padding: 16px; border-radius: 16px; }
  .panel-header { flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }
  .panel-heading h2 { font-size: 18px; }
  .onboarding-step { display: grid; grid-template-columns: 28px minmax(0, 1fr); gap: 8px 12px; padding-block: 12px; }
  .onboarding-step .v-btn { grid-column: 2; justify-self: start; }
  .onboarding-step:not(:last-child)::after { top: 40px; bottom: -12px; }
}
</style>
