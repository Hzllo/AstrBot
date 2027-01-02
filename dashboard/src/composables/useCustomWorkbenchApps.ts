import { ref } from "vue";
import { pluginExtensionApi } from "@/api/v1";

export interface CustomWorkbenchApp {
  id: string;
  name: string;
  description?: string;
  icon?: { d: string; fill: string }[];
  updated_at: string;
  schedule: { script: string; cron: string } | null;
}

const PLUGIN = "haulbot_workbench";
// Shared by the sidebar and the workbench page so renames show everywhere.
const apps = ref<CustomWorkbenchApp[]>([]);
export const workbenchSaveCount = ref(0);
export const lastSavedWorkbenchAppId = ref<string | null>(null);

export function notifyWorkbenchSaved(appId?: string) {
  lastSavedWorkbenchAppId.value = appId || null;
  workbenchSaveCount.value++;
  void refreshCustomWorkbenchApps();
}

export async function refreshCustomWorkbenchApps() {
  try {
    const response = await pluginExtensionApi.get<CustomWorkbenchApp[]>(`${PLUGIN}/apps`);
    if (response.data.status === "ok") apps.value = response.data.data || [];
  } catch {
    // The plugin may be disabled; the menu then shows no apps.
    apps.value = [];
  }
}

export async function renameCustomWorkbenchApp(id: string, name: string) {
  const response = await pluginExtensionApi.post(`${PLUGIN}/apps/${id}/rename`, { name });
  if (response.data.status !== "ok") throw new Error(response.data.message || "rename");
  await refreshCustomWorkbenchApps();
}

export async function deleteCustomWorkbenchApp(id: string) {
  const response = await pluginExtensionApi.post(`${PLUGIN}/apps/${id}/delete`);
  if (response.data.status !== "ok") throw new Error(response.data.message || "delete");
  await refreshCustomWorkbenchApps();
}

export function useCustomWorkbenchApps() {
  return { apps, refresh: refreshCustomWorkbenchApps };
}
