<template>
  <section v-if="account" class="tms-account-card">
    <h2 class="tms-account-greeting">{{ tm('account.greeting', { greeting: tm(`greeting.${greetingPeriod}`), name: accountName }) }}</h2>
    <v-dialog
      v-if="user"
      v-model="showPermissions"
      max-width="640"
      scrollable
      aria-labelledby="tms-permissions-title"
      aria-describedby="tms-permissions-account"
    >
      <template #activator="{ props: activatorProps }">
        <v-btn v-bind="activatorProps" size="small" color="primary" variant="tonal" rounded="control" append-icon="mdi-chevron-right">
          {{ tm('account.permissionDetails') }}
          <span class="tms-permission-count">{{ tm('account.permissionCount', { count: permissions.length }) }}</span>
        </v-btn>
      </template>
      <v-card class="tms-permissions-dialog">
        <v-card-title class="text-h3 pa-4 pb-0 pl-6 tms-permissions-heading">
          <div class="tms-permissions-title">
            <span id="tms-permissions-title">{{ tm('account.permissionDetails') }}</span>
            <v-chip size="small" color="primary" variant="tonal">{{ tm('account.permissionCount', { count: permissions.length }) }}</v-chip>
          </div>
          <v-btn icon="mdi-close" size="small" variant="tonal" rounded="control" :aria-label="t('core.common.close')" @click="showPermissions = false" />
        </v-card-title>
        <p id="tms-permissions-account" class="tms-permissions-account">{{ accountName }}</p>
        <v-divider />
        <v-card-text class="tms-permissions-scroll" tabindex="0" role="region" :aria-label="tm('account.permissions')">
          <ul class="tms-account-permissions">
            <li v-for="(permission, index) in permissions" :key="index"><code>{{ permission }}</code></li>
          </ul>
        </v-card-text>
      </v-card>
    </v-dialog>
    <span v-else class="text-body-2 text-medium-emphasis">{{ tm('account.local') }}</span>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { useI18n, useModuleI18n } from '@/i18n/composables';
import { useAuthStore } from '@/stores/auth';

const { tm } = useModuleI18n('features/welcome');
const { t } = useI18n();
const authStore = useAuthStore();
const account = computed(() => authStore.account);
const user = computed(() => (authStore.account?.source === 'tms' ? authStore.account.tms_user : null));
const accountName = computed(() => (account.value?.source === 'tms' ? account.value.tms_user.username : account.value?.username) ?? '');
const permissions = computed(() => user.value?.permissions || []);
const showPermissions = ref(false);
const hour = ref(new Date().getHours());
const greetingPeriod = computed(() => hour.value >= 5 && hour.value < 12 ? 'morning' :
  hour.value >= 12 && hour.value < 18 ? 'afternoon' : 'evening');
let clockTimer: ReturnType<typeof setInterval>;

onMounted(() => {
  void authStore.loadAccount();
  clockTimer = setInterval(() => { hour.value = new Date().getHours(); }, 60_000);
});
onUnmounted(() => clearInterval(clockTimer));
</script>

<style scoped>
.tms-account-card { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; padding: 12px 16px; border: 1px solid rgba(var(--v-theme-primary), .08); border-radius: 18px; background: rgb(var(--v-theme-surface)); }
.tms-account-greeting { min-width: 0; overflow-wrap: anywhere; font-size: 16px; font-weight: 600; }
.tms-permission-count { margin-inline-start: 10px; color: rgba(var(--v-theme-on-surface), .62); font-weight: 400; }
.tms-permissions-dialog { max-height: min(700px, calc(100dvh - 48px)); }
.tms-permissions-heading { display: flex; align-items: center; justify-content: space-between; flex: 0 0 auto; gap: 16px; }
.tms-permissions-title { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; min-width: 0; white-space: normal; }
.tms-permissions-account { flex: 0 0 auto; margin: 4px 24px 16px; color: rgba(var(--v-theme-on-surface), .62); overflow-wrap: anywhere; }
.tms-permissions-scroll { min-height: 0; overflow-y: auto; overscroll-behavior: contain; }
.tms-permissions-scroll:focus-visible { outline: 2px solid rgb(var(--v-theme-primary)); outline-offset: -2px; }
.tms-account-permissions { display: grid; grid-template-columns: minmax(0, 1fr); gap: 4px; margin: 0; padding: 0; list-style: none; }
.tms-account-permissions li { min-width: 0; padding: 10px 12px; border-radius: 8px; }
.tms-account-permissions li:nth-child(even) { background: rgba(var(--v-theme-primary), .04); }
.tms-account-permissions code { display: block; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 13px; line-height: 1.6; }
</style>
