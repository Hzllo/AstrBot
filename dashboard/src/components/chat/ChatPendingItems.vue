<script setup lang="ts">
import { computed } from "vue";
import { ChevronDown, MessageCircleQuestion, ShieldCheck } from "@lucide/vue";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { useAttentionStore } from "@/stores/attention";
import InboxCard from "./InboxCard.vue";
import { inboxPresentation } from "./inboxPresentation";

const { tm } = useModuleI18n("features/chat");
const { t } = useI18n();
const center = useAttentionStore();
const status = computed(() => center.state.inbox);
</script>

<template>
  <section v-if="center.pendingHere.length || center.workingHere.length || center.failedHere" class="chat-pending" :aria-label="t('core.navigation.inbox')">
    <div v-if="status.failed || center.failedHere" role="alert" class="text-error text-body-2">
      {{ tm(center.failedHere ? "attention.actionFailed" : "attention.loadFailed") }}
      <v-btn size="small" variant="text" @click="status.failedActionId = ''; center.load('inbox')">{{ tm("attention.retry") }}</v-btn>
    </div>
    <div v-for="item in center.workingHere" :key="item.id" class="progress" role="status">
      <v-progress-circular size="14" width="2" indeterminate color="primary" aria-hidden="true" />
      <strong>{{ tm("attention.working") }}</strong>
      <span class="subject">{{ item.title }}</span>
    </div>
    <details v-for="(item, index) in center.pendingHere" :key="item.id + ':' + item.version"
      name="chat-pending" :open="index === 0">
      <summary>
        <ShieldCheck v-if="item.kind === 'approval'" :size="17" />
        <MessageCircleQuestion v-else :size="17" />
        <strong>{{ tm("attention.needs_you") }}</strong>
        <span class="category">{{ tm(item.kind === "approval" ? "attention.operation" : "attention.botItem") }}</span>
        <span class="subject">{{ inboxPresentation(item, tm).title }}</span>
        <ChevronDown class="toggle" :size="16" />
      </summary>
      <InboxCard :item="item" in-chat />
    </details>
  </section>
</template>

<style scoped>
.chat-pending {
  position: relative;
  z-index: 1;
  pointer-events: auto;
  width: var(--chat-content-width, 76%);
  max-width: var(--chat-content-max-width, 760px);
  max-height: min(42dvh, 380px);
  overflow: auto;
  overscroll-behavior: contain;
  margin: 0 auto 8px;
  padding: 0 14px;
  border-radius: 16px;
  border: 1px solid rgba(var(--v-theme-primary), .25);
  background: var(--haulbot-glass-overlay, rgb(var(--v-theme-surface)));
  color: rgb(var(--v-theme-on-surface));
}
details + details { border-top: 1px solid rgba(var(--v-theme-on-surface), .1); }
details[open] { padding-bottom: 12px; }
summary, .progress {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 0;
  font-size: 13px;
  list-style: none;
  white-space: nowrap;
}
summary { cursor: pointer; }
summary::-webkit-details-marker { display: none; }
summary strong, summary > svg:first-child { color: rgb(var(--v-theme-primary)); }
summary > svg { flex: none; }
.category { white-space: normal; overflow-wrap: anywhere; }
.subject { overflow: hidden; text-overflow: ellipsis; }
details[open] .subject, details:not([open]) .category { display: none; }
.toggle { margin-inline-start: auto; }
details[open] .toggle { transform: rotate(180deg); }
@media (max-width: 768px) {
  .chat-pending { width: calc(100% - 20px); max-width: 100%; margin-bottom: 0; }
}
</style>
