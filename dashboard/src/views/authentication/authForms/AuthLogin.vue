<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { authApi } from '@/api/v1';
import { useAuthStore } from '@/stores/auth';
import { useModuleI18n } from '@/i18n/composables';
import { useToast } from '@/utils/toast';
import { getDesktopRuntimeInfo } from '@/utils/desktopRuntime';
import AuthStageAccount from './stages/AuthStageAccount.vue';
import AuthStageTotp from './stages/AuthStageTotp.vue';
import AuthStageRecovery from './stages/AuthStageRecovery.vue';

const { tm: t } = useModuleI18n('features/auth');
const authStore = useAuthStore();

const username = ref('');
const password = ref('');
const totpCode = ref('');
const trustTotpDevice = ref(false);
const recoveryCode = ref('');
const loading = ref(false);
const apiError = ref<string | { key: 'tms.switchInDesktop' | 'tms.switchFailed' }>('');
const stage = ref<'account' | 'totp' | 'recovery'>('account');
const source = ref<'tms' | 'local'>('tms');
const localLoginEnabled = ref(false);
const environmentOverridden = ref(false);
const toast = useToast();
const PROVIDER_NOTICES = ['no_config', 'stale', 'fetch_failed'];
const PROVIDER_REASONS = ['NO_DEFAULT_CONFIG', 'CONFIG_DISABLED', 'NO_API_KEY'];

onMounted(async () => {
  try {
    const res = await authApi.setupStatus();
    localLoginEnabled.value = res.data?.data?.local_login_enabled === true;
    environmentOverridden.value = res.data?.data?.environment_overridden === true;
  } catch {
    localLoginEnabled.value = false;
  }
});

function showProviderNotice() {
  const notice = authStore.providerNotice;
  authStore.providerNotice = null;
  if (!notice || !PROVIDER_NOTICES.includes(notice.notice)) return;
  const reason = notice.notice === 'no_config' && PROVIDER_REASONS.includes(notice.reason || '')
    ? ` ${t(`tms.providerReasons.${notice.reason}`)}`
    : '';
  toast.warning(`${t(`tms.providerNotices.${notice.notice}`)}${reason}`);
}

function toggleSource() {
  if (loading.value) return;
  source.value = source.value === 'tms' ? 'local' : 'tms';
  apiError.value = '';
}

function resetTotpStage() {
  totpCode.value = '';
  trustTotpDevice.value = false;
}

function goToAccountStage() {
  stage.value = 'account';
  apiError.value = '';
  resetTotpStage();
}

function goToTotpStage() {
  stage.value = 'totp';
  apiError.value = '';
}

function goToRecoveryStage() {
  stage.value = 'recovery';
  apiError.value = '';
  recoveryCode.value = '';
}

async function confirmAccountSwitch(requestId: string): Promise<boolean> {
  const { bridge, isDesktopRuntime } = await getDesktopRuntimeInfo();
  if (!isDesktopRuntime || !bridge?.switchAccount) {
    apiError.value = { key: 'tms.switchInDesktop' };
    return false;
  }
  const result = await bridge.switchAccount(requestId).catch(() => null);
  if (result?.ok) return true;
  if (result?.reason !== 'cancelled') apiError.value = { key: 'tms.switchFailed' };
  return false;
}

async function submitAccountStage() {
  if (loading.value || !username.value || !password.value) {
    return;
  }
  loading.value = true;
  apiError.value = '';
  try {
    const res = await authStore.login(
      username.value,
      password.value,
      undefined,
      false,
      source.value,
      confirmAccountSwitch,
    );
    if (res === 'totp_required') {
      goToTotpStage();
    } else if (res === 'switch_failed') {
      apiError.value = { key: 'tms.switchFailed' };
    } else if (res === 'upgrade_recovery_required') {
      return;
    } else {
      showProviderNotice();
    }
  } catch (err) {
    apiError.value = String(err || '') || 'Login failed';
  } finally {
    loading.value = false;
  }
}

