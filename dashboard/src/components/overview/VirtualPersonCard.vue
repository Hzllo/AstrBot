<template>
  <section class="virtual-person-card">
    <header class="virtual-person-header">
      <div class="virtual-person-heading">
        <v-icon size="24" color="primary" aria-hidden="true">mdi-account-outline</v-icon>
        <div>
          <h2 id="virtual-person-title">{{ t('title') }}</h2>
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
      <div class="virtual-person-account mt-4">
        <span>{{ t('account') }}</span>
        <strong>{{ state.data.account.name || t('unknownAccount') }}</strong>
        <v-chip size="small" variant="tonal" :color="state.data.account.authorized ? 'success' : 'warning'">
          {{ t(state.data.account.authorized ? 'authorized' : 'notAuthorized') }}
        </v-chip>
      </div>
      <v-alert v-if="!state.data.account.authorized" type="info" variant="tonal" class="mt-4">
        {{ t('connectHint') }}
        <v-btn type="button" variant="text" to="/platforms">{{ t('manageBots') }}</v-btn>
      </v-alert>

      <form class="virtual-person-setup mt-4" action="/api/v1/virtual-person/tasks" method="post" aria-labelledby="virtual-person-title" @submit.prevent="model.start">
        <v-select v-model="state.selectedProviderId" :items="providerOptions" :label="t('model')" name="provider_id"
          :disabled="Boolean(state.busy) || state.task?.status === 'applying' || running && Boolean(state.task?.use_collected)" variant="outlined" density="comfortable" hide-details />
        <v-btn v-if="!locked" type="submit" variant="tonal" color="primary" :loading="state.busy === 'start'"
          :disabled="!canStart" class="virtual-person-start">
          {{ t(state.task ? 'startAgain' : 'start') }}
        </v-btn>
      </form>
      <p v-if="!selectedProvider" class="text-warning mt-2">{{ t('modelHint') }} <router-link to="/providers">{{ t('manageModels') }}</router-link></p>
      <p v-if="state.task?.can_apply && state.selectedProviderId !== state.task.provider_id" class="text-body-2 text-warning mt-2">{{ t('draftModelHint') }}</p>
      <p class="text-body-2 text-medium-emphasis mt-2">{{ t('resourceHint') }}</p>
      <p class="text-body-2 text-medium-emphasis mt-4">{{ t('memoryShared') }}</p>
      <p v-if="!state.data.memory.enabled || state.data.memory.state !== 'ready'" class="text-body-2 text-medium-emphasis mt-2">
        {{ t(!state.data.memory.enabled ? 'memoryDisabled' : 'memoryNotReady') }}
        <router-link to="/memory">{{ t('manageMemory') }}</router-link>
      </p>

      <div v-if="state.task" class="virtual-person-task mt-5">
        <div class="d-flex align-center flex-wrap ga-3">
          <v-progress-circular v-if="running" indeterminate size="20" width="2" :aria-label="stageLabel" />
          <p class="font-weight-medium" role="status">{{ stageLabel }}</p>
          <v-chip size="small" variant="tonal">{{ t('taskModel', { model: taskProvider?.name || state.task.provider_id || t('noModel') }) }}</v-chip>
          <span class="text-caption text-medium-emphasis">{{ t('taskAccount', { name: state.task.account_name }) }}</span>
          <v-spacer />
          <v-btn v-if="state.task.can_use_collected" type="button" variant="tonal" color="primary" :loading="state.busy === 'useCollected'" :disabled="Boolean(state.busy) || !selectedProvider" aria-describedby="virtual-person-use-collected-hint" @click="model.useCollected">
            {{ t(finishing ? 'finishAnalysis' : 'useCollected') }}
          </v-btn>
          <v-btn v-if="state.task.draft" type="button" variant="tonal" color="primary" @click="state.reviewOpen = true">
            {{ t(canApply ? 'reviewApply' : 'viewResult') }}
          </v-btn>
          <v-btn v-if="state.task.can_retry" type="button" variant="text" :loading="state.busy === 'retry'" :disabled="Boolean(state.busy)" aria-describedby="virtual-person-retry-hint" @click="retryReviewed">
            {{ t('retry') }}
          </v-btn>
          <v-btn v-if="canCancel" type="button" variant="text" :loading="state.busy === 'cancel'" :disabled="Boolean(state.busy)" @click="model.cancel">
            {{ t('cancel') }}
          </v-btn>
        </div>
        <p v-if="state.task.can_use_collected || state.task.use_collected" id="virtual-person-use-collected-hint" class="text-body-2 text-medium-emphasis mt-2">{{ t(finishing ? 'finishAnalysisHint' : 'useCollectedHint') }}</p>
        <v-checkbox v-if="state.task.can_use_collected" v-model="state.applyToEmployee" :label="t('applyToEmployee')" :hint="t('applyToEmployeeHint')" persistent-hint :disabled="Boolean(state.busy)" density="compact" class="mt-2" />
        <p v-if="state.task.can_retry" id="virtual-person-retry-hint" class="text-caption text-medium-emphasis mt-2">{{ t(state.task.use_collected ? 'retryCollectedHint' : 'retryHint') }}</p>
        <div class="virtual-person-analysis-progress mt-4">
          <VirtualPersonProgress v-for="kind in analysisKinds" :key="kind" :label="t(`progressStages.${kind}`)"
            unit="batches" :progress="state.task.progress[kind]" />
        </div>
        <p class="text-caption text-medium-emphasis mt-2">{{ t('phaseProgressHint') }}</p>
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
        <details class="virtual-person-details mt-4">
          <summary>{{ t('details') }}</summary>
          <p class="text-body-2 text-medium-emphasis mt-3">{{ t('cancelHint') }} {{ t('exitHint') }}</p>
          <ul v-if="state.task.issues.length" class="virtual-person-issues mt-3">
            <li v-for="(issue, index) in state.task.issues" :key="index">
              {{ sourceName(issue.source) }} · {{ issueText(issue.code) }} · {{ formatCount(issue.count) }}
            </li>
          </ul>
          <p v-else class="text-body-2 mt-3">{{ t('noIssues') }}</p>
          <p class="text-caption text-medium-emphasis mt-3">{{ t('updatedAt', { time: formatDate(state.task.updated_at) }) }}</p>
        </details>

        <div v-if="hasOutputs" class="virtual-person-outputs mt-4">
          <div v-for="kind in outputKinds" :key="kind" class="virtual-person-output">
            <strong>{{ t(`outputs.${kind}`) }}</strong>
            <span>{{ t(`outputStates.${state.task.outputs[kind].status}`) }}</span>
            <VirtualPersonProgress v-if="kind !== 'persona'" :label="t(`progressStages.${kind}`)"
              :unit="kind === 'knowledge_base' ? 'topics' : 'summaries'" :progress="state.task.progress[kind]" />
            <span v-if="kind === 'persona'" class="text-caption text-medium-emphasis">{{ t('outputCounts', { completed: formatCount(state.task.outputs[kind].completed), failed: formatCount(state.task.outputs[kind].failed) }) }}</span>
            <p v-if="state.task.outputs[kind].error" class="text-body-2 text-warning">{{ issueText(state.task.outputs[kind].error!) }}</p>
          </div>
        </div>
        <p v-if="hasOutputs" class="text-caption text-medium-emphasis mt-2">{{ t('parallelSaveHint') }}</p>
        <p v-if="state.task.employee_profiles?.length" class="text-body-2 mt-2">{{ t('employeeApplied', { names: state.task.employee_profiles.join('、') }) }}</p>
        <div v-if="hasOutputs" class="d-flex flex-wrap ga-2 mt-3">
          <v-btn v-if="state.task.outputs.persona.id" type="button" variant="text" to="/persona">{{ t('openPersona') }}</v-btn>
          <v-btn v-if="state.task.outputs.knowledge_base.id" type="button" variant="text" :to="`/knowledge-base/${encodeURIComponent(state.task.outputs.knowledge_base.id)}`">{{ t('openKnowledge') }}</v-btn>
          <v-btn type="button" variant="text" to="/memory">{{ t('openMemory') }}</v-btn>
        </div>
      </div>
    </template>
  </section>

  <v-dialog v-model="state.reviewOpen" max-width="960" scrollable aria-labelledby="virtual-person-review-title">
    <v-card v-if="state.task?.draft">
      <v-card-title id="virtual-person-review-title" tag="h2" class="text-h3 pa-4 pb-0 pl-6">{{ t('reviewTitle') }}</v-card-title>
      <v-card-text class="pa-6">
        <v-alert type="info" variant="tonal" class="mb-4">{{ t('memoryShared') }}</v-alert>
        <p class="mb-4">{{ t('resourceHint') }}</p>
        <v-alert v-if="state.error" type="error" variant="tonal" class="mb-4" role="alert"><p v-if="state.errorCode" class="mb-1">{{ issueText(state.errorCode) }}</p>{{ t(`errors.${state.error}`) }}</v-alert>
        <v-alert v-if="hasOutputs" :type="state.task.status === 'completed' ? 'success' : 'info'" variant="tonal" class="mb-4">
          <p>{{ t(`states.${state.task.status}`) }}</p>
          <p v-for="kind in outputKinds" :key="kind" class="mt-1">{{ t(`outputs.${kind}`) }} · {{ t(`outputStates.${state.task.outputs[kind].status}`) }}<span v-if="state.task.outputs[kind].error"> · {{ issueText(state.task.outputs[kind].error!) }}</span></p>
        </v-alert>
        <v-alert v-if="state.task.draft.persona_error" type="warning" variant="tonal" class="mb-4">{{ issueText(state.task.draft.persona_error) }}</v-alert>
        <p v-if="canSkipPersona" id="virtual-person-optional-prompt" class="text-body-2 mb-3">{{ t('promptOptional') }}</p>
        <v-form id="virtual-person-review-form" ref="reviewForm" validate-on="blur" @submit.prevent="applyReviewed">
          <v-textarea ref="personaInput" v-model="state.personaPrompt" :label="t('personaPrompt')" name="persona_prompt" variant="outlined" :rows="canSkipPersona && !state.personaPrompt ? 4 : 9" auto-grow
            :readonly="!canApply || Boolean(state.busy)" :rules="promptRules" :required="!canSkipPersona" :aria-describedby="canSkipPersona ? 'virtual-person-optional-prompt' : undefined" />
          <p class="text-caption text-medium-emphasis mb-2">{{ t('personaLength', { count: formatCount(virtualPersonCharacters(state.personaPrompt)) }) }}</p>
          <v-checkbox v-model="state.applyToEmployee" :label="t('applyToEmployee')" :hint="t('applyToEmployeeHint')" persistent-hint name="apply_to_employee"
            :disabled="!canApply || Boolean(state.busy)" density="compact" class="mb-2" />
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
            <p class="text-body-2 text-medium-emphasis my-2">{{ t('factsHint') }}</p>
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
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { virtualPersonApi } from '@/api/v1';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import { askForConfirmation as askForConfirmationDialog, useConfirmDialog } from '@/utils/confirmDialog';
import { createVirtualPersonState, virtualPersonCanApply, virtualPersonCharacters, virtualPersonCanSkipPersona, virtualPersonEvidenceUrl, virtualPersonExtracting, virtualPersonHasOutputs, virtualPersonRunning } from './virtualPersonState';
import VirtualPersonCuration from './VirtualPersonCuration.vue';
import VirtualPersonEvidenceMeta from './VirtualPersonEvidenceMeta.vue';
import VirtualPersonProgress from './VirtualPersonProgress.vue';

