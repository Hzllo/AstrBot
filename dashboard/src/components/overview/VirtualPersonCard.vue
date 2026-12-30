<template>
  <div v-if="props.compact" class="ms-auto d-flex align-center flex-wrap justify-end ga-2">
    <span v-if="state.error === 'load'" role="alert" class="text-caption text-error">{{ t('errors.load') }}</span>
    <span v-else-if="running" role="status" class="text-caption text-medium-emphasis">{{ inlineProgress }}</span>
    <v-btn type="button" variant="tonal" color="primary"
      :disabled="!state.data?.account.authorized || state.loading || initializing" :aria-busy="initializing"
      :title="t('repair.hint')" @click="reinitialize">
      {{ t(initializing ? 'repair.running' : 'startAgain') }}
    </v-btn>
  </div>
  <section v-else class="virtual-person-card" :class="{ 'virtual-person-card--light': !theme.current.value.dark }">
    <header class="virtual-person-header">
      <div class="virtual-person-heading">
        <v-icon size="24" color="primary" aria-hidden="true">mdi-account-outline</v-icon>
        <div>
          <div class="virtual-person-title-row">
            <h2 id="virtual-person-title">{{ t('title') }}</h2>
            <v-chip size="small" variant="tonal" :color="cardStatus === 'completed' ? 'success' : cardStatus === 'running' ? 'primary' : undefined"
              :class="{ 'virtual-person-warning': cardStatus === 'partial' }" role="status">{{ t(`cardStates.${cardStatus}`) }}</v-chip>
          </div>
          <p class="text-medium-emphasis">{{ t('description') }}</p>
        </div>
      </div>
      <v-btn type="button" variant="text" :loading="state.loading" :disabled="Boolean(state.busy)" @click="model.load">
        {{ t('refresh') }}
      </v-btn>
    </header>

    <v-alert v-if="state.error" type="error" variant="tonal" class="mt-4" role="alert">
      <p v-if="state.errorCode" class="mb-1">{{ issueText(state.errorCode) }}</p>
      {{ t(`errors.${state.error}`) }}
    </v-alert>
    <div v-if="state.loading && !state.data" class="d-flex align-center ga-3 mt-4">
      <v-progress-circular indeterminate size="20" width="2" :aria-label="t('loading')" />
      <span>{{ t('loading') }}</span>
    </div>

    <template v-if="state.data">
      <div class="virtual-person-preparation-grid">
      <form id="virtual-person-setup" class="virtual-person-setup" action="/api/v1/virtual-person/tasks" method="post"
        aria-labelledby="virtual-person-title" @submit.prevent="startReviewed">
        <h3>{{ t('preparation') }}</h3>
        <ul class="virtual-person-checks" role="list">
          <li>
            <v-icon size="20" :color="state.data.account.authorized ? 'success' : undefined" :class="{ 'virtual-person-warning-text': !state.data.account.authorized }" aria-hidden="true">
              {{ state.data.account.authorized ? 'mdi-check-circle' : 'mdi-alert-circle-outline' }}
            </v-icon>
            <div>
              <span>{{ t(state.data.account.authorized ? 'employeeConnected' : 'notAuthorized') }}</span>
              <span class="text-medium-emphasis ml-2">{{ state.data.account.name || t('unknownAccount') }}</span>
              <p v-if="!state.data.account.authorized" class="text-body-2 text-medium-emphasis mt-2">
                {{ t('connectHint') }} <router-link :to="{ name: 'FeishuEmployee' }">{{ t('manageBots') }}</router-link>
              </p>
            </div>
          </li>
          <li class="virtual-person-model-check">
            <v-icon size="20" :color="selectedProvider ? 'success' : undefined" :class="{ 'virtual-person-warning-text': !selectedProvider }" aria-hidden="true">
              {{ selectedProvider ? 'mdi-check-circle' : 'mdi-alert-circle-outline' }}
            </v-icon>
            <div class="virtual-person-model">
              <span>
                {{ t(selectedProvider ? 'modelReady' : 'noModel') }}
                <span v-if="state.data.providers.length === 1" class="text-medium-emphasis ml-2">{{ virtualPersonProviderLabel(state.data.providers[0]) }} {{ t('modelAutoSelected') }}</span>
              </span>
              <div class="virtual-person-selects">
                <v-select v-if="state.data.providers.length > 1" v-model="state.selectedProviderId" :items="providerOptions" :placeholder="t('modelPlaceholder')" :aria-label="t('model')" name="provider_id"
                  class="virtual-person-provider" :disabled="Boolean(state.busy) || state.task?.status === 'applying' || running && Boolean(state.task?.use_collected)"
                  variant="outlined" density="compact" hide-details />
                <v-select v-model="state.selectedCollectionRange" :items="rangeOptions" :aria-label="t('collectionRange')" name="collection_range"
                  class="virtual-person-range" :disabled="Boolean(state.busy) || locked" variant="outlined" density="compact" hide-details />
              </div>
              <p v-if="!selectedProvider" class="text-body-2 virtual-person-warning-text">
                {{ t('modelHint') }} <router-link :to="{ name: 'Providers' }">{{ t('manageModels') }}</router-link>
              </p>
            </div>
          </li>
          <li>
            <v-icon size="20" :color="state.data.memory.state === 'ready' ? 'success' : undefined"
              :class="{ 'virtual-person-warning-text': state.data.memory.state !== 'ready' }" aria-hidden="true">
              {{ state.data.memory.state === 'ready' ? 'mdi-check-circle' : 'mdi-alert-circle-outline' }}
            </v-icon>
            <div>
              <span>{{ t(`memoryStates.${state.data.memory.state}`) }}</span>
              <p v-if="state.data.memory.state !== 'ready'" class="text-body-2 text-medium-emphasis mt-1">{{ t('memoryOptional') }}</p>
            </div>
          </li>
        </ul>
        <div v-if="state.task" class="d-flex align-center flex-wrap ga-2 mt-4 text-caption text-medium-emphasis">
          <span>{{ t('taskModel', { model: state.task.provider_name || t('noModel') }) }}</span>
          <v-chip v-if="!state.task.provider_available" size="small" variant="tonal" class="virtual-person-warning">{{ t('providerOffline') }}</v-chip>
          <span>{{ t('taskAccount', { name: state.task.account_name }) }}</span>
        </div>
        <p v-if="state.task?.can_apply && state.task.provider_available && state.selectedProviderId !== state.task.provider_id" class="text-body-2 virtual-person-warning-text mt-2">{{ t('draftModelHint') }}</p>
      </form>

      <section class="virtual-person-progress-section">
        <h3 class="mb-3">{{ t('progressTitle') }}</h3>
        <VirtualPersonProgress :task="state.task" :collection-range="state.selectedCollectionRange" :memory-reason="state.task?.outputs.memory.error ? issueText(state.task.outputs.memory.error) : ''" />
      </section>
      </div>
      <p v-if="state.task" class="text-body-2 text-medium-emphasis mt-3">{{ stageLabel }}</p>
      <div class="d-flex align-center flex-wrap ga-3 mt-4">
        <v-btn v-if="running" type="button" variant="tonal" :loading="state.busy === 'cancel' || state.busy === 'useCollected'"
          :disabled="Boolean(state.busy) || state.task?.can_use_collected && !selectedProvider" aria-describedby="virtual-person-stop-hint" @click="model.stop">{{ t('stop') }}</v-btn>
        <template v-if="!running">
          <v-btn v-if="canRetry" type="button" variant="tonal" color="primary" prepend-icon="mdi-refresh" :loading="state.busy === 'retry'"
            :disabled="Boolean(state.busy) || state.loading" aria-describedby="virtual-person-retry-hint" @click="retryReviewed">{{ t('retry') }}</v-btn>
          <v-btn v-if="!locked" type="submit" form="virtual-person-setup" :variant="state.task ? 'text' : 'tonal'" :color="state.task ? undefined : 'primary'"
            :prepend-icon="state.task ? undefined : 'mdi-play'" :loading="state.busy === 'start'" :disabled="!canStart">{{ t(state.task ? 'startAgain' : 'start') }}</v-btn>
          <v-btn v-if="state.task?.can_apply" type="button" variant="tonal" color="primary" :disabled="Boolean(state.busy)" @click="state.reviewOpen = true">{{ t(canApply ? 'reviewApply' : 'viewResult') }}</v-btn>
        </template>
      </div>
      <p v-if="running" id="virtual-person-stop-hint" class="text-body-2 text-medium-emphasis mt-2">{{ t(state.task?.can_use_collected ? 'stopGenerateHint' : 'cancelHint') }}</p>
      <p v-else-if="canRetry" id="virtual-person-retry-hint" class="text-body-2 text-medium-emphasis mt-2">{{ t(state.task?.use_collected ? 'retryCollectedHint' : 'retryHint') }}</p>
      <p v-else-if="!state.task" class="text-body-2 text-medium-emphasis mt-2">{{ t('exitHint') }}</p>
      <p v-if="state.task && !state.task.provider_available" class="text-body-2 virtual-person-warning-text mt-2">
        {{ t(virtualPersonCanRestartDraft(state.task) ? 'providerOfflineDraftHint' : 'providerOfflineHint') }}
      </p>

      <section v-if="state.task && (hasOutputs || state.task.draft)" class="virtual-person-results">
        <div class="d-flex align-center justify-space-between flex-wrap ga-3 mb-3">
          <h3>{{ t('resultsTitle') }}</h3>
          <v-chip v-if="state.task.employee_profiles?.length" size="small" color="success" variant="tonal" prepend-icon="mdi-check">{{ t('employeeAppliedLabel') }}</v-chip>
        </div>
        <div class="virtual-person-outputs">
          <article v-for="kind in outputKinds" :key="kind" class="virtual-person-output">
            <div class="d-flex align-center ga-3 mb-3">
              <v-avatar color="primary" variant="tonal" rounded="lg" size="36"><v-icon size="22" aria-hidden="true">{{ outputIcons[kind] }}</v-icon></v-avatar>
              <h4>{{ t(`outputs.${kind}`) }}</h4>
            </div>
            <strong class="virtual-person-output-summary">{{ outputSummary(kind) }}</strong>
            <p v-if="outputDetail(kind)" class="text-body-2 text-medium-emphasis">{{ outputDetail(kind) }}</p>
            <v-btn v-if="kind === 'persona' && state.task.outputs.persona.id" type="button" variant="text" color="primary" to="/persona" :aria-label="t('viewOutput', { output: t('outputs.persona') })">{{ t('view') }}</v-btn>
            <v-btn v-else-if="kind === 'knowledge_base' && state.task.outputs.knowledge_base.id" type="button" variant="text" color="primary" :to="`/knowledge-base/${encodeURIComponent(state.task.outputs.knowledge_base.id)}`" :aria-label="t('viewOutput', { output: t('outputs.knowledge_base') })">{{ t('view') }}</v-btn>
            <v-btn v-else-if="kind === 'memory' && state.task.outputs.memory.status === 'completed'" type="button" variant="text" color="primary" to="/memory" :aria-label="t('viewOutput', { output: t('outputs.memory') })">{{ t('view') }}</v-btn>
            <v-btn v-else-if="state.task.draft" type="button" variant="text" color="primary" :aria-label="t('viewOutput', { output: t(`outputs.${kind}`) })" @click="state.reviewOpen = true">{{ t('viewResult') }}</v-btn>
          </article>
        </div>
      </section>

      <details v-if="state.task" class="virtual-person-details mt-5">
        <summary>{{ t('details') }}</summary>
        <div class="virtual-person-table-scroll mt-3">
          <table class="virtual-person-table">
            <caption>{{ t('coverage') }}</caption>
            <thead><tr><th scope="col">{{ t('source') }}</th><th v-for="count in countKinds" :key="count" scope="col">{{ t(`counts.${count}`) }}</th></tr></thead>
            <tbody><tr v-for="source in sources" :key="source"><th scope="row">{{ t(`sources.${source}`) }}</th><td v-for="count in countKinds" :key="count">{{ formatCount(state.task.counts[source][count]) }}</td></tr></tbody>
          </table>
        </div>
        <p class="text-caption text-medium-emphasis mt-2">{{ t('coverageHint') }}</p>
        <p v-if="state.task.window" class="text-caption text-medium-emphasis mt-1">
          {{ t('window', { start: formatDay(state.task.window.start), end: formatDay(state.task.window.end) }) }} ·
          {{ t('windowSkipped', { outside: formatCount(state.task.window.documents_outside_window), undated: formatCount(state.task.window.documents_undated) }) }}
        </p>
        <ul v-if="state.task.issues.length" class="virtual-person-issues mt-3">
          <li v-for="(issue, index) in state.task.issues" :key="index">{{ sourceName(issue.source) }} · {{ issueText(issue.code) }} · {{ formatCount(issue.count) }}</li>
        </ul>
        <p v-else class="text-body-2 mt-3">{{ t('noIssues') }}</p>
        <p class="text-body-2 text-medium-emphasis mt-3">{{ t('cancelHint') }} {{ t('exitHint') }}</p>
        <p v-if="hasOutputs" class="text-caption text-medium-emphasis mt-2">{{ t('parallelSaveHint') }}</p>
        <p v-if="state.task.employee_profiles?.length" class="text-caption text-medium-emphasis mt-2">{{ t('employeeApplied', { names: state.task.employee_profiles.join('、') }) }}</p>
        <v-btn v-if="state.task.draft" type="button" variant="text" color="primary" class="mt-2" @click="state.reviewOpen = true">{{ t(canApply ? 'reviewApply' : 'viewResult') }}</v-btn>
        <p class="text-caption text-medium-emphasis mt-3">{{ t('updatedAt', { time: formatDate(state.task.updated_at) }) }}</p>
      </details>
    </template>
  </section>

  <v-dialog v-if="!props.compact" v-model="state.reviewOpen" max-width="960" scrollable aria-labelledby="virtual-person-review-title">
    <v-card v-if="state.task?.draft">
      <v-card-title id="virtual-person-review-title" tag="h2" class="text-h3 pa-4 pb-0 pl-6">{{ t('reviewTitle') }}</v-card-title>
      <v-card-text class="pa-6">
        <v-alert type="info" variant="tonal" class="mb-4">{{ t('memoryReviewHint') }}</v-alert>
        <p class="mb-4">{{ t('resourceHint') }}</p>
        <v-alert v-if="state.error" type="error" variant="tonal" class="mb-4" role="alert"><p v-if="state.errorCode" class="mb-1">{{ issueText(state.errorCode) }}</p>{{ t(`errors.${state.error}`) }}</v-alert>
        <v-alert v-if="hasOutputs" :type="state.task.status === 'completed' ? 'success' : 'info'" variant="tonal" class="mb-4">
          <p>{{ t(`states.${state.task.status}`) }}</p>
          <p v-for="kind in outputKinds" :key="kind" class="mt-1">{{ t(`outputs.${kind}`) }} · {{ outputStateLabel(kind) }}<span v-if="state.task.outputs[kind].error"> · {{ issueText(state.task.outputs[kind].error!) }}</span></p>
        </v-alert>
        <v-alert v-if="state.task.draft.persona_error" type="warning" variant="tonal" class="mb-4">{{ issueText(state.task.draft.persona_error) }}</v-alert>
        <p v-if="canSkipPersona" id="virtual-person-optional-prompt" class="text-body-2 mb-3">{{ t('promptOptional') }}</p>
        <v-form id="virtual-person-review-form" ref="reviewForm" validate-on="blur" @submit.prevent="applyReviewed">
          <v-textarea ref="personaInput" v-model="state.personaPrompt" :label="t('personaPrompt')" name="persona_prompt" variant="outlined" :rows="canSkipPersona && !state.personaPrompt ? 4 : 9" auto-grow
            :readonly="!canApply || Boolean(state.busy)" :rules="promptRules" :required="!canSkipPersona" :aria-describedby="canSkipPersona ? 'virtual-person-optional-prompt' : undefined" />
          <p class="text-caption text-medium-emphasis mb-2">{{ t('personaLength', { count: formatCount(virtualPersonCharacters(state.personaPrompt)) }) }}</p>
          <VirtualPersonCuration :draft="state.task.draft" />
          <div class="virtual-person-summary">
            <section v-for="kind in summaryKinds" :key="kind">
              <h3 class="text-subtitle-1 font-weight-medium mb-2">{{ t(`summary.${kind}`) }}</h3>
              <ul v-if="state.task.draft[kind].length"><li v-for="item in state.task.draft[kind]" :key="item">{{ item }}</li></ul>
              <p v-else class="text-body-2 text-medium-emphasis">{{ t('noSummary') }}</p>
            </section>
          </div>
          <fieldset class="virtual-person-facts mt-5">
            <legend class="text-subtitle-1 font-weight-medium">{{ t('facts') }}</legend>
            <p class="text-body-2 text-medium-emphasis my-2">
              {{ t(canReviewMemory ? 'factsHint' : 'factsReadOnlyHint') }}
              {{ canReviewMemory && uncertainMemoryCount ? t('uncertainMemoryHint', { n: formatCount(uncertainMemoryCount) }) : '' }}
            </p>
            <div v-for="fact in state.task.draft.facts" :key="fact.id" class="virtual-person-fact">
              <v-checkbox v-model="state.memoryFactIds" :value="fact.id" :label="fact.text" name="memory_fact_ids" multiple density="compact" hide-details :disabled="!canApply || Boolean(state.busy)" />
              <div class="virtual-person-fact-source">
                <VirtualPersonEvidenceMeta :claim="fact" :evidence="state.task.draft.evidence" />
              </div>
            </div>
            <p v-if="!state.task.draft.facts.length" class="text-body-2">{{ t('noFacts') }}</p>
          </fieldset>
          <section v-if="state.task.draft.examples.length" class="mt-5">
            <h3 class="text-subtitle-1 font-weight-medium">{{ t('examples') }}</h3>
            <blockquote v-for="(example, index) in state.task.draft.examples" :key="index" class="virtual-person-example mt-2">
              <p>{{ example.text }}</p><footer class="text-caption text-medium-emphasis mt-1">{{ sourceTitle(example.source_id) }}</footer>
            </blockquote>
          </section>
          <details class="virtual-person-details mt-5">
            <summary>{{ t('evidence', { count: state.task.draft.evidence.length }) }}</summary>
            <article v-for="entry in state.task.draft.evidence" :key="entry.source_id" class="virtual-person-evidence mt-4">
              <a v-if="virtualPersonEvidenceUrl(entry.url)" :href="virtualPersonEvidenceUrl(entry.url)" target="_blank" rel="noopener noreferrer">{{ entry.title }}</a>
              <strong v-else>{{ entry.title }}</strong>
              <p class="text-caption text-medium-emphasis mt-1">{{ formatDate(entry.created_at) }}</p>
              <p class="text-body-2 mt-2">{{ entry.excerpt }}</p>
            </article>
          </details>
        </v-form>
      </v-card-text>
      <v-card-actions class="px-6 pb-4 flex-wrap ga-2">
        <p class="text-caption text-medium-emphasis">{{ t('draftKept') }}</p>
        <v-spacer />
        <v-btn type="button" variant="text" @click="state.reviewOpen = false">{{ t('close') }}</v-btn>
        <v-btn v-if="canApply" type="submit" form="virtual-person-review-form" variant="tonal" color="primary" :loading="state.busy === 'apply'" :disabled="Boolean(state.busy)">{{ t('apply') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useTheme } from 'vuetify';
import { virtualPersonApi } from '@/api/v1';
import { useToast } from '@/utils/toast';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import { askForConfirmation as askForConfirmationDialog, useConfirmDialog } from '@/utils/confirmDialog';
import { VIRTUAL_PERSON_RANGES, createVirtualPersonState, virtualPersonCanApply, virtualPersonCanRestartDraft, virtualPersonCanRetry, virtualPersonCharacters, virtualPersonCanSkipPersona, virtualPersonEvidenceUrl, virtualPersonHasOutputs, virtualPersonProviderLabel, virtualPersonRunning } from './virtualPersonState';
import VirtualPersonCuration from './VirtualPersonCuration.vue';
import VirtualPersonEvidenceMeta from './VirtualPersonEvidenceMeta.vue';
import VirtualPersonProgress from './VirtualPersonProgress.vue';

const { tm, getRaw } = useModuleI18n('features/welcome');
const { locale } = useI18n();
const theme = useTheme();
const props = defineProps({ compact: { type: Boolean, default: false } });
const t = (key: string, params?: Record<string, string | number>) => tm(`virtualPerson.${key}`, params);
const model = createVirtualPersonState(virtualPersonApi);
const { state } = model;
const toast = useToast();
const confirmDialog = useConfirmDialog();
const reviewForm = ref<{ validate(): Promise<{ valid: boolean }> } | null>(null);
const personaInput = ref<{ focus(): void } | null>(null);
const sources = ['messages', 'documents', 'meetings'] as const;
const countKinds = ['discovered', 'fetched', 'skipped', 'failed'] as const;
const outputKinds = ['persona', 'knowledge_base', 'memory'] as const;
const outputIcons = { persona: 'mdi-account-circle-outline', knowledge_base: 'mdi-book-open-page-variant', memory: 'mdi-brain' };
const summaryKinds = ['categories', 'work_topics'] as const;
const running = computed(() => virtualPersonRunning(state.task));
const initializing = computed(() => running.value || Boolean(state.busy));
const canApply = computed(() => virtualPersonCanApply(state.task, state.selectedProviderId));
const canReviewMemory = computed(() => canApply.value && !state.busy);
const uncertainMemoryCount = computed(() => state.task?.draft?.facts.filter(fact => fact.status === 'uncertain').length || 0);
const canSkipPersona = computed(() => virtualPersonCanSkipPersona(state.task));
const promptRules = computed(() => [
  (value: string) => canSkipPersona.value || Boolean(value?.trim()) || t('promptRequired'),
  (value: string) => virtualPersonCharacters(value) <= 3000 || t('promptTooLong'),
]);
const locked = computed(() => running.value || Boolean(state.task?.can_apply && !virtualPersonCanRestartDraft(state.task)));
const selectedProvider = computed(() => state.data?.providers.find(provider => provider.id === state.selectedProviderId));
const providerOptions = computed(() => state.data?.providers.map(provider => ({ title: virtualPersonProviderLabel(provider), value: provider.id })) || []);
const rangeOptions = computed(() => VIRTUAL_PERSON_RANGES.map(value => ({ title: t(`collectionRanges.${value}`), value })));
const canStart = computed(() => state.data?.account.authorized && selectedProvider.value && !locked.value && !state.busy && !state.loading);
const canRetry = computed(() => virtualPersonCanRetry(state.task));
const hasOutputs = computed(() => virtualPersonHasOutputs(state.task));
const cardStatus = computed(() => !state.task ? 'idle' : running.value ? 'running' : state.task.status === 'completed' ? 'completed' : 'partial');
const stageLabel = computed(() => {
  if (!state.task) return '';
  const stages = getRaw('virtualPerson.stages') as Record<string, unknown> | null;
  return typeof stages?.[state.task.stage] === 'string' ? t(`stages.${state.task.stage}`) : t(`states.${state.task.status}`);
});
const inlineProgress = computed(() => {
  const task = state.task;
  if (task?.status === 'ready') return t('stages.applying');
  if (task?.status !== 'analyzing') return stageLabel.value;
  const progress = task.stage === 'consolidating' ? task.progress.merge : task.progress.analysis;
  const label = task.stage === 'consolidating' && task.missing_outputs?.length === 1 ? t('states.analyzing') : stageLabel.value;
  return progress.total ? `${label} ${formatCount(progress.completed)}/${formatCount(progress.total)}` : label;
});
let autoStarted = false;
let autoAppliedTaskId = '';

async function autoInitialize() {
  if (!props.compact || state.busy || state.loading || !state.data?.account.authorized || !selectedProvider.value) return;
  if (!state.task) {
    if (autoStarted) return;
    autoStarted = true;
    await model.start();
    return;
  }
  if (canApply.value && autoAppliedTaskId !== state.task.id) {
    autoAppliedTaskId = state.task.id;
    await model.apply();
  }
}

function showRepairResult() {
  const task = state.task;
  if (!task?.missing_outputs || running.value) return;
  const applied = task.employee_profiles?.includes('default');
  if (!task.missing_outputs.length) {
    if (applied) toast.success(t('repair.synced'));
    else toast.error(issueText('EMPLOYEE_BINDING_FAILED'));
    return;
  }
  const names = (keys: string[]) => t(keys.length === 2 ? 'repair.both' : `repair.${keys[0]}`);
  const created = task.missing_outputs.filter(key => task.outputs[key].status === 'completed');
  const failed = task.missing_outputs.filter(key => task.outputs[key].status !== 'completed');
  const messages = [];
  if (created.length) messages.push(t(applied ? 'repair.created' : 'repair.saved', { names: names(created) }));
  if (failed.length) messages.push(t('repair.failed', { names: names(failed) }));
  if (!applied) messages.push(t('repair.notApplied'));
  else if (!created.length) messages.push(t('repair.existingApplied'));
  if (failed.length || !applied) toast.error(messages.join(' '));
  else if (task.status === 'partial') toast.warning([...messages, t('repair.partial')].join(' '));
  else toast.success(messages.join(' '));
}

async function reinitialize() {
  if (await model.reinitialize()) showRepairResult();
  else if (state.error === 'start') toast.error(state.errorCode ? issueText(state.errorCode) : t('errors.start'));
}

watch(() => state.task, (task, previous) => {
  if (props.compact && task?.id === previous?.id && virtualPersonRunning(previous)) showRepairResult();
});

function issueText(code: string) {
  const issues = getRaw('virtualPerson.issues') as Record<string, unknown> | null;
  return typeof issues?.[code] === 'string' ? t(`issues.${code}`, { n: formatCount(uncertainMemoryCount.value) }) : t('issues.other');
}
function outputStateLabel(kind: typeof outputKinds[number]) {
  const output = state.task?.outputs[kind];
  if (!output) return '';
  return t(kind === 'memory' && output.status === 'empty' && output.error === 'MEMORY_ONLY_UNCERTAIN' ? 'memoryNotWritten' : `outputStates.${output.status}`);
}
function outputSummary(kind: typeof outputKinds[number]) {
  const task = state.task;
  if (!task) return '';
  const output = task.outputs[kind];
  if (kind === 'memory' && output.status === 'completed') return t('memoryWritten', { completed: formatCount(output.completed) });
  if (kind === 'knowledge_base' && (output.completed || task.draft)) return t('knowledgeTopics', { count: formatCount(output.completed || task.draft?.knowledge.length || 0) });
  if (kind === 'persona' && (output.status === 'completed' || output.status === 'pending' && task.draft?.persona_prompt)) return t('personaGenerated');
  return outputStateLabel(kind);
}
function outputDetail(kind: typeof outputKinds[number]) {
  const task = state.task;
  if (!task) return '';
  const output = task.outputs[kind];
  if (output.error) return issueText(output.error);
  if (kind === 'persona' && output.status === 'completed') return t('personaSaved', { count: formatCount(virtualPersonCharacters(task.review?.persona_prompt || task.draft?.persona_prompt)) });
  if (kind === 'memory') return output.status === 'processing' ? t('memoryProgressUnknown', { completed: formatCount(output.completed), failed: formatCount(output.failed) }) : '';
  return t(output.status === 'completed' ? 'saved' : `outputStates.${output.status}`);
}
function sourceName(source: string) {
  return sources.some(item => item === source) ? t(`sources.${source}`) : t('otherSource');
}
function sourceTitle(sourceId: string) {
  return state.task?.draft?.evidence.find(entry => entry.source_id === sourceId)?.title || t('unknownSource');
}
function formatCount(count: number) {
  return count.toLocaleString(locale.value);
}
function formatDay(value: string) {
  return new Date(value).toLocaleDateString(locale.value);
}
function formatDate(value: string | null) {
  const timestamp = value ? Date.parse(value) : NaN;
  return Number.isFinite(timestamp) ? new Date(timestamp).toLocaleString(locale.value) : t('unknownDate');
}
async function applyReviewed() {
  if ((await reviewForm.value?.validate())?.valid) await model.apply();
  else personaInput.value?.focus();
}
async function startReviewed() {
  await model.start(() => askForConfirmationDialog(t('restartOfflineDraftConfirm'), confirmDialog));
}
async function retryReviewed() {
  await model.retry(() => askForConfirmationDialog(t('retryDraftConfirm'), confirmDialog));
}

watch(
  [() => state.data?.account.authorized, () => selectedProvider.value?.id, () => state.task?.status, () => state.task?.can_apply],
  () => void autoInitialize(),
);
onMounted(async () => {
  await model.load();
  await autoInitialize();
});
defineExpose({ reload: model.load });
onUnmounted(model.dispose);
</script>

<style scoped>
.virtual-person-card { container: virtual-person / inline-size; --virtual-person-warning-color: rgb(var(--v-theme-warning)); margin-block-start: 24px; padding: 24px; border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); border-radius: 16px; background: rgb(var(--v-theme-surface)); }
/* Light theme status colors one step darker: the theme's #00c853 is under 3:1 on white. */
.virtual-person-card--light { --virtual-person-warning-color: #8a5a00; }
/* Icons redeclare theme variables on themselves, so override the class directly. */
.virtual-person-card--light :deep(.text-success) { color: rgb(27, 127, 59) !important; }
.virtual-person-warning-text, .virtual-person-warning { color: var(--virtual-person-warning-color); }
.virtual-person-warning { background: rgba(var(--v-theme-warning), .14); }
.virtual-person-header, .virtual-person-heading, .virtual-person-title-row { display: flex; align-items: center; gap: 12px; }
.virtual-person-header { justify-content: space-between; align-items: flex-start; }
.virtual-person-heading { align-items: flex-start; min-inline-size: 0; }
.virtual-person-title-row { flex-wrap: wrap; }
.virtual-person-heading h2 { font-size: 18px; font-weight: 600; }
.virtual-person-heading p { margin-block-start: 4px; font-size: 14px; line-height: 1.6; }
.virtual-person-card h3 { font-size: 14px; font-weight: 600; }
.virtual-person-preparation-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr); gap: 24px; margin-top: 20px; }
.virtual-person-preparation-grid .virtual-person-setup { margin-top: 0; min-width: 0; }
.virtual-person-preparation-grid .virtual-person-progress-section { margin-top: 0; padding: 0 0 0 24px; border-top: 0; border-inline-start: 1px solid rgba(var(--v-theme-on-surface), .08); min-width: 0; }
.virtual-person-preparation-grid .virtual-person-model-check { grid-template-columns: 20px minmax(0, 1fr); row-gap: 8px; }
.virtual-person-preparation-grid .virtual-person-selects { grid-column: 2; flex-wrap: wrap; }
@container virtual-person (max-width: 760px) {
  .virtual-person-preparation-grid { grid-template-columns: minmax(0, 1fr); }
  .virtual-person-preparation-grid .virtual-person-progress-section { padding: 20px 0 0; border-inline-start: 0; border-top: 1px solid rgba(var(--v-theme-on-surface), .08); }
}
.virtual-person-setup { margin-block-start: 24px; }
.virtual-person-checks { list-style: none; margin-block-start: 12px; padding: 0; display: grid; gap: 10px; font-size: 14px; }
.virtual-person-checks li { display: grid; grid-template-columns: 20px minmax(0, 1fr); align-items: start; gap: 12px; }
.virtual-person-checks .v-icon { margin-block-start: 1px; }
/* Icon, label, then the model and range selects side by side on one row. */
.virtual-person-checks .virtual-person-model-check { grid-template-columns: 20px max-content minmax(0, 1fr); align-items: center; column-gap: 12px; }
.virtual-person-model-check > .v-icon { margin-block-start: 0; }
.virtual-person-model-check > .virtual-person-model { display: contents; }
.virtual-person-selects { grid-column: 3; display: flex; align-items: center; gap: 8px; min-inline-size: 0; }
.virtual-person-selects .virtual-person-provider { flex: 0 1 240px; min-inline-size: 0; }
.virtual-person-selects .virtual-person-range { flex: 0 0 140px; }
.virtual-person-model-check p { grid-column: 2 / -1; margin: 0; contain: inline-size; }
/* A narrow card moves both selects together under the label. */
@container virtual-person (max-width: 560px) {
  .virtual-person-checks .virtual-person-model-check { grid-template-columns: 20px minmax(0, 1fr); row-gap: 8px; }
  .virtual-person-selects { grid-column: 2; }
}
.virtual-person-checks li > div, .virtual-person-output { overflow-wrap: anywhere; }
.virtual-person-progress-section, .virtual-person-results { border-block-start: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); padding-block-start: 20px; margin-block-start: 24px; }
.virtual-person-table-scroll { overflow-x: auto; }
.virtual-person-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.virtual-person-table caption { text-align: start; font-weight: 500; padding-block-end: 8px; }
.virtual-person-table th, .virtual-person-table td { padding: 9px 12px; text-align: end; border-block-end: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); white-space: nowrap; }
.virtual-person-table th:first-child { text-align: start; padding-inline-start: 0; }
.virtual-person-table thead th { font-weight: 500; color: rgb(var(--v-theme-secondaryText)); }
.virtual-person-details summary { cursor: pointer; font-size: 14px; font-weight: 500; width: fit-content; min-block-size: 24px; }
.virtual-person-issues, .virtual-person-summary ul { padding-inline-start: 20px; font-size: 14px; line-height: 1.8; }
.virtual-person-outputs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.virtual-person-summary { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; }
.virtual-person-output { display: flex; flex-direction: column; align-items: start; gap: 6px; padding: 16px; border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); border-radius: 12px; min-inline-size: 0; font-size: 14px; }
.virtual-person-output h4 { font-size: 14px; font-weight: 500; }
.virtual-person-output-summary { font-size: 16px; font-weight: 600; }
.virtual-person-output .v-btn { margin-block-start: auto; margin-inline-start: -12px; }
.virtual-person-facts { border: 0; padding: 0; min-inline-size: 0; }
.virtual-person-fact-source { margin-inline-start: 40px; }
.virtual-person-example { border-inline-start: 2px solid rgb(var(--v-theme-primary)); padding-inline-start: 14px; white-space: pre-wrap; }
.virtual-person-evidence { border-block-start: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); padding-block-start: 14px; overflow-wrap: anywhere; }
.virtual-person-evidence p { white-space: pre-wrap; }
@media (max-width: 600px) { .virtual-person-card { padding: 18px; } .virtual-person-header { flex-wrap: wrap; } .virtual-person-outputs, .virtual-person-summary { grid-template-columns: 1fr; gap: 12px; } .virtual-person-table th, .virtual-person-table td { padding-inline: 8px; } }
</style>
