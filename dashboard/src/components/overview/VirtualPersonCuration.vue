<template>
  <div class="virtual-person-curation">
    <details class="virtual-person-curation-section" open>
      <summary>{{ t('knowledge', { count: props.draft.knowledge.length }) }}</summary>
      <p class="text-body-2 text-medium-emphasis mt-2">{{ t('knowledgeHint') }}</p>
      <article v-for="topic in props.draft.knowledge" :key="topic.id" class="mt-4">
        <h3 class="text-subtitle-1 font-weight-medium">{{ topic.title }}</h3>
        <p v-if="topic.scope" class="text-caption text-medium-emphasis">{{ t('scopeLabel', { scope: topic.scope }) }}</p>
        <section v-for="(section, index) in topic.sections" :key="index" class="mt-3">
          <h4 class="text-body-2 font-weight-medium">{{ section.heading }}</h4>
          <p class="virtual-person-curated-text text-body-2 my-1">{{ section.text }}</p>
          <VirtualPersonEvidenceMeta :claim="section" :evidence="props.draft.evidence" />
        </section>
      </article>
      <p v-if="!props.draft.knowledge.length" class="text-body-2 mt-3">{{ t('noKnowledge') }}</p>
    </details>
    <details v-if="props.draft.profile.length" class="virtual-person-curation-section">
      <summary>{{ t('profileEvidence', { count: props.draft.profile.length }) }}</summary>
      <article v-for="(claim, index) in props.draft.profile" :key="index" class="mt-3">
        <h3 class="text-body-2 font-weight-medium">{{ t(`profileKinds.${claim.kind}`) }}</h3>
        <p class="virtual-person-curated-text text-body-2 my-1">{{ claim.text }}</p>
        <VirtualPersonEvidenceMeta :claim="claim" :evidence="props.draft.evidence" />
      </article>
    </details>
    <details v-if="props.draft.style.length" class="virtual-person-curation-section">
      <summary>{{ t('styleEvidence', { count: props.draft.style.length }) }}</summary>
      <article v-for="(style, index) in props.draft.style" :key="index" class="mt-3">
        <h3 class="text-body-2 font-weight-medium">{{ style.trait || t('sampleOnly') }}</h3>
        <p v-if="style.scope" class="text-caption text-medium-emphasis">{{ t('scopeLabel', { scope: style.scope }) }}</p>
        <blockquote v-for="(example, exampleIndex) in style.examples" :key="exampleIndex" class="virtual-person-style-example my-2">
          <p class="virtual-person-curated-text text-body-2">{{ example.quote }}</p>
          <footer class="text-caption text-medium-emphasis mt-1">{{ sourceTitle(example.source_id) }}</footer>
        </blockquote>
      </article>
    </details>
  </div>
</template>

<script setup lang="ts">
import type { VirtualPersonDraft } from '@/api/virtualPerson';
import { useModuleI18n } from '@/i18n/composables';
import VirtualPersonEvidenceMeta from './VirtualPersonEvidenceMeta.vue';

const props = defineProps<{ draft: VirtualPersonDraft }>();
const { tm } = useModuleI18n('features/welcome');
const t = (key: string, params?: Record<string, string | number>) => tm(`virtualPerson.${key}`, params);
const sourceTitle = (id: string) => props.draft.evidence.find(entry => entry.source_id === id)?.title || t('unknownSource');
</script>

<style scoped>
.virtual-person-curation { display: grid; gap: 20px; margin-block-start: 20px; }
.virtual-person-curation-section summary { cursor: pointer; font-size: 14px; font-weight: 500; width: fit-content; }
.virtual-person-curated-text { white-space: pre-wrap; overflow-wrap: anywhere; }
.virtual-person-style-example { border-inline-start: 3px solid rgba(var(--v-border-color), var(--v-border-opacity)); padding-inline-start: 12px; }
</style>
