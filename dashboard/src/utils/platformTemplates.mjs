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
