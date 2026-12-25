<script setup lang="ts">
import { computed, ref } from "vue";
import { ArrowUpRight, MessageCircleQuestion, ShieldCheck } from "@lucide/vue";
import { useRouter } from "vue-router";
import type { InboxDecisionRequest, InboxItemView } from "@/api/v1";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { useAttentionStore } from "@/stores/attention";
import { inboxPresentation } from "./inboxPresentation";

const props = defineProps<{ item: InboxItemView; inChat?: boolean }>();
const router = useRouter();
const center = useAttentionStore();
const { tm } = useModuleI18n("features/chat");
const { locale } = useI18n();
const outgoing = computed(() => props.item.draft != null);
const reply = ref(props.item.draft ?? "");
const remember = ref(false);
const custom = ref(false);
const approval = computed(() => props.item.kind === "approval");
const writing = computed(() => custom.value || (!approval.value && !props.item.draft && !props.item.suggestions.length));
const summary = computed(() => inboxPresentation(props.item, tm));
const busy = computed(() => !!center.state.inbox.busy);
const formattedTime = (seconds: number) => new Date(seconds * 1000).toLocaleString(locale.value, { dateStyle: "medium", timeStyle: "short" });

function decide(action: InboxDecisionRequest["action"], answer = reply.value.trim()) {
  const hasText = action === "answer" || action === "send";
  if (busy.value || (hasText && !answer)) return;
  const { id, version } = props.item;
  void center.act(id, { version, action, ...(hasText ? { answer } : {}), ...(props.item.can_remember && remember.value ? { remember: true } : {}) });
}

function openChat() {
  void router.push("/chat/" + encodeURIComponent(props.item.session_id));
}
</script>

<template>
  <article class="inbox-card" :class="{ 'in-chat': inChat }" :aria-busy="center.state.inbox.busy === item.id">
    <header v-if="!inChat">
      <ShieldCheck v-if="approval" :size="16" />
      <MessageCircleQuestion v-else :size="16" />
      <span>{{ tm(approval ? "attention.operation" : "attention.botItem") }}</span>
      <time>{{ formattedTime(item.updated) }}</time>
    </header>
    <h3>{{ summary.title }}</h3>
    <p v-if="item.target" class="recipient">{{ tm("attention.recipient") }}　{{ item.target }}</p>
    <dl v-if="summary.fields.length" class="facts">
      <div v-for="field in summary.fields" :key="field.label">
        <dt>{{ field.label }}</dt><dd>{{ field.value }}</dd>
      </div>
    </dl>
    <p v-if="summary.text" :class="{ preview: item.target, detail: approval && !item.target }">{{ summary.text }}</p>
    <p v-if="item.draft && !writing && item.status === 'needs_you'">{{ tm("attention.suggestion") }}　{{ item.draft }}</p>
    <details v-if="approval">
      <summary>{{ tm("attention.details") }}</summary>
      <pre>{{ item.title }}{{ item.content && !item.target ? "\n" + item.content : "" }}</pre>
    </details>
    <p v-if="item.answer">{{ tm("attention.yourReply", { text: item.answer }) }}</p>
    <p v-if="item.follow_up" class="detail">{{ tm("attention.followUp", { time: formattedTime(item.follow_up) }) }}</p>
    <p v-if="item.status === 'unknown' || item.status === 'expired'" class="detail">
      {{ tm(`attention.${item.status}`) }}
    </p>
    <template v-if="item.status === 'needs_you'">
      <p v-if="approval" class="detail">
        {{ item.expires ? tm("attention.expires", { time: formattedTime(item.expires) }) : tm("attention.noDeadline") }}
      </p>
      <template v-if="writing">
        <p v-if="approval" class="detail">{{ tm("attention.reviseHint") }}</p>
        <v-textarea v-model="reply" :aria-label="tm('attention.reply')" :placeholder="tm('attention.reply')"
          color="primary" :autofocus="custom" :disabled="busy" variant="outlined" rows="2"
          :max-rows="inChat ? 4 : undefined" auto-grow hide-details density="compact" maxlength="2000" />
      </template>
      <div v-else-if="!approval && !outgoing" class="suggestions">
        <button v-for="option in item.suggestions" :key="option" type="button"
          :disabled="busy" @click="decide('answer', option)">{{ option }}</button>
      </div>
      <v-checkbox v-if="item.can_remember" v-model="remember" density="compact" hide-details color="primary"
        :disabled="busy" :label="tm('attention.rememberReply')" />
    </template>
    <footer>
      <button v-if="item.session_id && !inChat" type="button" class="source" @click="openChat">
        {{ tm("attention.source") }} <ArrowUpRight :size="14" />
      </button>
      <v-spacer v-if="!inChat" />
      <template v-if="item.status === 'needs_you'">
        <v-btn v-if="custom" variant="text" size="small" :disabled="busy" @click="custom = false">
          {{ tm("attention.back") }}
        </v-btn>
        <v-btn v-else variant="text" size="small" :disabled="busy" @click="decide(approval ? 'reject' : 'cancel')">
          {{ tm(approval ? "attention.reject" : outgoing ? "attention.skipReply" : "attention.cancel") }}
        </v-btn>
        <v-btn v-if="writing" color="primary" variant="flat" size="small"
          :loading="center.state.inbox.busy === item.id" :disabled="busy || !reply.trim()" @click="decide(outgoing ? 'send' : 'answer')">
          {{ tm(outgoing ? "attention.sendReply" : "attention.answer") }}
        </v-btn>
        <template v-else>
          <v-btn color="primary" variant="tonal" size="small" :disabled="busy" @click="custom = true">
            {{ tm(outgoing ? "attention.editReply" : "attention.custom") }}
          </v-btn>
          <v-btn v-if="item.draft" color="primary" variant="flat" size="small" :disabled="busy" @click="decide('send', item.draft)">
            {{ tm("attention.sendSuggestion") }}
          </v-btn>
          <v-btn v-if="approval" color="primary" variant="flat" size="small" :disabled="busy" @click="decide('approve')">
            {{ tm("attention.approve") }}
          </v-btn>
        </template>
      </template>
    </footer>
  </article>
