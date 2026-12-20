<template>
  <section v-if="account" class="tms-account-card">
    <header class="tms-account-header">
      <v-icon size="24" color="primary" aria-hidden="true">mdi-account-circle-outline</v-icon>
      <h2>{{ tm('account.title') }}</h2>
    </header>

    <p v-if="account.source === 'local'" class="mt-3">{{ tm('account.local') }}</p>

    <div v-else class="tms-account-details">
    <dl class="tms-account-fields">
      <dt>{{ tm('account.name') }}</dt>
      <dd>{{ user!.username }}</dd>
      <dt>{{ tm('account.account') }}</dt>
      <dd>{{ user!.account }}</dd>
      <dt>{{ tm('account.userId') }}</dt>
      <dd>
        <template v-if="showUserId">
          <code>{{ user!.userId }}</code>
          <v-btn size="x-small" variant="text" @click="copyUserId">
            {{ tm(copied ? 'account.copied' : 'account.copy') }}
          </v-btn>
        </template>
        <v-btn v-else size="x-small" variant="text" @click="showUserId = true">{{ tm('account.showUserId') }}</v-btn>
      </dd>
      <dt>{{ tm('account.userType') }}</dt>
      <dd>{{ user!.userType === 1 ? tm('account.tmsAdmin') : user!.userType }}</dd>
      <dt>{{ tm('account.loginAt') }}</dt>
      <dd>{{ formatTime(user!.login_at) }}</dd>
      <dt>{{ tm('account.expiresAt') }}</dt>
      <dd>{{ formatTime(user!.expires_at) }}</dd>
    </dl>
    <section class="tms-account-permission-panel" :aria-label="tm('account.permissions')">
      <div class="tms-account-permission-heading">
        <h3>{{ tm('account.permissions') }} <span>{{ tm('account.permissionCount', { count: user!.permissions.length }) }}</span></h3>
        <v-btn size="small" variant="text" :aria-expanded="showPermissions" aria-controls="tms-account-permissions" @click="showPermissions = !showPermissions">
          {{ tm(showPermissions ? 'account.hidePermissions' : 'account.showPermissions') }}
        </v-btn>
      </div>
      <ul v-if="showPermissions" id="tms-account-permissions" class="tms-account-permissions">
        <li v-for="permission in user!.permissions" :key="permission"><code>{{ permission }}</code></li>
      </ul>
    </section>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useModuleI18n } from '@/i18n/composables';
import { useAuthStore } from '@/stores/auth';
import { copyToClipboard } from '@/utils/clipboard';

const { tm } = useModuleI18n('features/welcome');
const authStore = useAuthStore();
const account = computed(() => authStore.account);
const user = computed(() => (authStore.account?.source === 'tms' ? authStore.account.tms_user : null));
const showUserId = ref(false);
const showPermissions = ref(false);
const copied = ref(false);

function formatTime(value: string) {
  return new Date(value).toLocaleString();
}

async function copyUserId() {
  copied.value = await copyToClipboard(user.value?.userId || '');
}

onMounted(() => {
  void authStore.loadAccount();
});
</script>

<style scoped>
.tms-account-card { margin-bottom: 20px; padding: 20px; border: 1px solid rgba(var(--v-theme-primary), .08); border-radius: 18px; background: rgb(var(--v-theme-surface)); }
.tms-account-header { display: flex; align-items: center; gap: 12px; }
.tms-account-header h2 { font-size: 18px; font-weight: 700; }
.tms-account-details { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.12fr); gap: 28px; margin-top: 20px; padding-top: 16px; border-top: 1px solid rgba(var(--v-theme-on-surface), .08); }
.tms-account-fields { display: grid; grid-template-columns: max-content 1fr; gap: 8px 16px; margin: 0; }
.tms-account-fields dt { color: rgba(var(--v-theme-on-surface), .62); }
.tms-account-fields dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
.tms-account-permission-panel { min-width: 0; padding-inline-start: 24px; border-inline-start: 1px solid rgba(var(--v-theme-on-surface), .08); }
.tms-account-permission-heading { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.tms-account-permission-heading h3 { font-size: 15px; }
.tms-account-permission-heading h3 span { font-size: 13px; font-weight: 400; color: rgba(var(--v-theme-on-surface), .62); }
.tms-account-permissions { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px 16px; margin: 12px 0 0; padding: 0; list-style: none; }
.tms-account-permissions li { min-width: 0; display: flex; align-items: baseline; gap: 6px; overflow-wrap: anywhere; }
.tms-account-permissions li::before { content: '✓'; color: rgb(var(--v-theme-success)); }
@media (max-width: 900px) {
  .tms-account-details { grid-template-columns: minmax(0, 1fr); gap: 20px; }
  .tms-account-permission-panel { padding: 16px 0 0; border-inline-start: 0; border-top: 1px solid rgba(var(--v-theme-on-surface), .08); }
}
</style>
