<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, watch } from "vue";
import { Bell, Check, Inbox, X } from "@lucide/vue";
import { useRoute } from "vue-router";
import { authSession, getAuthSession, onAuthSessionChange } from "@/api/http";
import { useModuleI18n } from "@/i18n/composables";
import { inboxGroup, useAttentionStore, type InboxGroup } from "@/stores/attention";
import { useSessionPermission } from "@/stores/sessionPermission";
import InboxCard from "./InboxCard.vue";

const route = useRoute();
const { tm } = useModuleI18n("features/chat");
const center = useAttentionStore();
const permission = useSessionPermission();
const status = computed(() => center.state[center.tab ?? "inbox"]);
const groups: InboxGroup[] = ["needs_you", "working", "waiting", "done", "canceled"];
const shown = computed(() => center.items.filter(item => inboxGroup(item) === center.group));
const tabs = computed(() => [
  { id: "inbox" as const, icon: Inbox, count: center.needsYou.length },
  { id: "reminders" as const, icon: Bell, count: center.reminders.length },
]);
const enabled = computed(() => Boolean(authSession.value && route.meta.requiresAuth && route.meta.chatWorkspace !== "onboarding"));
let timer: number | undefined;
let session: string | null = null;
function syncLogin() {
  const active = enabled.value ? getAuthSession() : null;
  if (active === session) return;
  session = active;
  center.reset(session);
  permission.open(session ? permission.sessionId : "");
  window.clearInterval(timer);
  if (session) {
    void center.refresh();
    timer = window.setInterval(center.refresh, 5000);
  }
}
const stopWatching = onAuthSessionChange(syncLogin);
watch(enabled, syncLogin, { immediate: true, flush: "sync" });
onMounted(() => document.addEventListener("visibilitychange", center.refresh));
onBeforeUnmount(() => {
  stopWatching();
  window.clearInterval(timer);
  document.removeEventListener("visibilitychange", center.refresh);
  center.reset(null);
});
</script>

<template>
  <v-snackbar v-if="center.notice" :key="center.notice.id + ':' + center.notice.version"
    :model-value="!center.tab" location="top right" :timeout="9000" color="surface" rounded="lg"
    @update:model-value="(show: boolean) => { if (!show) center.notice = null; }">
    <div class="notice"><Inbox :size="18" />{{ tm("attention.pending", { count: center.needsYou.length }) }}</div>
    <template #actions>
      <v-btn color="primary" @click="center.show('inbox')">{{ tm("attention.view") }}</v-btn>
      <v-btn icon size="small" :aria-label="tm('attention.close')" @click="center.notice = null"><X :size="16" /></v-btn>
    </template>
  </v-snackbar>

  <v-dialog v-if="center.tab" :model-value="true" max-width="640" scrollable
    :aria-label="tm(`attention.${center.tab}`)" @update:model-value="center.tab = null">
    <v-card class="attention-center" rounded="xl">
      <div class="center-head">
        <button v-for="tab in tabs" :key="tab.id" type="button" class="center-tab"
          :aria-pressed="center.tab === tab.id" @click="center.show(tab.id)">
          <component :is="tab.icon" :size="18" />
          {{ tm(`attention.${tab.id}`) }}
          <span v-if="tab.count" class="tab-count">{{ tab.count }}</span>
        </button>
        <v-spacer />
        <v-btn variant="text" icon size="small" :aria-label="tm('attention.close')" @click="center.tab = null">
          <X :size="18" />
        </v-btn>
      </div>
      <div v-if="center.tab === 'inbox'" class="center-groups">
        <button v-for="name in groups" :key="name" type="button" :aria-pressed="center.group === name"
          @click="center.group = name">{{ tm(`attention.${name}`) }}</button>
      </div>
      <v-card-text class="center-body">
        <div v-if="status.failed || status.actionError" role="alert" class="center-error">
          {{ tm(status.actionError ? 'attention.actionFailed' : 'attention.loadFailed') }}
          <v-btn size="small" variant="text" @click="status.actionError = false; center.refresh()">{{ tm("attention.retry") }}</v-btn>
        </div>
        <template v-if="center.tab === 'reminders'">
          <article v-for="item in center.reminders" :key="item.id" class="center-row reminder">
            <div>
              <h3>{{ item.title }}</h3>
              <p>{{ item.content }}</p>
            </div>
            <v-btn size="small" variant="tonal" color="primary" :loading="status.busy === item.id"
              :disabled="!!status.busy" @click="center.act(item.id)">{{ tm("attention.ack") }}</v-btn>
          </article>
        </template>
        <template v-else>
          <InboxCard v-for="item in shown" :key="item.id + ':' + item.version" :item="item" class="center-row" />
        </template>
        <div v-if="!status.failed && !(center.tab === 'reminders' ? center.reminders : shown).length"
          class="empty-center" role="status">
          <v-progress-circular v-if="status.loading" indeterminate :size="20" width="2" />
          <template v-else>
            <Check :size="24" />
            {{ tm(center.tab === "reminders" ? "attention.noReminders" : "attention.noItems") }}
          </template>
        </div>
      </v-card-text>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.attention-center { max-height: min(80dvh, 780px); }
.center-head, .center-tab, .center-groups, .notice, .center-error {
  display: flex; align-items: center; gap: 8px;
}
.center-head { padding: 14px 16px 10px; border-bottom: 1px solid rgba(var(--v-theme-on-surface), .09); }
.center-tab { padding: 8px; border-radius: 10px; font-size: 15px; font-weight: 600; }
.center-tab[aria-pressed=false] { color: rgba(var(--v-theme-on-surface), .65); }
.center-tab[aria-pressed=true], .center-groups button[aria-pressed=true] { background: rgba(var(--v-theme-on-surface), .07); }
.tab-count { font-size: 12px; color: rgb(var(--v-theme-primary)); }
.center-groups { padding: 12px 16px 0; gap: 2px; flex-wrap: wrap; }
.center-groups button { padding: 6px 10px; border-radius: 18px; font-size: 13px; color: rgba(var(--v-theme-on-surface), .75); }
.center-groups button[aria-pressed=true] { font-weight: 600; color: rgb(var(--v-theme-on-surface)); }
.center-error { color: rgb(var(--v-theme-error)); font-size: 13px; }
.attention-center .center-body { padding: 4px 24px 14px; overflow: auto; }
.center-row { padding: 16px 0; }
.center-row + .center-row { border-top: 1px solid rgba(var(--v-theme-on-surface), .09); }
.reminder { display: flex; justify-content: space-between; align-items: center; gap: 14px; }
.reminder > div { min-width: 0; overflow-wrap: anywhere; }
.reminder h3 { font-size: 15px; font-weight: 600; }
.reminder p { margin-top: 4px; white-space: pre-wrap; color: rgba(var(--v-theme-on-surface), .75); font-size: 14px; }
.empty-center { min-height: 160px; display: grid; justify-items: center; align-content: center; gap: 12px; color: rgba(var(--v-theme-on-surface), .6); }
@media (max-width: 520px) {
  .center-head { padding: 8px; gap: 2px; }
  .center-tab { gap: 4px; font-size: 14px; }
  .center-tab svg { display: none; }
  .center-groups { padding-inline: 8px; }
  .center-groups button { padding: 6px; }
  .attention-center .center-body { padding-inline: 16px; }
}
</style>
