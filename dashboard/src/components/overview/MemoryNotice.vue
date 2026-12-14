<template>
  <v-alert
    v-if="status?.enabled && status.state === 'unreachable'"
    type="info"
    variant="tonal"
    class="mb-4"
    :text="tm('memoryNotice.unavailable')"
  />
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue';
import { memoryApi, type MemoryStatus } from '@/api/v1';
import { useModuleI18n } from '@/i18n/composables';
import { memoryData } from '@/views/memory/memoryState';

const { tm } = useModuleI18n('features/welcome');
// Only a failed health check is "unavailable"; no_identity right after login means the first check is still running.
const status = ref<MemoryStatus>();
let refreshTimer: ReturnType<typeof setInterval>;

async function refresh() {
  try {
    status.value = memoryData(await memoryApi.status());
  } catch {
    // The notice is advisory; the memory page reports request failures.
  }
}

onMounted(() => {
  void refresh();
  refreshTimer = setInterval(() => { if (!document.hidden) void refresh(); }, 10000);
});
onUnmounted(() => clearInterval(refreshTimer));
</script>
