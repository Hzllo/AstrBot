<template>
  <v-alert
    v-if="status?.enabled && status.state !== 'ready'"
    type="info"
    variant="tonal"
    class="mb-4"
    :text="tm('memoryNotice.unavailable')"
  />
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { memoryApi, type MemoryStatus } from '@/api/v1';
import { useModuleI18n } from '@/i18n/composables';
import { memoryData } from '@/views/memory/memoryState';

const { tm } = useModuleI18n('features/welcome');
const status = ref<MemoryStatus>();

onMounted(async () => {
  try {
    status.value = memoryData(await memoryApi.status());
  } catch {
    // The notice is advisory; the memory page reports request failures.
  }
});
</script>
