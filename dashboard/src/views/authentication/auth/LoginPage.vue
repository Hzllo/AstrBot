<script setup lang="ts">
import AuthLogin from '../authForms/AuthLogin.vue';
import { Moon, Sun, SunMoon } from '@lucide/vue';
import BrandFlow from '@/components/shared/BrandFlow.vue';
import StyledMenu from '@/components/shared/StyledMenu.vue';
import LanguageSwitcher from '@/components/shared/LanguageSwitcher.vue';
import { computed, onMounted, ref } from 'vue';
import { useAuthStore } from '@/stores/auth';
import { useRouter } from 'vue-router';
import { useCustomizerStore } from "@/stores/customizer";
import { useI18n, useModuleI18n } from '@/i18n/composables';
import { useTheme } from 'vuetify';
import { authApi, publicApi, type PublicVersionData } from '@/api/v1';
import { getPluginInstallReturnUrl } from '@/utils/pluginInstallLink.mjs';

const { t: translate } = useI18n();
const router = useRouter();
const authStore = useAuthStore();
const customizer = useCustomizerStore();
const { tm: t } = useModuleI18n('features/auth');
const theme = useTheme();
const authLoginRef = ref<InstanceType<typeof AuthLogin> | null>(null);
const publicVersions = ref<PublicVersionData | null>(null);
const versionDialogVisible = ref(false);
type VersionItem = { key: string; label: string; value: string };
type VersionWarning = { key: string; title: string; message: string };

const themeIcons = { light: Sun, dark: Moon, system: SunMoon };

function setThemeMode(mode: 'light' | 'dark' | 'system') {
  customizer.SET_THEME_MODE(mode);
  theme.global.name.value = customizer.uiTheme;
}

const versionValues = computed(() => {
  const versions = publicVersions.value;
  if (!versions) {
    return { webui: '', runtime: '', code: '' };
  }

  return {
    webui: String(versions.webui_version || '').trim(),
    runtime: String(versions.astrbot_version || '').trim(),
    code: String(versions.astrbot_code_version || '').trim(),
  };
});

const normalizedVersionValues = computed(() => {
  return {
    webui: versionValues.value.webui.replace(/^v/i, ''),
    runtime: versionValues.value.runtime.replace(/^v/i, ''),
    code: versionValues.value.code.replace(/^v/i, ''),
  };
});

const versionWarnings = computed(() => {
  const normalized = normalizedVersionValues.value;
  const warnings: VersionWarning[] = [];

  if (normalized.webui && normalized.runtime && normalized.webui !== normalized.runtime) {
    warnings.push({
      key: 'webui-runtime',
      title: t('versions.webuiMismatchTitle'),
      message: t('versions.webuiMismatchMessage'),
    });
  }
  if (normalized.runtime && normalized.code && normalized.runtime !== normalized.code) {
    warnings.push({
      key: 'runtime-code',
      title: t('versions.runtimeMismatchTitle'),
      message: t('versions.runtimeMismatchMessage'),
    });
  }

  return warnings;
});

const versionItems = computed(() => {
  const runtime = versionValues.value.runtime;
  return runtime
    ? [{ key: 'astrbot', label: t('versions.astrbotRuntime'), value: runtime }]
    : [];
});

onMounted(async () => {
  publicApi.versions()
    .then((res) => {
      publicVersions.value = res.data?.data || null;
    })
    .catch((error) => {
      if (import.meta.env.DEV) {
        console.warn('Failed to load public versions:', error);
      }
    });

  // 检查用户是否已登录，如果已登录则重定向
  if (authStore.has_token()) {
    const onboardingCompleted = await authStore.checkOnboardingCompleted();
    if (onboardingCompleted) {
      router.push('/dashboard/default');
    } else {
      router.push('/welcome');
    }
    return;
  }

  try {
    const setupStatus = await authApi.setupStatus();
    if (
      setupStatus.data?.data?.setup_required &&
      setupStatus.data?.data?.skip_default_password_auth
    ) {
      const redirect = getPluginInstallReturnUrl(router, router.currentRoute.value.query.redirect);
      router.replace({ path: '/auth/setup', query: { redirect } });
      return;
    }
  } catch {
    // Keep the normal login flow if setup status is unavailable.
  }
});
</script>

