import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { attentionApi, type PermissionMode } from "@/api/v1";
import { getAuthSession } from "@/api/http";

export const useSessionPermission = defineStore("sessionPermission", () => {
  const sessionId = ref("");
  const mode = ref<PermissionMode>("full");
  const version = ref(0);
  const busy = ref(false);
  const failed = ref(false);
  const ready = computed(() => !busy.value && !failed.value);
  let revision = 0;
  let loading = Promise.resolve();

  async function request(id: string, choice?: PermissionMode) {
    const token = ++revision;
    const login = getAuthSession();
    busy.value = true;
    failed.value = false;
    try {
      const { data } = choice
        ? await attentionApi.setPermission(id, { mode: choice, version: version.value })
        : await attentionApi.permission(id);
      if (token !== revision) return;
      if (!login || getAuthSession() !== login) throw new Error("The signed-in account changed.");
      if (data.status !== "ok" || !data.data?.mode) throw new Error("Missing session permission.");
      mode.value = data.data.mode;
      version.value = data.data.version;
    } catch {
      if (token === revision) failed.value = true;
    } finally {
      if (token === revision) busy.value = false;
    }
  }

  function open(id: string) {
    ++revision;
    sessionId.value = id;
    version.value = 0;
    busy.value = failed.value = false;
    if (!id) mode.value = "full";
    loading = id ? request(id) : Promise.resolve();
  }

  function select(choice: PermissionMode) {
    if (!ready.value || choice === mode.value) return;
    if (!sessionId.value) mode.value = choice;
    else loading = request(sessionId.value, choice);
  }

  async function canSend(id: string) {
    const token = revision;
    const login = getAuthSession();
    await loading;
    return !!login && login === getAuthSession() && token === revision && ready.value && sessionId.value === id;
  }

  return { sessionId, mode, busy, failed, ready, open, select, canSend };
});
