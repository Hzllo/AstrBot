/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_ASTRBOT_RELEASE_BASE_URL?: string;
  /** Comma-separated bot platform types hidden when creating a bot. */
  readonly VITE_HAULBOT_HIDDEN_PLATFORM_TYPES?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
