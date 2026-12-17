<template>
  <ol class="virtual-person-steps" role="list">
    <li v-for="step in steps" :key="step.key" class="virtual-person-step" :class="`virtual-person-step--${step.status}`">
      <v-progress-circular v-if="step.status === 'processing'" indeterminate size="20" width="2" color="primary" aria-hidden="true" />
      <v-icon v-else size="20" :color="step.status === 'completed' ? 'success' : undefined" aria-hidden="true">
        {{ step.status === 'completed' ? 'mdi-check-circle' : step.status === 'partial' ? 'mdi-alert-circle-outline' : step.status === 'empty' ? 'mdi-information-outline' : 'mdi-circle-outline' }}
      </v-icon>
      <div class="virtual-person-step-copy">
        <h4>{{ t(`steps.${step.key}`) }}</h4>
        <p class="text-body-2 text-medium-emphasis">{{ step.detail }}</p>
        <progress v-if="step.key === 'analysis' && step.status === 'processing' && analysisPercent !== null"
          :aria-label="t('steps.analysis')" :aria-valuetext="step.detail" :value="analysisPercent" max="100" />
      </div>
      <v-chip size="small" variant="tonal" :color="step.status === 'completed' ? 'success' : step.status === 'processing' ? 'primary' : undefined"
        :class="{ 'virtual-person-warning': step.status === 'partial' }">
        {{ t(step.status === 'empty' ? memoryEmptyLabel : `stepStates.${step.status}`) }}
      </v-chip>
    </li>
  </ol>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import type { VirtualPersonProgressCount, VirtualPersonTask } from '@/api/virtualPerson';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import { virtualPersonRunning } from './virtualPersonState';

const props = defineProps<{ task: VirtualPersonTask | null; memoryReason: string; collectionRange: string }>();
const { tm } = useModuleI18n('features/welcome');
const { locale } = useI18n();
const t = (key: string, params?: Record<string, string | number>) => tm(`virtualPerson.${key}`, params);
type StepStatus = 'pending' | 'processing' | 'completed' | 'partial' | 'empty';
const memoryEmptyLabel = computed(() => props.task?.outputs.memory.error === 'MEMORY_ONLY_UNCERTAIN' ? 'memoryNotWritten' : 'outputStates.empty');

const analysisPercent = computed(() => {
  const progress = props.task?.progress.analysis;
  return progress?.total ? Math.min(100, Math.round(progress.completed / progress.total * 100)) : null;
});

function phaseStatus(progress: VirtualPersonProgressCount, active: boolean, finished: boolean): StepStatus {
  if (active) return 'processing';
  if (progress.failed || progress.total !== null && progress.completed < progress.total) return 'partial';
  return finished ? 'completed' : 'pending';
}

