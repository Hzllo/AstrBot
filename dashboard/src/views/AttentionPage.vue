<script setup lang="ts">
import { computed, watch } from "vue";
import { Check, RefreshCw } from "@lucide/vue";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { inboxGroup, useAttentionStore, type InboxGroup } from "@/stores/attention";
import InboxCard from "@/components/chat/InboxCard.vue";

const props = defineProps<{ tab: "inbox" | "reminders" }>();
const { t } = useI18n();
const { tm } = useModuleI18n("features/chat");
const center = useAttentionStore();
const status = computed(() => center.state[props.tab]);
const groups: InboxGroup[] = ["needs_you", "working", "done", "canceled"];
const shown = computed(() => center.items.filter(item => inboxGroup(item) === center.group));

function refresh() {
  status.value.failedActionId = "";
  void center.load(props.tab);
}

watch(() => props.tab, tab => {
  if (tab === "inbox") center.group = "needs_you";
  void center.load(tab);
}, { immediate: true });
</script>

<template>
  <div class="dashboard-page">
    <v-container fluid class="dashboard-shell attention-page" :class="tab === 'inbox' ? 'inbox' : 'pa-4 pa-md-6'">
      <div class="dashboard-header">
        <h1 class="dashboard-title">{{ t(`core.navigation.${tab}`) }}</h1>
        <v-btn icon variant="text" size="small" :aria-label="tm('attention.retry')" :disabled="!!status.busy"
          :loading="status.loading" @click="refresh">
          <RefreshCw :size="17" />
          <v-tooltip activator="parent" location="bottom">{{ tm("attention.retry") }}</v-tooltip>
        </v-btn>
      </div>
      <div v-if="tab === 'inbox'" class="dashboard-tabs center-groups">
        <button v-for="name in groups" :key="name" type="button" :aria-pressed="center.group === name"
          @click="center.group = name">{{ tm(`attention.${name}`) }}</button>
      </div>
      <div v-if="status.failed || status.failedActionId" role="alert" class="text-error text-body-2 mb-4">
        {{ tm(status.failedActionId ? "attention.actionFailed" : "attention.loadFailed") }}
        <v-btn size="small" variant="text" @click="refresh">{{ tm("attention.retry") }}</v-btn>
      </div>
      <template v-if="tab === 'reminders'">
        <article v-for="item in center.reminders" :key="item.id" class="dashboard-card reminder pa-4 mb-3">
          <div>
            <h3>{{ item.title }}</h3>
            <p>{{ item.content }}</p>
          </div>
          <v-btn size="small" variant="tonal" color="primary" :loading="status.busy === item.id"
            :disabled="!!status.busy" @click="center.act(item.id)">{{ tm("attention.ack") }}</v-btn>
        </article>
      </template>
      <template v-else>
        <InboxCard v-for="item in shown" :key="item.id + ':' + item.version" :item="item" class="mb-4" />
      </template>
      <div v-if="!status.failed && !(tab === 'reminders' ? center.reminders : shown).length"
        class="empty-center" role="status">
        <v-progress-circular v-if="status.loading" indeterminate :size="20" width="2" />
        <template v-else>
          <Check :size="24" />
          {{ tm(tab === "reminders" ? "attention.noReminders" : "attention.noItems") }}
        </template>
      </div>
    </v-container>
  </div>
</template>

<style scoped>

.attention-page { max-width: 960px; }
.dashboard-header { flex-direction: row; align-items: center; gap: 8px; margin-bottom: 16px; }
.attention-page.inbox { padding: 20px 24px; color: var(--haulbot-text); }
.inbox .dashboard-header { margin-bottom: 12px; }
.center-groups {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  min-width: min(320px, 100%);
  margin-bottom: 18px;
  overflow-wrap: anywhere;
}
.inbox .empty-center { color: var(--haulbot-muted); }
.reminder { display: flex; justify-content: space-between; align-items: center; gap: 14px; }
.reminder > div { min-width: 0; overflow-wrap: anywhere; }
.reminder h3 { font-size: 15px; font-weight: 600; }
.reminder p { margin-top: 4px; white-space: pre-wrap; color: var(--haulbot-sub); font-size: 14px; }
.empty-center { min-height: 160px; display: grid; justify-items: center; align-content: center; gap: 12px; color: var(--haulbot-sub); }
@media (max-width: 520px) {
  .attention-page.inbox { padding: 16px 8px; }
  .center-groups button { padding-inline: 5px; }
}
</style>