async function submitTotpStage() {
  if (!totpCode.value) {
    return;
  }
  loading.value = true;
  apiError.value = '';
  try {
    await authStore.login(
      username.value,
      password.value,
      totpCode.value,
      trustTotpDevice.value,
      source.value,
    );
  } catch (err) {
    apiError.value = String(err || '') || 'Verification failed';
  } finally {
    loading.value = false;
  }
}

defineExpose({ stage });

async function submitRecoveryStage() {
  if (!recoveryCode.value) {
    return;
  }
  loading.value = true;
  apiError.value = '';
  try {
    await authStore.login(
      username.value,
      password.value,
      recoveryCode.value,
      false,
      source.value,
    );
  } catch (err) {
    apiError.value = String(err || '') || 'Recovery login failed';
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="mt-4 login-form">
    <v-alert
      v-if="environmentOverridden"
      type="warning"
      variant="tonal"
      density="compact"
      class="mb-4"
      :text="t('tms.testEnvironment')"
    />
    <template v-if="stage === 'account'">
      <AuthStageAccount
        :username="username"
        :password="password"
        :loading="loading"
        :tms="source === 'tms'"
        @update:username="(value) => (username = value)"
        @update:password="(value) => (password = value)"
        @submit="submitAccountStage"
      />
      <div v-if="localLoginEnabled" class="mt-4 text-center">
        <a href="#" class="text-body-2" @click.prevent="toggleSource">
          {{ t(source === 'tms' ? 'tms.useLocal' : 'tms.useTms') }}
        </a>
      </div>
    </template>

    <AuthStageTotp
      v-else-if="stage === 'totp'"
      :username="username"
      :code="totpCode"
      :trust-device="trustTotpDevice"
      :loading="loading"
      @update:code="(value) => (totpCode = value)"
      @update:trust-device="(value) => (trustTotpDevice = value)"
      @submit="submitTotpStage"
      @back="goToAccountStage"
      @use-recovery="goToRecoveryStage"
    />

    <AuthStageRecovery
      v-else
      :code="recoveryCode"
      :loading="loading"
      @update:code="(value) => (recoveryCode = value)"
      @submit="submitRecoveryStage"
      @back="goToTotpStage"
    />

    <div v-if="apiError" class="mt-4 error-container">
      <v-alert color="error" variant="tonal" icon="mdi-alert-circle" border="start">
        {{ typeof apiError === 'string' ? apiError : t(apiError.key) }}
      </v-alert>
    </div>
  </div>
</template>

<style lang="scss">
.login-form {
  .v-text-field .v-field--active input {
    font-weight: 500;
  }

  .input-field,
  .pwd-input {
    .v-field__field {
      padding-top: 5px;
      padding-bottom: 5px;
    }

    .v-field__outline {
      opacity: 0.7;
    }

    &:hover .v-field__outline {
      opacity: 0.9;
    }

    .v-field--focused .v-field__outline {
      opacity: 1;
    }

    .v-field__prepend-inner {
      padding-right: 8px;
      opacity: 0.7;
    }
  }

  .pwd-input {
    position: relative;

    .v-input__append {
      position: absolute;
      right: 10px;
      top: 50%;
      transform: translateY(-50%);
      opacity: 0.7;

      &:hover {
        opacity: 1;
      }
    }
  }

  .login-btn {
    margin-top: 12px;
    height: 48px;
    transition: all 0.3s ease;
    letter-spacing: 0.5px;
    border-radius: 8px !important;

    &:hover {
      transform: translateY(-2px);
      box-shadow: 0 5px 15px rgba(94, 53, 177, 0.2) !important;
    }

    .login-btn-text {
      font-size: 1.05rem;
      font-weight: 500;
    }
  }

  .error-container {
    .v-alert {
      border-left-width: 4px !important;
    }
  }

  .account-stage-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 6px 0 4px;
  }

  .account-stage-user {
    font-size: 0.95rem;
    font-weight: 600;
    color: rgba(var(--v-theme-on-surface), 0.85);
  }

}
</style>