</template>

<style scoped>
.inbox-card { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; min-width: 0; overflow-wrap: anywhere; }
header, footer, .source, .facts, .facts div, .suggestions { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
header, .detail, .source, dt, summary { color: rgba(var(--v-theme-on-surface), .7); font-size: 12px; }
time { margin-inline-start: auto; }
summary { width: fit-content; cursor: pointer; }
.source:hover, summary:hover { color: rgb(var(--v-theme-primary)); }
h3 { font-size: 15px; font-weight: 600; }
p { white-space: pre-wrap; font-size: 14px; line-height: 1.6; }
.facts { gap: 4px 18px; font-size: 13px; }
.facts div { align-items: baseline; }
dd, .recipient { font-weight: 500; }
.preview, pre { max-height: 240px; overflow: auto; padding: 12px; background: rgba(var(--v-theme-on-surface), .045); border-radius: 10px; }
pre { margin-top: 6px; font-size: 12px; white-space: pre-wrap; }
.suggestions button { padding: 6px 12px; border: 1px solid rgba(var(--v-theme-primary), .35); border-radius: 16px; font-size: 13px; color: rgb(var(--v-theme-primary)); text-align: start; }
.suggestions button:hover { background: rgba(var(--v-theme-primary), .08); }
.suggestions button:disabled { opacity: .55; }
.in-chat { gap: 6px; }
.in-chat p:not(.detail), .in-chat pre { max-height: min(14dvh, 110px); overflow: auto; }
.in-chat .preview { padding: 8px 10px; font-size: 13px; }
.in-chat footer { justify-content: flex-end; }
footer:empty { display: none; }
@media (max-width: 480px) {
  .source { flex-basis: 100%; }
  footer .v-btn { min-width: 0; padding-inline: 8px; }
}
</style>