const { tm, getRaw } = useModuleI18n('features/welcome');
const { locale } = useI18n();
const t = (key: string, params?: Record<string, string | number>) => tm(`virtualPerson.${key}`, params);
const model = createVirtualPersonState(virtualPersonApi);
const { state } = model;
const confirmDialog = useConfirmDialog();
const reviewForm = ref<{ validate(): Promise<{ valid: boolean }> } | null>(null);
const personaInput = ref<{ focus(): void } | null>(null);
const sources = ['messages', 'documents', 'meetings'] as const;
const countKinds = ['discovered', 'fetched', 'skipped', 'failed'] as const;
const outputKinds = ['persona', 'knowledge_base', 'memory'] as const;
const analysisKinds = ['analysis', 'merge'] as const;
const summaryKinds = ['categories', 'work_topics'] as const;
const running = computed(() => virtualPersonRunning(state.task));
const canApply = computed(() => virtualPersonCanApply(state.task, state.selectedProviderId));
const canSkipPersona = computed(() => virtualPersonCanSkipPersona(state.task));
const promptRules = computed(() => [
  (value: string) => canSkipPersona.value || Boolean(value?.trim()) || t('promptRequired'),
  (value: string) => virtualPersonCharacters(value) <= 3000 || t('promptTooLong'),
]);
const locked = computed(() => running.value || Boolean(state.task?.can_apply));
const selectedProvider = computed(() => state.data?.providers.find(provider => provider.id === state.selectedProviderId));
const taskProvider = computed(() => state.data?.providers.find(provider => provider.id === state.task?.provider_id));
const providerOptions = computed(() => state.data?.providers.map(provider => ({ title: `${provider.name} · ${provider.model}`, value: provider.id })) || []);
const canStart = computed(() => state.data?.account.authorized && selectedProvider.value && !locked.value && !state.busy && !state.loading);
const canCancel = computed(() => state.task && ['collecting', 'analyzing', 'applying', 'ready', 'paused'].includes(state.task.status));
const hasOutputs = computed(() => virtualPersonHasOutputs(state.task));
const finishing = computed(() => Boolean(state.task?.can_use_collected && virtualPersonExtracting(state.task)));
const stageLabel = computed(() => {
  if (!state.task) return '';
  const stages = getRaw('virtualPerson.stages') as Record<string, unknown> | null;
  return typeof stages?.[state.task.stage] === 'string' ? t(`stages.${state.task.stage}`) : t(`states.${state.task.status}`);
});

