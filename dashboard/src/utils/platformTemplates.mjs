export function platformTypeOptions(templates, displayNames = {}) {
  return Object.keys(templates || {}).map((value) => ({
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
