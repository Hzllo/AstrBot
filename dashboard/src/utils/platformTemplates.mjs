export function platformTypeOptions(templates, displayNames = {}) {
  return Object.keys(templates || {}).map((value) => ({
    value,
    title: displayNames[value] || value,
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
  const name = typeof platform?.name === "string" ? platform.name.trim() : "";
  return (
    name ||
    (platform?.type === "feishu_employee" ? employeeLabel : platform?.id) ||
    ""
  );
}

export function createPlatformConfig(template, name = "") {
  const config = { ...JSON.parse(JSON.stringify(template)), name };
  if (config.type === "feishu_employee") {
    config.id = `feishu_employee-${crypto.randomUUID()}`;
    config.enable = true;
  }
  return config;
}

export function platformFormMetadata(metadata, editing = false) {
  const platform = metadata?.platform || {};
  const items = platform.items || {};
  return {
    ...metadata,
    platform: {
      ...platform,
      items: {
        ...items,
        name: { ...items.name, invisible: true },
        id: editing ? { ...items.id, readonly: true } : items.id,
      },
    },
  };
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
