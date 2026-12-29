export {};

declare global {
  interface AstrBotDesktopAppUpdateCheckResult {
    ok: boolean;
    reason?: string | null;
    currentVersion?: string;
    latestVersion?: string | null;
    hasUpdate: boolean;
    notes?: string | null;
    installerName?: string | null;
    manualDownloadRequired?: boolean;
  }

  interface AstrBotDesktopAppUpdateResult {
    ok: boolean;
    reason?: string | null;
  }

  interface AstrBotAppUpdaterBridge {
    checkForAppUpdate: () => Promise<AstrBotDesktopAppUpdateCheckResult>;
    downloadAppUpdate: (
      version: string,
      onProgress?: (percent: number) => void,
    ) => Promise<AstrBotDesktopAppUpdateResult & { path?: string }>;
    installAppUpdate: () => Promise<AstrBotDesktopAppUpdateResult>;
  }

  interface Window {
    astrbotAppUpdater?: AstrBotAppUpdaterBridge;
    astrbotDesktop?: {
      isDesktop: boolean;
      isDesktopRuntime: () => Promise<boolean>;
      getBackendState: () => Promise<{
        running: boolean;
        spawning: boolean;
        restarting: boolean;
        canManage: boolean;
      }>;
      restartBackend: (authToken?: string | null) => Promise<{
        ok: boolean;
        reason: string | null;
      }>;
      switchAccount?: (requestId: string) => Promise<{
        ok: boolean;
        reason: 'cancelled' | 'failed' | null;
      }>;
      stopBackend: () => Promise<{
        ok: boolean;
        reason: string | null;
      }>;
      pickDirectory?: (defaultPath?: string | null) => Promise<string | null>;
      openExternalUrl?: (url: string) => Promise<{
        ok: boolean;
        reason: string | null;
      }>;
      setWindowTheme?: (theme: 'dark' | 'light' | null) => Promise<{
        ok: boolean;
        reason: string | null;
      }>;
      minimizeWindow?: () => Promise<{
        ok: boolean;
        reason: string | null;
      }>;
      toggleMaximizeWindow?: () => Promise<{
        ok: boolean;
        reason: string | null;
      }>;
      closeWindow?: () => Promise<{
        ok: boolean;
        reason: string | null;
      }>;
      onTrayRestartBackend?: (callback: () => void) => () => void;
    };
  }
}
