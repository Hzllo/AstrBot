import { defineStore } from "pinia";
import { computed, ref, watchEffect } from "vue";
import { useRoute } from "vue-router";
import { getAuthSession } from "@/api/http";
import {
  attentionApi, type InboxDecisionRequest, type InboxItemView, type ReminderView,
} from "@/api/v1";

type Tab = "inbox" | "reminders";
export type InboxGroup = "needs_you" | "working" | "waiting" | "done" | "canceled";

export interface ChatInbox {
  pending: InboxItemView[];
  working: InboxItemView[];
  failed: boolean;
  needsReply: boolean;
  threadId?: string;
}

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
  const embedded = computed(() => route.name === "ChatBox" || route.name === "ChatBoxDetail");
  const inChat = (item: InboxItemView) => (route.name === "ChatDetail" || route.name === "ChatBoxDetail") &&
    item.session_id === route.params.conversationId;
  const notice = ref<InboxItemView | null>(null);
  const visible = (item: InboxItemView) =>
    (route.name === "Inbox" && group.value === "needs_you") || inChat(item);
  watchEffect(() => {
    if (notice.value && visible(notice.value)) notice.value = null;
  });
  const state = ref({ inbox: initialState(), reminders: initialState() });
  const openThreadId = ref<string>();
  function conversation(threadId?: string): ChatInbox {
    // A closed thread's cards stay accessible from its parent, without blocking it.
    const shown = (item: InboxItemView) => inChat(item) && (threadId
      ? item.thread_id === threadId
      : !openThreadId.value || item.thread_id !== openThreadId.value);
    const pending = needsYou.value.filter(shown)
      .sort((a, b) => (a.expires ?? Infinity) - (b.expires ?? Infinity));
    return {
      threadId,
      pending,
      working: items.value.filter(item => item.kind === "task" && item.status === "working" && shown(item)),
      failed: items.value.some(item => item.id === state.value.inbox.failedActionId && shown(item)),
      needsReply: pending.some(item => (item.thread_id ?? undefined) === threadId &&
        item.kind === "task" && item.status === "needs_you" && item.draft == null),
    };
  }
  const chat = computed(() => conversation());
  const thread = computed(() => openThreadId.value ? conversation(openThreadId.value) : undefined);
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
    // Embedded chat has no management notices and must not mark other chats as seen.
    if (embedded.value) return;
    const key = (item: InboxItemView) => item.id + ":" + item.version;
    const latest = needsYou.value.find(item => !seen.has(key(item)) && !visible(item));
    seen = new Set(needsYou.value.map(key));
    if (notice.value && !seen.has(key(notice.value))) notice.value = null;
    if (latest) notice.value = latest;
    // Only opaque item IDs and versions survive a page refresh.
    try { sessionStorage.setItem(seenKey, [...seen].join(",")); } catch { /* Storage disabled. */ }
  }

  async function canSend(sessionId: string) {
    const status = state.value.inbox;
    const current = () => status === state.value.inbox && !!login && login === getAuthSession();
    if (!current()) return false;
    const previous = items.value;
    const poll = polling.inbox;
    try {
      const { data } = await attentionApi.inbox(undefined, sessionId);
      if (!current()) return false;
      if (data.status !== "ok" || !Array.isArray(data.data)) throw new Error("Questions unavailable.");
      if (items.value === previous) status.failed = false;
      if (!data.data.length) return true;
      // A decision or a refresh can supersede this check while it is in flight.
      if (items.value !== previous) return false;
      if (polling.inbox === poll) poll?.abort();
      const ids = new Set(data.data.map(item => item.id));
      updateInbox([...data.data, ...items.value.filter(item => !ids.has(item.id))]);
    } catch {
      if (current() && items.value === previous) status.failed = true;
    }
    return false;
  }

  async function load(target: Tab, fresh = false) {
    const status = state.value[target];
    if (!login || login !== getAuthSession()) return;
    if (!fresh && (status.busy || document.hidden || polling[target])) return;
    polling[target]?.abort();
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
    return Promise.all([load("inbox"), !embedded.value && load("reminders")]);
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
      if (decision) updateInbox(items.value.filter(item => item.id !== id || item.version !== decision.version));
      else reminders.value = reminders.value.filter(item => item.id !== id);
    } catch {
      status.failedActionId = id;
    } finally {
      status.busy = "";
      if (status === state.value[target]) void load(target, !!decision);
    }
  }

  return { group, reminders, items, needsYou, chat, thread, openThreadId, embedded, notice, state, reset, load, canSend, refresh, act };
});
