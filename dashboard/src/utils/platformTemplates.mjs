// Platform types offered when creating a bot unless the build overrides the list.
export const DEFAULT_HIDDEN_PLATFORM_TYPES =
  "qq_official,qq_official_webhook,aiocqhttp,discord,misskey,slack,line,satori,kook,mattermost";

/**
 * Read the build-time hidden platform list; an empty string hides nothing.
 * @param {string | undefined} value Comma-separated platform types.
 * @returns {Set<string>} Hidden platform types.
 */
export function parseHiddenPlatformTypes(value) {
  return new Set(
    String(value ?? DEFAULT_HIDDEN_PLATFORM_TYPES)
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean),
  );
}

// Vite replaces the variable at build time; it is absent when tests import this module.
export const HIDDEN_PLATFORM_TYPES = parseHiddenPlatformTypes(
  import.meta.env?.VITE_HAULBOT_HIDDEN_PLATFORM_TYPES,
);

export function platformTypeOptions(templates, displayNames = {}, hidden = new Set()) {
  return Object.entries(templates || {})
    .filter(([value, template]) => !hidden.has(template?.type || value))
    .map(([value]) => ({
      value,
      title: value === "feishu_employee" ? displayNames[value] || value : value,
    }));
}

export function hasPlatformTemplate(platform, templates) {
  return Boolean(
    templates?.[platform?.type] ||
      templates?.[platform?.id] ||
      Object.values(templates || {}).some(
        (item) => item?.type === platform?.type,
      ),
  );
}

export function platformLabel(platform, employeeLabel = "Feishu employee") {
  if (platform?.type !== "feishu_employee") return platform?.id || "";
  const name = typeof platform?.name === "string" ? platform.name.trim() : "";
  return name || employeeLabel;
}

export function createPlatformConfig(template, name = "") {
  const config = JSON.parse(JSON.stringify(template));
  if (config.type === "feishu_employee") {
    config.id = `feishu_employee-${crypto.randomUUID()}`;
    config.name = name;
    config.enable = true;
  }
  return config;
}

export function safeAuthorizationUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" &&
      !url.username &&
      !url.password &&
      !url.port &&
      ["accounts.feishu.cn", "open.feishu.cn"].includes(url.hostname)
      ? url.href
      : "";
  } catch {
    return "";
  }
}