const steps = computed(() => {
  const task = props.task;
  const running = virtualPersonRunning(task);
  const saving = Boolean(task && Object.values(task.outputs).some(output => output.status !== 'pending'));
  const analyzed = Boolean(task && (task.draft || saving || task.stage === 'consolidating' || ['ready', 'applying', 'completed', 'partial'].includes(task.status)));
  const collected = Boolean(task && (analyzed || task.status === 'analyzing' || task.progress.analysis.total !== null));
  const collectionStatus: StepStatus = !task ? 'pending' : task.status === 'collecting' ? 'processing'
    : Object.values(task.counts).some(count => count.failed) || !collected ? 'partial' : 'completed';
  const analysisStatus = task ? phaseStatus(task.progress.analysis, running && task.status === 'analyzing' && task.stage !== 'consolidating', analyzed) : 'pending';
  const generationOutputs = task ? [task.outputs.persona, task.outputs.knowledge_base] : [];
  let generationStatus: StepStatus = 'pending';
  if (generationOutputs.some(output => ['failed', 'paused', 'conflict', 'unavailable'].includes(output.status)) || task?.draft?.persona_error) generationStatus = 'partial';
  else if (generationOutputs.some(output => output.status === 'processing') || running && task?.stage === 'consolidating') generationStatus = 'processing';
  else if (task?.draft && !saving || generationOutputs.length > 0 && generationOutputs.every(output => output.status === 'completed')) generationStatus = 'completed';
  else if (saving) generationStatus = running ? 'processing' : 'partial';
  const memory = task?.outputs.memory;
  const memoryStatus: StepStatus = !memory || memory.status === 'pending' ? 'pending'
    : memory.status === 'processing' || memory.status === 'completed' || memory.status === 'empty' ? memory.status : 'partial';
  const count = (value: number) => value.toLocaleString(locale.value);
  const analysisDetail = analysisPercent.value === null ? t(analysisStatus === 'partial' ? 'analysisIncomplete' : analyzed ? 'analysisFinished' : task && analysisStatus !== 'pending' ? 'percentagePending' : 'stepDescriptions.analysis')
    : t(analysisStatus === 'partial' ? 'analysisPartial' : 'analysisPercent', { percent: analysisPercent.value.toLocaleString(locale.value) });
  return [
    { key: 'collection', status: collectionStatus, detail: task ? t('collectionCounts', {
      messages: count(task.counts.messages.fetched), documents: count(task.counts.documents.fetched), meetings: count(task.counts.meetings.fetched),
    }) : t('stepDescriptions.collection', { range: t(`collectionSpans.${props.collectionRange}`) }) },
    { key: 'analysis', status: analysisStatus, detail: analysisDetail },
    { key: 'generation', status: generationStatus, detail: task && (task.draft || saving) ? t('generationCounts', {
      personas: count(task.outputs.persona.completed || (task.draft?.persona_prompt ? 1 : 0)),
      topics: count(task.outputs.knowledge_base.completed || task.draft?.knowledge.length || 0),
    }) : t('stepDescriptions.generation') },
    { key: 'memory', status: memoryStatus, detail: memory?.status === 'empty' ? props.memoryReason
      : memory?.status === 'completed' ? t('memoryWritten', { completed: count(memory.completed) })
      : memory?.status === 'processing' ? t(task?.progress.memory.total === null ? 'memoryProgressUnknown' : 'memoryProgress', {
        completed: count(memory.completed), total: count(task?.progress.memory.total || 0), failed: count(memory.failed),
      }) : props.memoryReason || t('stepDescriptions.memory') },
  ];
});
</script>

<style scoped>
.virtual-person-steps { list-style: none; margin: 0; padding: 0; border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); border-radius: 12px; }
.virtual-person-step { display: grid; grid-template-columns: 20px minmax(0, 1fr) auto; align-items: start; gap: 12px 16px; padding: 16px; }
.virtual-person-step + .virtual-person-step { border-block-start: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); }
.virtual-person-step > :first-child { margin-block-start: 2px; }
.virtual-person-step-copy { min-inline-size: 0; }
.virtual-person-step h4 { font-size: 14px; font-weight: 600; line-height: 1.5; }
.virtual-person-step p { margin-block-start: 4px; overflow-wrap: anywhere; }
.virtual-person-step--pending { color: rgba(var(--v-theme-on-surface), var(--v-medium-emphasis-opacity)); }
.virtual-person-step--partial > .v-icon { color: var(--virtual-person-warning-color); }
.virtual-person-warning { color: var(--virtual-person-warning-color); background: rgba(var(--v-theme-warning), .14); }
progress { appearance: none; display: block; inline-size: 100%; block-size: 4px; margin-block-start: 10px; border: 0; border-radius: 4px; overflow: hidden; background: rgba(var(--v-theme-on-surface), .16); }
progress::-webkit-progress-bar { background: transparent; }
progress::-webkit-progress-value { background: rgb(var(--v-theme-primary)); border-radius: 4px; }
progress::-moz-progress-bar { background: rgb(var(--v-theme-primary)); border-radius: 4px; }
@media (max-width: 600px) { .virtual-person-step { grid-template-columns: 20px minmax(0, 1fr); } .virtual-person-step > .v-chip { grid-column: 2; justify-self: start; max-inline-size: 100%; height: auto; min-block-size: 24px; white-space: normal; } }
</style>