function issueText(code: string) {
  const issues = getRaw('virtualPerson.issues') as Record<string, unknown> | null;
  return typeof issues?.[code] === 'string' ? t(`issues.${code}`) : t('issues.other');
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
async function retryReviewed() {
  await model.retry(() => askForConfirmationDialog(t('retryDraftConfirm'), confirmDialog));
}

onMounted(model.load);
onUnmounted(model.dispose);
</script>

<style scoped>
.virtual-person-card { margin-block-start: 24px; padding: 24px; border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); border-radius: 16px; background: rgb(var(--v-theme-surface)); }
.virtual-person-header, .virtual-person-heading, .virtual-person-account { display: flex; align-items: center; gap: 12px; }
.virtual-person-header { justify-content: space-between; align-items: flex-start; }
.virtual-person-heading { align-items: flex-start; }
.virtual-person-heading h2 { font-size: 18px; font-weight: 600; }
.virtual-person-heading p { margin-block-start: 4px; font-size: 14px; line-height: 1.6; }
.virtual-person-account { flex-wrap: wrap; font-size: 14px; }
.virtual-person-setup { display: grid; grid-template-columns: minmax(220px, 1fr) auto; gap: 20px; align-items: start; }
.virtual-person-start { align-self: start; }
.virtual-person-task { border-block-start: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); padding-block-start: 20px; }
.virtual-person-table-scroll { overflow-x: auto; }
.virtual-person-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.virtual-person-table caption { text-align: start; font-weight: 500; padding-block-end: 8px; }
.virtual-person-table th, .virtual-person-table td { padding: 9px 12px; text-align: end; border-block-end: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); white-space: nowrap; }
.virtual-person-table th:first-child { text-align: start; padding-inline-start: 0; }
.virtual-person-table thead th { font-weight: 500; color: rgb(var(--v-theme-secondaryText)); }
.virtual-person-details summary { cursor: pointer; font-size: 14px; font-weight: 500; width: fit-content; }
.virtual-person-issues, .virtual-person-summary ul { padding-inline-start: 20px; font-size: 14px; line-height: 1.8; }
.virtual-person-outputs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 20px; }
.virtual-person-summary { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 20px; }
.virtual-person-analysis-progress { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 20px; }
.virtual-person-output { display: flex; flex-direction: column; gap: 5px; font-size: 14px; }
.virtual-person-facts { border: 0; padding: 0; min-inline-size: 0; }
.virtual-person-fact-source { margin-inline-start: 40px; }
.virtual-person-example { border-inline-start: 2px solid rgb(var(--v-theme-primary)); padding-inline-start: 14px; white-space: pre-wrap; }
.virtual-person-evidence { border-block-start: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); padding-block-start: 14px; overflow-wrap: anywhere; }
.virtual-person-evidence p { white-space: pre-wrap; }
@media (max-width: 960px) { .virtual-person-setup { grid-template-columns: 1fr; gap: 12px; } .virtual-person-start { justify-self: start; } }
@media (max-width: 600px) { .virtual-person-card { padding: 18px; } .virtual-person-header { flex-wrap: wrap; } .virtual-person-outputs, .virtual-person-summary, .virtual-person-analysis-progress { grid-template-columns: 1fr; gap: 16px; } .virtual-person-table th, .virtual-person-table td { padding-inline: 8px; } }
</style>