<template>
  <div class="login-page-container haulbot-shell" :class="{ 'is-dark': theme.current.value.dark }" data-tauri-drag-region>
    <BrandFlow v-if="!theme.current.value.dark" login />
    <v-card class="login-card" variant="flat">
      <header class="login-header">
        <img src="/haulgo-logo.png" alt="HAULGO LOGISTICS" class="haulbot-login-logo">
        <div class="login-tools">
          <LanguageSwitcher :activator-props="{ 'aria-label': translate('core.common.language') }" />
          <StyledMenu location="bottom center" offset="12">
            <template #activator="{ props }">
              <v-btn v-bind="props" icon variant="text" size="small" :aria-label="t('theme.title')">
                <component :is="themeIcons[customizer.themeMode]" :size="18" aria-hidden="true" />
                <v-tooltip activator="parent" location="top">{{ t('theme.title') }}</v-tooltip>
              </v-btn>
            </template>
            <v-list-item
              v-for="(icon, mode) in themeIcons"
              :key="mode"
              class="styled-menu-item"
              :class="{ 'styled-menu-item-active': customizer.themeMode === mode }"
              :active="customizer.themeMode === mode"
              @click="setThemeMode(mode)"
            >
              <template #prepend>
                <component :is="icon" :size="16" class="mr-3" aria-hidden="true" />
              </template>
              <v-list-item-title>{{ t(`theme.${mode}`) }}</v-list-item-title>
            </v-list-item>
          </StyledMenu>
        </div>
      </header>
      <h1 v-if="authLoginRef?.stage === 'totp' || authLoginRef?.stage === 'recovery'" class="text-h3 mt-6">
        {{ t('logo.totpTitle') }}
      </h1>
      <AuthLogin ref="authLoginRef" />
      <div v-if="versionItems.length" class="login-version-info">
        <span v-for="item in versionItems" :key="item.key" class="login-version-item">
          <span class="login-version-label">{{ item.label }}</span>
          <span class="login-version-value">{{ item.value }}</span>
        </span>
        <v-btn
          v-if="versionWarnings.length"
          class="version-help-btn"
          icon
          variant="text"
          size="x-small"
          :aria-label="t('versions.mismatchTooltip')"
          @click="versionDialogVisible = true"
        >
          <v-icon size="16">mdi-help-circle-outline</v-icon>
          <v-tooltip activator="parent" location="top">
            {{ t('versions.mismatchTooltip') }}
          </v-tooltip>
        </v-btn>
      </div>
    </v-card>
    <v-dialog v-model="versionDialogVisible" max-width="460">
      <v-card class="version-dialog-card">
        <v-card-title class="text-h3 pa-4 pb-0 pl-6 version-dialog-title">
          <v-icon size="20" color="warning">mdi-alert-circle-outline</v-icon>
          <span>{{ t('versions.dialogTitle') }}</span>
        </v-card-title>
        <v-card-text class="version-dialog-content">
          <div
            v-for="warning in versionWarnings"
            :key="warning.key"
            class="version-warning-block"
          >
            <div class="version-warning-title">{{ warning.title }}</div>
            <div class="version-warning-message">{{ warning.message }}</div>
          </div>
        </v-card-text>
        <v-card-actions class="version-dialog-actions">
          <v-spacer />
          <v-btn color="primary" variant="text" @click="versionDialogVisible = false">
            {{ t('versions.close') }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </div>
</template>

<style lang="scss" scoped>
.login-page-container {
  position: relative;
  isolation: isolate;
  display: flex;
  width: 100%;
  height: 100dvh;
  padding: 24px 16px;
  overflow: auto;
}

.login-page-container:not(.is-dark) {
  background: var(--haulbot-card);
}

.login-page-container .login-card {
  flex: none;
  width: min(410px, 100%);
  margin: auto;
  padding: 34px clamp(18px, 6vw, 29px);
  border: 1px solid;
  border-color: #fffe #fff8 #fff7 #fffd;
  border-radius: 24px;
  color: var(--haulbot-text);
  background: linear-gradient(140deg, #ffffff42, transparent 56%),
    rgba(var(--v-theme-surface), .64);
  -webkit-backdrop-filter: blur(24px) saturate(135%);
  backdrop-filter: blur(24px) saturate(135%);
  box-shadow: inset 1px 1px 0 #fffb, inset -1px -1px 2px #a9cffa4a,
    0 3px 8px #153c710d, 0 16px 52px #133a6a24;
}

.login-header, .login-tools {
  display: flex;
  align-items: center;
}

.login-header {
  justify-content: space-between;
  height: 34px;
}

.haulbot-login-logo {
  width: min(172px, 56%);
  height: auto;
  margin-inline-start: -4%;
}

.login-tools {
  gap: 9px;
}

.login-tools :deep(.v-btn.v-btn--icon) {
  width: 34px !important;
  height: 34px !important;
  margin: 0;
  border: 1px solid var(--haulbot-line);
  border-radius: var(--astrbot-radius-control) !important;
  background: rgba(var(--v-theme-lightprimary), .75);
  color: rgb(var(--v-theme-secondary));
}

.is-dark .login-card {
  background: rgba(var(--v-theme-surface), .78);
  border-color: #b0dfff66 #80bbff33 #80bbff22 #b0dfff55;
  box-shadow: inset 1px 1px 0 #b0dfff22, 0 16px 52px #020b1b66;
}

.is-dark .haulbot-login-logo {
  background: white;
  border-radius: var(--astrbot-radius-control);
  margin: 0;
  width: min(152px, 56%);
}

@media (prefers-reduced-transparency: reduce) {
  .login-page-container .login-card {
    background: var(--haulbot-card);
    -webkit-backdrop-filter: none;
    backdrop-filter: none;
  }
}

.login-version-info {
  align-items: center;
  color: var(--haulbot-sub);
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  justify-content: center;
  line-height: 1.45;
  margin-top: 34px;
  text-align: center;
  font-size: 12px;
}

.login-version-item {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.login-version-label {
  margin-right: 4px;
}

.version-help-btn {
  color: rgba(var(--v-theme-warning), 0.95);
  margin-left: -2px;
}

.version-dialog-card {
  border-radius: 8px !important;
}

.version-dialog-title {
  align-items: center;
  display: flex;
  gap: 8px;
}

.version-dialog-content {
  padding-top: 4px !important;
}

.version-warning-block + .version-warning-block {
  margin-top: 14px;
}

.version-warning-title {
  color: rgba(var(--v-theme-on-surface), 0.88);
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 6px;
}

.version-warning-message {
  color: rgba(var(--v-theme-on-surface), 0.68);
  font-size: 13px;
  line-height: 1.65;
}

.version-dialog-actions {
  padding-top: 0;
}
</style>
