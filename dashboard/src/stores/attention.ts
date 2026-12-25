import { defineStore } from "pinia";
import { computed, ref, watchEffect } from "vue";
import { useRoute } from "vue-router";
import { getAuthSession } from "@/api/http";
import {
  attentionApi, type InboxDecisionRequest, type InboxItemView, type ReminderView,
} from "@/api/v1";

type Tab = "inbox" | "reminders";
export type InboxGroup = "needs_you" | "working" | "waiting" | "done" | "canceled";

export function inboxGroup(item: InboxItemView): InboxGroup {
  if (item.status === "expired") return "canceled";
  if (item.status === "unknown") return "needs_you";
  if (item.status === "failed" || item.status === "archived") return "done";
  return item.status;
}

const seenKey = "haulbot.inbox.seen";
const initialState = () => ({ busy: "", failed: false, failedActionId: "", loading: true });

export const useAttentionStore = defineStore("attention", () => {
  const route = useRoute();
  const group = ref<InboxGroup>("needs_you");
  const reminders = ref<ReminderView[]>([]);
  const items = ref<InboxItemView[]>([]);
  const needsYou = computed(() => items.value.filter(item => inboxGroup(item) === "needs_you"));
  const inChat = (item: InboxItemView) => route.name === "ChatDetail" && item.session_id === route.params.conversationId;
  const pendingHere = computed(() => needsYou.value.filter(inChat)
    .sort((a, b) => (a.expires ?? Infinity) - (b.expires ?? Infinity)));
  const workingHere = computed(() => items.value.filter(item =>
    item.kind === "task" && item.status === "working" && inChat(item)));
  const notice = ref<InboxItemView | null>(null);
  const visible = (item: InboxItemView) =>
    (route.name === "Inbox" && group.value === "needs_you") || inChat(item);
  watchEffect(() => {
    if (notice.value && visible(notice.value)) notice.value = null;
  });
  const state = ref({ inbox: initialState(), reminders: initialState() });
  const failedHere = computed(() => items.value.some(item =>
    item.id === state.value.inbox.failedActionId && inChat(item)));
  const polling: Partial<Record<Tab, AbortController>> = {};
  let login: string | null = null;
  let seen = new Set<string>();

  function reset(session: string | null) {
    polling.inbox?.abort();
    polling.reminders?.abort();
    delete polling.inbox;
    delete polling.reminders;
    seen.clear();
    try {
      if (!session || login) sessionStorage.removeItem(seenKey);
      else seen = new Set(sessionStorage.getItem(seenKey)?.split(","));
    } catch { /* In-memory deduplication still works when storage is disabled. */ }
    login = session;
    notice.value = null;
    group.value = "needs_you";
    reminders.value = [];
    items.value = [];
    state.value = { inbox: initialState(), reminders: initialState() };
  }

  function updateInbox(rows: InboxItemView[]) {
    items.value = rows;
    const key = (item: InboxItemView) => item.id + ":" + item.version;
    const latest = needsYou.value.find(item => !seen.has(key(item)) && !visible(item));
    seen = new Set(needsYou.value.map(key));
    if (notice.value && !seen.has(key(notice.value))) notice.value = null;
    if (latest) notice.value = latest;
    // Only opaque item IDs and versions survive a page refresh.
    try { sessionStorage.setItem(seenKey, [...seen].join(",")); } catch { /* Storage disabled. */ }
  }

  async function load(target: Tab) {
    const status = state.value[target];
    if (!login || login !== getAuthSession() || polling[target] || status.busy || document.hidden) return;
    const controller = polling[target] = new AbortController();
    const current = () => !controller.signal.aborted && login === getAuthSession();
    try {
      const { data } = await attentionApi[target](controller.signal);
      if (!current()) return;
      if (data.status !== "ok" || !Array.isArray(data.data)) throw new Error("List unavailable.");
      if (target === "inbox") updateInbox(data.data as InboxItemView[]);
      else reminders.value = data.data;
      status.failed = false;
    } catch {
      if (current()) status.failed = true;
    } finally {
      if (polling[target] === controller) {
        delete polling[target];
        status.loading = false;
      }
    }
  }

  function refresh() {
    return Promise.all([load("inbox"), load("reminders")]);
  }

  async function act(id: string, decision?: InboxDecisionRequest) {
    const target = decision ? "inbox" : "reminders";
    const status = state.value[target];
    if (!login || login !== getAuthSession() || status.busy) return;
    polling[target]?.abort();
    delete polling[target];
    status.busy = id;
    status.failedActionId = "";
    try {
      const { data } = decision ? await attentionApi.decide(id, decision) : await attentionApi.acknowledge(id);
      if (status !== state.value[target] || login !== getAuthSession()) return;
      if (data.status !== "ok") throw new Error("Action failed.");
      if (decision) updateInbox(items.value.filter(item => item.id !== id));
      else reminders.value = reminders.value.filter(item => item.id !== id);
    } catch {
      status.failedActionId = id;
    } finally {
      status.busy = "";
      if (status === state.value[target]) void load(target);
    }
  }

  return { group, reminders, items, needsYou, pendingHere, workingHere, failedHere, notice, state, reset, load, refresh, act };
});
