<template>
  <div class="virtual-person-evidence-meta text-caption text-medium-emphasis">
    <span>{{ t(`evidenceStates.${props.claim.status}`) }}</span>
    <span v-if="calendarDate">{{ t('asOfLabel') }} <time :datetime="calendarDate">{{ calendarDate }}</time></span>
    <ul v-if="props.claim.source_ids.length">
      <li v-for="sourceId in props.claim.source_ids" :key="sourceId">
        <a v-if="sourceUrl(sourceId)" :href="sourceUrl(sourceId)" target="_blank" rel="noopener noreferrer">{{ sourceTitle(sourceId) }}</a>
        <span v-else>{{ sourceTitle(sourceId) }}</span>
      </li>
    </ul>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import type { VirtualPersonDraft, VirtualPersonEvidenceClaim } from '@/api/virtualPerson';
import { useModuleI18n } from '@/i18n/composables';
import { virtualPersonEvidenceUrl } from './virtualPersonState';

const props = defineProps<{
  claim: Pick<VirtualPersonEvidenceClaim, 'source_ids' | 'as_of' | 'status'>;
  evidence: VirtualPersonDraft['evidence'];
}>();
const { tm } = useModuleI18n('features/welcome');
const t = (key: string) => tm(`virtualPerson.${key}`);
// A calendar date has no timezone. Keep its validated value instead of converting it to an instant.
const calendarDate = computed(() => props.claim.as_of && /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/.test(props.claim.as_of) ? props.claim.as_of : null);
const sources = computed(() => new Map(props.evidence.map(entry => [entry.source_id, entry])));
const sourceTitle = (id: string) => sources.value.get(id)?.title || t('unknownSource');
const sourceUrl = (id: string) => virtualPersonEvidenceUrl(sources.value.get(id)?.url || null);
</script>

<style scoped>
.virtual-person-evidence-meta, .virtual-person-evidence-meta ul { display: flex; flex-wrap: wrap; gap: 4px 12px; }
.virtual-person-evidence-meta ul { padding: 0; list-style: none; }
</style>
