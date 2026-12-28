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

/**
 * Whether a config item only applies to a platform hidden in this build, such as
 * `platform_specific.discord.pre_ack_emoji.enable`. The setting itself stays.
 * @param {string} key Config item key.
 * @param {Set<string>} hidden Hidden platform types.
 * @returns {boolean} True when the item should not be shown.
 */
export function isHiddenPlatformSetting(key, hidden = HIDDEN_PLATFORM_TYPES) {
  const match = /^platform_specific\.([^.]+)\./.exec(String(key || ""));
  return Boolean(match && hidden.has(match[1]));
}

export function platformTypeOptions(templates, displayNames = {}, hidden = new Set()) {
  return Object.entries(templates || {})
    .filter(([value, template]) => !hidden.has(template?.type || value))
    .map(([value]) => ({
      value,
      title: value === "feishu_employee" ? displayNames[value] || value : value,
    }));
}

/**
 * The platform name shown in the create-bot selector for a bot type: the
 * registered display name, else the template title, else the type code.
 * @param {string} type Bot adapter type, such as `lark`.
 * @param {object} templates Platform config templates keyed by title.
 * @param {object} displayNames Registered display names keyed by type.
 * @returns {string} Name to show.
 */
export function platformTypeName(type, templates = {}, displayNames = {}) {
  if (!type) return "";
  if (displayNames?.[type]) return displayNames[type];
  return (
    Object.keys(templates || {}).find((key) => (templates[key]?.type || key) === type) ||
    type
  );
}

/** "Type · status" with one space around the dot; missing parts are left out. */
export function typeAndStatus(type, status) {
  return [type, status].filter(Boolean).join(" · ");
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

// Any bot shows its name when it has one; an unnamed employee bot (which should
// not exist, since employees must be named) falls back to a generic label.
export function platformLabel(platform, employeeLabel = "Feishu employee") {
  const name = typeof platform?.name === "string" ? platform.name.trim() : "";
  if (name) return name;
  return platform?.type === "feishu_employee" ? employeeLabel : platform?.id || "";
}

export function platformSummary(platform) {
  const id = platform.id || platform.meta?.id || "unknown";
  const type = platform.meta?.name || platform.type || "";
  const display = platform.meta?.display_name || platform.display_name || type;
  if (type === "feishu_employee") {
    const title = platformLabel({ ...platform, type }, "");
    return { id, title, titleKey: title ? "" : "identity.employeeDefaultName", subtitle: display };
  }
  return { id, title: display, titleKey: "", subtitle: id };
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

// Settings a "Connect Feishu" bot takes from the connection: the app, its API
// address and subscription mode belong to whoever connected Feishu.
const CONNECTION_FIELDS = [
  "app_id",
  "app_secret",
  "domain",
  "lark_connection_mode",
  "webhook_uuid",
  "lark_encrypt_key",
  "lark_verification_token",
];

/**
 * Hide the settings a "连接飞书" bot takes from the connection; only the name and
 * the enable switch stay editable. Values stay in the bot, so saving keeps them.
 * Other bots keep their metadata unchanged.
 * @param {object | undefined} metadata Platform group metadata.
 * @param {object | undefined} config Bot settings being edited.
 * @returns {object | undefined} Metadata for the editor.
 */
export function editorPlatformMetadata(metadata, config) {
  const items = metadata?.platform?.items;
  if (!config?.feishu_connection || !items) return metadata;
  const hidden = Object.fromEntries(
    CONNECTION_FIELDS.filter((key) => items[key]).map((key) => [key, { ...items[key], invisible: true }]),
  );
  return {
    ...metadata,
    platform: {
      ...metadata.platform,
      items: {
        ...items,
        ...hidden,
        // An internal marker, not a choice: turning it off would leave the bot
        // without credentials, so the editor does not show it.
        feishu_connection: { type: "bool", invisible: true },
        // The name has its own field above the settings; the ID, labelled as
        // the bot name in the shared schema, would repeat it.
        name: { type: "string", invisible: true },
        ...(items.id ? { id: { ...items.id, invisible: true } } : {}),
      },
    },
  };
}
