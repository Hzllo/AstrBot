<script setup lang="ts">
import { computed, ref } from "vue";
import { ArrowUpRight, MessageCircleQuestion, ShieldCheck } from "@lucide/vue";
import { useRouter } from "vue-router";
import type { InboxDecisionRequest, InboxItemView } from "@/api/v1";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { useAttentionStore } from "@/stores/attention";

const props = defineProps<{ item: InboxItemView }>();
const router = useRouter();
const center = useAttentionStore();
const { tm } = useModuleI18n("features/chat");
const { locale } = useI18n();
const reply = ref("");
const approval = computed(() => props.item.kind === "approval");
const title = computed(() =>
  (props.item.target || props.item.title === "send_message") && approval.value ? tm("attention.sendMessage") : props.item.title,
);
const formattedTime = (seconds: number) => new Date(seconds * 1000).toLocaleString(locale.value, { dateStyle: "medium", timeStyle: "short" });
function decide(action: InboxDecisionRequest["action"]) {
  const { id, version } = props.item;
  void center.act(id, { version, action, ...(action === "answer" ? { answer: reply.value.trim() } : {}) });
}

function openChat() {
  center.tab = null;
  void router.push("/chat/" + encodeURIComponent(props.item.session_id));
}
</script>

<template>
  <article class="inbox-card">
    <header>
      <ShieldCheck v-if="approval" :size="16" />
      <MessageCircleQuestion v-else :size="16" />
      <span>{{ tm(approval ? "attention.operation" : "attention.botItem") }}</span>
      <time>{{ formattedTime(item.updated) }}</time>
    </header>
    <h3>{{ title }}</h3>
    <p v-if="item.target" class="detail">{{ tm("attention.recipient") }}　{{ item.target }}</p>
    <p v-if="item.content" :class="{ preview: approval }">{{ item.content }}</p>
    <p v-if="item.answer">{{ tm("attention.yourReply", { text: item.answer }) }}</p>
    <p v-if="item.follow_up" class="detail">{{ tm("attention.followUp", { time: formattedTime(item.follow_up) }) }}</p>
    <p v-if="item.status === 'unknown' || item.status === 'expired'" class="detail">
      {{ tm(`attention.${item.status}`) }}
    </p>
    <template v-if="item.status === 'needs_you'">
      <p v-if="approval && item.expires" class="detail">
        {{ tm("attention.expires", { time: new Date(item.expires * 1000).toLocaleTimeString(locale) }) }}
      </p>
      <v-textarea v-else-if="!approval" v-model="reply" :label="tm('attention.reply')"
        variant="outlined" rows="2" auto-grow hide-details density="compact" maxlength="2000" />
    </template>
    <footer>
      <button v-if="item.session_id" type="button" class="source" @click="openChat">
        {{ tm("attention.source") }} <ArrowUpRight :size="14" />
      </button>
      <v-spacer />
      <template v-if="item.status === 'needs_you'">
        <v-btn variant="text" size="small" :disabled="!!center.state.inbox.busy"
          @click="decide(approval ? 'reject' : 'cancel')">
          {{ tm(approval ? "attention.reject" : "attention.cancel") }}
        </v-btn>
        <v-btn color="primary" variant="flat" size="small"
          :loading="center.state.inbox.busy === item.id" :disabled="!!center.state.inbox.busy || (!approval && !reply.trim())"
          @click="decide(approval ? 'approve' : 'answer')">
          {{ tm(approval ? "attention.approve" : "attention.answer") }}
        </v-btn>
      </template>
    </footer>
  </article>
</template>

<style scoped>
.inbox-card { display: grid; gap: 10px; min-width: 0; overflow-wrap: anywhere; }
header, footer, .source { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
header, .detail, .source { color: rgba(var(--v-theme-on-surface), .7); font-size: 12px; }
time { margin-inline-start: auto; }
.source:hover { color: rgb(var(--v-theme-primary)); }
h3 { font-size: 15px; font-weight: 600; }
p { white-space: pre-wrap; font-size: 14px; line-height: 1.6; }
.preview { max-height: 240px; overflow: auto; padding: 12px; background: rgba(var(--v-theme-on-surface), .045); border-radius: 10px; }
footer:empty { display: none; }
</style>
