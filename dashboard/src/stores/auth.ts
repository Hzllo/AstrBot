import { defineStore } from 'pinia';
import { clampChatSidebarWidth, useCustomizerStore } from '@/stores/customizer';
import { chatPreferences } from '@/utils/chatPreferences';
import { router } from '@/router';
import { getPluginInstallReturnUrl } from '@/utils/pluginInstallLink.mjs';
import {
  authApi,
  providerApi,
  systemConfigApi,
  UPGRADE_RECOVERY_EVENT,
  UPGRADE_RECOVERY_TOKEN_KEY,
  type ApiEnvelope,
  type AuthAccount,
  type VersionData,
} from '@/api/v1';
import { getAuthSession, httpClient, setAuthToken } from '@/api/http';
import { useProviderModelSelection } from '@/composables/useProviderModelSelection';

export const useAuthStore = defineStore("auth", {
  state: () => ({
    // @ts-ignore
    username: '',
    returnUrl: null,
    account: null as AuthAccount | null,
    // Set by a TMS login; the login form turns it into a toast.
    providerNotice: null as { notice: string; reason: string | null } | null,
  }),
  actions: {
    async finishAuthenticatedSession(data: any, continueSetup = false): Promise<void> {
      // `username` is the local data owner; the TMS identity lives in `account`.
      this.username = data.username;
      this.account = data.tms_user ? { source: 'tms', tms_user: data.tms_user } : null;
      this.providerNotice = data.provider_notice
        ? { notice: data.provider_notice, reason: data.provider_reason ?? null }
        : null;
      localStorage.setItem('user', this.username);
      setAuthToken(data.token);
      useProviderModelSelection();
      const customizer = useCustomizerStore();
      const preferences = chatPreferences().global;
      customizer.chatNavigationInSidebar = preferences.navigationInSidebar === true;
      customizer.chatSidebarWidth = clampChatSidebarWidth(preferences.sidebarWidth);
      const passwordUpgradeRequired = !!data?.password_upgrade_required;
      const md5PwdHint = !!data?.md5_pwd_hint;
      const passwordWarning =
        !!data?.change_pwd_hint ||
        (md5PwdHint && !passwordUpgradeRequired);
      if (passwordWarning) {
        localStorage.setItem('change_pwd_hint', 'true');
        if (md5PwdHint && !passwordUpgradeRequired) {
          localStorage.setItem('md5_pwd_hint', 'true');
        } else {
          localStorage.removeItem('md5_pwd_hint');
        }
      } else {
        localStorage.removeItem('change_pwd_hint');
        localStorage.removeItem('md5_pwd_hint');
      }
      if (passwordUpgradeRequired) {
        localStorage.setItem('password_upgrade_required', 'true');
      } else {
        localStorage.removeItem('password_upgrade_required');
      }

      const installReturnUrl = getPluginInstallReturnUrl(
        router,
        router.currentRoute.value.query.redirect || this.returnUrl,
      );
      this.returnUrl = null;
      if (passwordWarning) {
        router.replace({ path: '/auth/setup', query: { redirect: installReturnUrl } });
        return;
      }
      if (continueSetup && data?.onboarding_required === true) {
        router.replace(
          installReturnUrl
            ? { path: '/chat/onboarding', query: { redirect: installReturnUrl } }
            : '/chat/onboarding',
        );
      } else if (installReturnUrl) {
        router.replace(installReturnUrl);
      } else if (await this.checkOnboardingCompleted()) {
        router.push('/dashboard/default');
      } else {
        router.push('/welcome');
      }
    },
    async login(
      username: string,
      password: string,
      code?: string,
      trustDeviceToken = false,
      source: 'tms' | 'local' = 'tms',
    ): Promise<'totp_required' | 'upgrade_recovery_required' | void> {
      try {
        const res = await authApi.login({
          username,
          password,
          code,
          trust_device_flag: trustDeviceToken,
          source,
        });

        if (res.data.status === 'error') {
          return Promise.reject(res.data.message);
        }

        const legacyToken = String(res.data.data?.token || '');
        if (res.legacyFallback && legacyToken) {
          const versionRes = await httpClient.get<ApiEnvelope<VersionData>>(
            '/api/stat/version',
            {
              headers: {
                Authorization: `Bearer ${legacyToken}`,
              },
              validateStatus: () => true,
            },
          );
          const versionData = versionRes.data?.data || {};
          const coreVersion = String(versionData.version || '')
            .trim()
            .replace(/^v/i, '');
          const dashboardVersion = String(versionData.dashboard_version || '')
            .trim()
            .replace(/^v/i, '');
          if (
            versionRes.status < 400 &&
            coreVersion &&
            dashboardVersion &&
            coreVersion !== dashboardVersion
          ) {
            sessionStorage.setItem(UPGRADE_RECOVERY_TOKEN_KEY, legacyToken);
            window.dispatchEvent(
              new CustomEvent(UPGRADE_RECOVERY_EVENT, {
                detail: {
                  version: versionData.version,
                  dashboard_version: versionData.dashboard_version,
                  blocking: true,
                },
              }),
            );
            return 'upgrade_recovery_required';
          }
        }

        await this.finishAuthenticatedSession(res.data.data);
      } catch (error: any) {
        if (error?.response?.status === 401 && error.response?.data?.data?.totp_required) {
          return 'totp_required';
        }
        return Promise.reject(error?.response?.data?.message || error);
      }
    },
    async setup(
      username: string,
      password: string,
      confirmPassword: string,
    ): Promise<void> {
      try {
        const res = await authApi.setup({
          username,
          password,
          confirm_password: confirmPassword,
        });

        if (res.data.status === 'error') {
          return Promise.reject(res.data.message);
        }

        await this.finishAuthenticatedSession(res.data.data, true);
      } catch (error) {
        return Promise.reject(error);
      }
    },
    async checkOnboardingCompleted(): Promise<boolean> {
      try {
        // 1. 检查平台配置
        const platformRes = await systemConfigApi.get();
        const systemConfig = (platformRes.data.data as any).config || {};
        const hasPlatform = (systemConfig.platform || []).length > 0;
        if (!hasPlatform) return false;

        // 2. 检查提供者配置
        const providerRes = await providerApi.schema();
        const providers = providerRes.data.data?.providers || [];
        const sources = providerRes.data.data?.provider_sources || [];
        const sourceMap = new Map();
        sources.forEach((s: any) => sourceMap.set(s.id, s.provider_type));

        const hasProvider = providers.some((provider: any) => {
          if (provider.provider_type) return provider.provider_type === 'chat_completion';
          if (provider.provider_source_id) {
            const type = sourceMap.get(provider.provider_source_id);
            if (type === 'chat_completion') return true;
          }
          return String(provider.type || '').includes('chat_completion');
        });

        return hasProvider;
      } catch (e) {
        console.error('Failed to check onboarding status:', e);
        return false;
      }
    },
    async loadAccount(): Promise<AuthAccount | null> {
      try {
        const res = await authApi.me();
        this.account = res.data.status === 'ok' ? res.data.data : null;
      } catch {
        // A 401 is handled globally by redirecting to the login page.
        this.account = null;
      }
      return this.account;
    },
    async logout() {
      const session = getAuthSession();
      // The server clears TMS-issued providers only for an authenticated session.
      await authApi.logout().catch(() => undefined);
      if (session !== getAuthSession()) return;
      this.username = '';
      this.account = null;
      useProviderModelSelection().resetSelection();
      useCustomizerStore().chatNavigationInSidebar = false;
      try {
        localStorage.removeItem('user');
        setAuthToken(null);
        localStorage.removeItem('change_pwd_hint');
        localStorage.removeItem('md5_pwd_hint');
        localStorage.removeItem('password_upgrade_required');
      } catch {
        // Storage availability must not prevent logout or the in-memory reset.
      }
      router.push('/auth/login');
    },
    has_token(): boolean {
      return !!localStorage.getItem('token');
    }
  }
});
