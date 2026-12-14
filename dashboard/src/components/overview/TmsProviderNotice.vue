<template>
  <v-alert
    v-if="status && !status.has_chat_provider"
    type="warning"
    variant="tonal"
    class="mb-4"
    :text="tm('providerNotice.noChatProvider')"
  />
</template>

<script setup lang="ts">
import { computed, onMounted } from 'vue';
import { useModuleI18n } from '@/i18n/composables';
import { useAuthStore } from '@/stores/auth';

const { tm } = useModuleI18n('features/welcome');
const authStore = useAuthStore();
const status = computed(() => authStore.account?.tms_provider);

onMounted(() => {
  if (!authStore.account) void authStore.loadAccount();
});
</script>
