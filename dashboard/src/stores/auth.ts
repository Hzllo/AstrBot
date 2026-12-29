import { defineStore } from 'pinia';
import { clampChatSidebarWidth, useCustomizerStore } from '@/stores/customizer';
import { CHAT_PREFERENCES_KEY, chatPreferences } from '@/utils/chatPreferences';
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
import { authSession, getAuthSession, httpClient, setAuthToken } from '@/api/http';
import { useProviderModelSelection } from '@/composables/useProviderModelSelection';

const LOCAL_DATA_ID = 'haulbot.localDataId';

function clearSiteData() {
  localStorage.clear();
  sessionStorage.clear();
}

export const useAuthStore = defineStore("auth", {
  state: () => ({
    // @ts-ignore
    username: '',
    returnUrl: null as string | null,
    account: null as AuthAccount | null,
    authOperationVersion: 0,
    // Set by a TMS login; the login form turns it into a toast.
    providerNotice: null as { notice: string; reason: string | null } | null,
  }),
  actions: {
    async finishAuthenticatedSession(
      data: any,
      operationVersion: number,
      mode: 'login' | 'setup' | 'reload',
    ): Promise<void> {
      if (operationVersion !== this.authOperationVersion) return;
      // The dashboard username is shared across TMS sign-ins.
      this.username = data.username;
      this.account = data.tms_user ? { source: 'tms', tms_user: data.tms_user } : null;
      this.providerNotice = data.provider_notice
        ? { notice: data.provider_notice, reason: data.provider_reason ?? null }
        : null;
      localStorage.setItem('user', this.username);
      authSession.value = { expiresAt: data.tms_user?.expires_at };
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
      if (mode === 'setup' && data?.onboarding_required === true) {
        router.replace(
          installReturnUrl
            ? { path: '/chat/onboarding', query: { redirect: installReturnUrl } }
            : '/chat/onboarding',
        );
        return;
      }
      const target = installReturnUrl ||
        (await this.checkOnboardingCompleted() ? '/dashboard/default' : '/welcome');
      if (operationVersion !== this.authOperationVersion || !authSession.value) return;
      if (mode === 'reload') {
        // Mount the destination only in the new document, after old plugins are gone.
        window.history.replaceState(null, '', `#${target}`);
        window.location.reload();
      } else if (installReturnUrl) {
        router.replace(installReturnUrl);
      } else {
        router.push(target);
      }
    },
    async login(
      username: string,
      password: string,
      code?: string,
      trustDeviceToken = false,
      source: 'tms' | 'local' = 'tms',
      confirmSwitch?: (requestId: string) => Promise<boolean>,
    ): Promise<'totp_required' | 'upgrade_recovery_required' | 'switch_failed' | void> {
      const operationVersion = ++this.authOperationVersion;
      try {
        const payload = { username, password, code, trust_device_flag: trustDeviceToken, source };
        let reload = false;
        let res = await authApi.login(payload);
        if (operationVersion !== this.authOperationVersion) return;
        if ('accountSwitchId' in res) {
          if (!confirmSwitch) return 'switch_failed';
          if (!await confirmSwitch(res.accountSwitchId)) return;
          if (operationVersion !== this.authOperationVersion) return;
          clearSiteData();
          reload = true;
          res = await authApi.login(payload);
          if (operationVersion !== this.authOperationVersion) return;
          if ('accountSwitchId' in res) return 'switch_failed';
        }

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
          if (operationVersion !== this.authOperationVersion) return;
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

        // A browser may still hold drafts after a reset in the desktop app.
        const dataId = res.data.data?.local_data_id;
        if (source === 'tms' && typeof dataId === 'string' && dataId && localStorage.getItem(LOCAL_DATA_ID) !== dataId) {
          if (!reload) {
            reload = !!(localStorage.getItem(LOCAL_DATA_ID) || localStorage.getItem(CHAT_PREFERENCES_KEY));
            clearSiteData();
          }
          localStorage.setItem(LOCAL_DATA_ID, dataId);
        }
        await this.finishAuthenticatedSession(res.data.data, operationVersion, reload ? 'reload' : 'login');
      } catch (error: any) {
        if (operationVersion !== this.authOperationVersion) return;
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
      const operationVersion = ++this.authOperationVersion;
      try {
        const res = await authApi.setup({
          username,
          password,
          confirm_password: confirmPassword,
        });
        if (operationVersion !== this.authOperationVersion) return;

        if (res.data.status === 'error') {
          return Promise.reject(res.data.message);
        }

        await this.finishAuthenticatedSession(res.data.data, operationVersion, 'setup');
      } catch (error) {
        if (operationVersion !== this.authOperationVersion) return;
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
      if (!authSession.value) return this.account;
      const operationVersion = this.authOperationVersion;
      const session = authSession.value;
      try {
        const res = await authApi.me();
        if (operationVersion !== this.authOperationVersion || authSession.value !== session) return this.account;
        this.account = res.data.status === 'ok' ? res.data.data : null;
        authSession.value = {
          expiresAt: this.account?.source === 'tms' ? this.account.tms_user.expires_at : undefined,
        };
      } catch {
        // A 401 is handled globally by redirecting to the login page.
        if (operationVersion === this.authOperationVersion &&
            (authSession.value === session || !authSession.value)) this.account = null;
      }
      return this.account;
    },
    async logout() {
      const operationVersion = ++this.authOperationVersion;
      const session = getAuthSession();
      authSession.value = null;
      this.account = null;
      // The server clears TMS-issued providers only for an authenticated session.
      await authApi.logout().catch(() => undefined);
      if (authSession.value || session !== getAuthSession()) return;
      this.username = '';
      this.providerNotice = null;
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
      if (operationVersion === this.authOperationVersion) router.push('/auth/login');
    },
    has_token(): boolean {
      return !!localStorage.getItem('token');
    }
  }
});
