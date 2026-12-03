<template>
  <div class="virtual-person-progress">
    <p class="text-body-2">
      <strong>{{ props.label }}</strong>
      <span class="text-medium-emphasis">{{ countText }}</span>
    </p>
    <progress v-if="props.progress.total !== null && props.progress.total > 0" :aria-label="props.label" :aria-valuetext="countText"
      :value="props.progress.completed" :max="props.progress.total" />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import type { VirtualPersonProgressCount } from '@/api/virtualPerson';
import { useI18n, useModuleI18n } from '@/i18n/composables';

const props = defineProps<{
  label: string;
  unit: 'batches' | 'topics' | 'summaries';
  progress: VirtualPersonProgressCount;
}>();
const { tm } = useModuleI18n('features/welcome');
const { locale } = useI18n();
const countText = computed(() => tm(
  `virtualPerson.${props.progress.total === null ? 'progressUnknown' : 'progressKnown'}`,
  {
    completed: props.progress.completed.toLocaleString(locale.value),
    failed: props.progress.failed.toLocaleString(locale.value),
    total: props.progress.total?.toLocaleString(locale.value) || '',
    unit: tm(`virtualPerson.progressUnits.${props.unit}`),
  },
));
</script>

<style scoped>
.virtual-person-progress p { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 12px; }
.virtual-person-progress progress { inline-size: 100%; accent-color: rgb(var(--v-theme-primary)); }
</style>
