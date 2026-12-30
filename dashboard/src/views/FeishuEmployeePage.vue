<template>
  <div class="feishu-employee-page">
    <header class="feishu-employee-page__header">
      <div>
        <h1 class="text-h2">{{ t('core.navigation.feishuEmployee') }}</h1>
        <p class="text-body-1 text-medium-emphasis mt-3">{{ tm('employee.pageDescription') }}</p>
      </div>
      <v-btn type="button" variant="text" to="/platforms">{{ tm('employee.backToBots') }}</v-btn>
    </header>
    <section class="feishu-employee-page__account">
      <FeishuEmployeeAuthorization @status="onAccountStatus">
        <VirtualPersonCard ref="virtualPerson" compact />
      </FeishuEmployeeAuthorization>
      <v-alert type="warning" variant="tonal" density="compact" class="mt-4 feishu-employee-page__warning"
        :class="{ 'feishu-employee-page__warning--light': !theme.current.value.dark }">
        {{ tm('employee.sharedReauthorizationHint') }}
      </v-alert>
    </section>
    <p class="text-body-2 text-medium-emphasis mt-4">{{ tm('employee.botSettingsHint') }}</p>
    <p class="text-body-2 text-medium-emphasis mt-2">{{ tm('employee.leaveHint') }}</p>
  </div>
</template>

<script setup lang="ts">
import FeishuEmployeeAuthorization from '@/components/platform/FeishuEmployeeAuthorization.vue';
import VirtualPersonCard from '@/components/overview/VirtualPersonCard.vue';
import { ref } from 'vue';
import { useTheme } from 'vuetify';
import { useI18n, useModuleI18n } from '@/i18n/composables';

const { t } = useI18n();
const theme = useTheme();
const { tm } = useModuleI18n('features/platform');
const virtualPerson = ref<InstanceType<typeof VirtualPersonCard> | null>(null);
let accountStatus = '';

// Authorizing on this page changes what the card can do; reload it when the account status changes.
function onAccountStatus(state: { status?: string }) {
  const next = state?.status || '';
  if (accountStatus && next !== accountStatus) void virtualPerson.value?.reload();
  accountStatus = next;
}
</script>

<style scoped>
.feishu-employee-page { max-width: 1200px; margin: 0 auto; padding: 16px 12px 12px; }
.feishu-employee-page__header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 16px; margin-bottom: 24px; }
.feishu-employee-page__account { border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity)); border-radius: 16px; padding: 20px 22px; }
.feishu-employee-page__warning :deep(.v-alert__content) { color: rgba(var(--v-theme-on-surface), .76); }
/* The light theme's warning yellow is under 3:1 as an icon. */
.feishu-employee-page__warning--light :deep(.v-alert__prepend) { color: rgba(var(--v-theme-on-surface), .7); }
</style>
