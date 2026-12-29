export interface HaulBotRelease extends AstrBotDesktopAppUpdateCheckResult {
  downloads?: { platform: string; url: string }[];
}

async function browserDownloads(version: string, assets: unknown) {
  if (!Array.isArray(assets)) return [];
  const platforms = [
    { os: "macOS", arch: "arm", platform: "macOS ARM64", suffix: "macos_arm64.dmg" },
    { os: "Windows", arch: "x86", platform: "Windows x64", suffix: "windows_x64_setup.exe" },
  ];
  // An Intel user-agent string can also describe an Apple Silicon Mac.
  const hints = (navigator as Navigator & {
    userAgentData?: {
      getHighEntropyValues?(keys: string[]): Promise<{ platform: string; architecture?: string; bitness?: string }>;
    };
  }).userAgentData;
  const system = await hints?.getHighEntropyValues?.(["architecture", "bitness"]).catch(() => null);
  const known = system?.architecture && system.bitness && ["macOS", "Windows"].includes(system.platform);
  return platforms.flatMap(({ os, arch, platform, suffix }) => {
    if (known && (system.platform !== os || system.architecture !== arch || system.bitness !== "64")) return [];
    const name = `HaulBot_${version}_${suffix}`;
    if (!assets.some(asset => asset?.name === name && asset.size > 0)) return [];
    const url = `https://github.com/Hzllo/HaulBot-desktop/releases/download/v${version}/${name}`;
    return [{ platform, url }];
  });
}

export async function checkBrowserRelease(
  currentVersion: string,
  signal: AbortSignal,
): Promise<HaulBotRelease> {
  const response = await fetch("https://api.github.com/repos/Hzllo/HaulBot-desktop/releases/latest", {
    credentials: "omit",
    referrerPolicy: "no-referrer",
    redirect: "error",
    cache: "no-store",
    signal,
  });
  if (response.status === 404) return { ok: true, currentVersion, hasUpdate: false };
  if (response.status === 403 || response.status === 429) {
    return { ok: false, hasUpdate: false, reason: "rateLimited" };
  }
  if (!response.ok) throw new Error("Unable to check HaulBot releases");

  const release = await response.json();
  const tag = release?.tag_name;
  const stable = /^(0|[1-9]\d*)(\.(0|[1-9]\d*)){2}$/;
  const latestVersion = typeof tag === "string" && tag.startsWith("v") ? tag.slice(1) : "";
  const [base] = currentVersion.split(/[+-]/, 1);
  if (
    !stable.test(base) || !stable.test(latestVersion) ||
    release.draft !== false || release.prerelease !== false ||
    release.name !== `HaulBot ${tag}`
  ) {
    return { ok: false, hasUpdate: false, reason: "invalidRelease" };
  }
  const hasUpdate = latestVersion.localeCompare(base, "en", { numeric: true }) > 0 ||
    currentVersion.startsWith(`${latestVersion}-`);
  return {
    ok: true,
    currentVersion,
    latestVersion,
    hasUpdate,
    downloads: hasUpdate ? await browserDownloads(latestVersion, release.assets) : [],
    notes: typeof release.body === "string" ? release.body : null,
  };
}
