<template>
  <section v-if="account" class="tms-account-card">
    <header class="tms-account-header">
      <v-icon size="24" color="primary" aria-hidden="true">mdi-account-circle-outline</v-icon>
      <h2>{{ tm('account.title') }}</h2>
    </header>

    <p v-if="account.source === 'local'" class="mt-3">{{ tm('account.local') }}</p>

    <dl v-else class="tms-account-fields mt-3">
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
      <dt>{{ tm('account.permissions') }}</dt>
      <dd>
        {{ tm('account.permissionCount', { count: user!.permissions.length }) }}
        <v-btn size="x-small" variant="text" @click="showPermissions = !showPermissions">
          {{ tm(showPermissions ? 'account.hidePermissions' : 'account.showPermissions') }}
        </v-btn>
        <ul v-if="showPermissions" class="tms-account-permissions">
          <li v-for="permission in user!.permissions" :key="permission"><code>{{ permission }}</code></li>
        </ul>
      </dd>
      <dt>{{ tm('account.loginAt') }}</dt>
      <dd>{{ formatTime(user!.login_at) }}</dd>
      <dt>{{ tm('account.expiresAt') }}</dt>
      <dd>{{ formatTime(user!.expires_at) }}</dd>
    </dl>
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
.tms-account-fields { display: grid; grid-template-columns: max-content 1fr; gap: 8px 16px; margin: 0; }
.tms-account-fields dt { color: rgba(var(--v-theme-on-surface), .62); }
.tms-account-fields dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
.tms-account-permissions { margin: 8px 0 0; padding-left: 18px; max-height: 240px; overflow-y: auto; }
</style>
