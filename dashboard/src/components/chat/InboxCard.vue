<script setup lang="ts">
import { computed, onUnmounted, ref } from "vue";
import { Archive, ArrowUpRight, Bot, CircleCheck, Paperclip, ShieldCheck, Star, X } from "@lucide/vue";
import { useMediaHandling } from "@/composables/useMediaHandling";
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
const reply = ref("");
const custom = ref(false);
const approval = computed(() => props.item.kind === "approval");
const writing = computed(() => custom.value || (!approval.value && !props.item.draft && !props.item.suggestions.length));
const summary = computed(() => inboxPresentation(props.item, tm));
const busy = computed(() => !!center.state.inbox.busy);
const picker = ref<HTMLInputElement>();
const uploading = ref(0);
const {
  stagedFiles, processAndUploadFile, clearStaged, activeUploadViews,
  failedUploadViews, retryFailedUpload, discardFailedUpload, cancelActiveUpload,
} = useMediaHandling();
const blocked = computed(() => !!(busy.value || uploading.value || activeUploadViews.value.length || failedUploadViews.value.length));
const canSubmit = computed(() => !blocked.value && !!(reply.value.trim() || stagedFiles.value.length));
const formattedTime = (seconds: number) => new Date(seconds * 1000).toLocaleString(locale.value, { dateStyle: "medium", timeStyle: "short" });

let disposed = false;
onUnmounted(() => {
  disposed = true;
  activeUploadViews.value.forEach((_, i) => cancelActiveUpload(i));
  failedUploadViews.value.forEach(() => void discardFailedUpload(0));
  clearStaged();
});

async function attach(files?: FileList | null) {
  if (!files?.length || busy.value) return;
  const selected = Array.from(files);
  if (picker.value) picker.value.value = "";
  uploading.value++;
  try {
    for (const file of selected) {
      await processAndUploadFile(file);
      if (disposed) { clearStaged(); break; }
    }
  } finally {
    uploading.value--;
  }
}

function paste(event: ClipboardEvent) {
  if (!event.clipboardData?.files.length) return;
  event.preventDefault();
  void attach(event.clipboardData.files);
}

async function retry(index: number) {
  uploading.value++;
  try {
    await retryFailedUpload(index);
  } finally {
    uploading.value--;
    if (disposed) clearStaged();
  }
}

function remove(index: number) {
  const [file] = stagedFiles.value.splice(index, 1);
  URL.revokeObjectURL(file.url);
}

function decide(action: InboxDecisionRequest["action"], answer = reply.value.trim()) {
  if (busy.value) return;
  const { id, version } = props.item;
  const decision: InboxDecisionRequest = { version, action };
  if (action === "answer") {
    if (blocked.value) return;
    if (answer) decision.answer = answer;
    if (writing.value && stagedFiles.value.length) {
      decision.attachments = stagedFiles.value.map(({ attachment_id, filename }) => ({ attachment_id, filename }));
    }
    if (!decision.answer && !decision.attachments) return;
  }
  void center.act(id, decision);
}

function openChat() {
  void router.push("/chat/" + encodeURIComponent(props.item.session_id));
}
</script>

<template>
  <article class="inbox-card" :class="inChat ? 'in-chat' : 'dashboard-card message-card'" :aria-busy="center.state.inbox.busy === item.id">
    <header v-if="!inChat">
      <ShieldCheck v-if="approval" :size="17" aria-hidden="true" />
      <Bot v-else :size="17" aria-hidden="true" />
      <span>{{ tm(approval ? "attention.operation" : "attention.botItem") }}</span>
      <time>{{ formattedTime(item.updated) }}</time>
    </header>
    <h3 v-if="!(inChat && writing && outgoing)">{{ summary.title }}</h3>
    <p v-if="item.target" class="recipient"><span>{{ tm("attention.recipient") }}</span>　{{ item.target }}</p>
    <dl v-if="summary.fields.length" class="facts">
      <div v-for="field in summary.fields" :key="field.label">
        <dt>{{ field.label }}</dt><dd>{{ field.value }}</dd>
      </div>
    </dl>
    <p v-if="summary.text" :class="{ preview: item.target, detail: approval && !item.target }">{{ summary.text }}</p>
    <p v-if="item.draft && item.status === 'needs_you'">{{ tm("attention.suggestion") }}　{{ item.draft }}</p>
    <details v-if="approval">
      <summary>{{ tm("attention.details") }}</summary>
      <pre>{{ item.title }}{{ item.content && !item.target ? "\n" + item.content : "" }}</pre>
    </details>
    <p v-if="item.answer" :class="item.target ? 'reply-body' : 'quoted-reply'">{{ tm(item.target ? "attention.replyBody" : "attention.yourReply", { text: item.answer }) }}</p>
    <p v-if="item.follow_up" class="detail">{{ tm("attention.followUp", { time: formattedTime(item.follow_up) }) }}</p>
    <p v-if="item.status === 'unknown' || item.status === 'expired'" class="detail">{{ tm(`attention.${item.status}`) }}</p>
    <template v-if="item.status === 'needs_you'">
      <p v-if="approval" class="detail">
        {{ item.expires ? tm("attention.expires", { time: formattedTime(item.expires) }) : tm("attention.noDeadline") }}
      </p>
      <template v-if="writing">
        <p v-if="approval" class="detail">{{ tm("attention.reviseHint") }}</p>
        <p v-if="outgoing" class="detail">{{ tm("attention.instructionHint") }}</p>
        <div class="editor" @dragover.prevent.stop @drop.prevent.stop="attach($event.dataTransfer?.files)" @paste.stop="paste">
          <v-textarea v-model="reply" :aria-label="tm(outgoing ? 'attention.instruct' : 'attention.reply')"
            :placeholder="tm(outgoing ? 'attention.instruct' : 'attention.reply')"
            color="primary" :autofocus="custom" :disabled="busy" variant="outlined" rows="2"
            :max-rows="inChat ? 4 : undefined" auto-grow hide-details density="compact" maxlength="2000" />
          <input ref="picker" type="file" multiple hidden @change="attach(picker?.files)" />
          <div class="uploads">
            <button type="button" :disabled="busy" @click="picker?.click()"><Paperclip :size="15" />{{ tm("input.upload") }}</button>
            <button v-for="(file, i) in stagedFiles" :key="file.attachment_id" type="button" :disabled="busy"
              :aria-label="tm('attention.removeFile', { name: file.original_name })" @click="remove(i)">
              <img v-if="file.type === 'image'" :src="file.url" alt="" />
              <span>{{ file.original_name }}</span><X :size="14" />
            </button>
            <button v-for="(file, i) in activeUploadViews" :key="i" type="button" @click="cancelActiveUpload(i)"
              :aria-label="tm('attention.removeFile', { name: file.name })">
              <span>{{ file.name }} · {{ file.percent }}%</span><X :size="14" />
            </button>
            <template v-for="(file, i) in failedUploadViews" :key="'failed-' + i">
              <button type="button" class="text-error" :title="file.error" @click="retry(i)">
                <span>{{ file.name }} · {{ tm("actions.retry") }}</span>
              </button>
              <button type="button" :aria-label="tm('attention.removeFile', { name: file.name })" @click="discardFailedUpload(i)"><X :size="14" /></button>
            </template>
            <v-progress-circular v-if="uploading" indeterminate size="16" width="2" :aria-label="tm('input.upload')" />
          </div>
        </div>
      </template>
      <div v-else-if="!approval && item.suggestions.length" class="suggestions">
        <small v-if="outgoing" class="detail">{{ tm("attention.chooseNext") }}</small>
        <button v-for="(option, i) in item.suggestions" :key="option" type="button"
          :class="{ recommended: i === 0 && item.recommendation }" :disabled="busy" @click="decide('answer', option)">
          <strong v-if="i === 0 && item.recommendation"><Star :size="13" />{{ tm("attention.recommended") }}</strong>
          {{ option }}
          <span v-if="i === 0 && item.recommendation" class="detail">{{ item.recommendation }}</span>
        </button>
      </div>
    </template>
    <footer>
      <span v-if="['failed', 'archived', 'done'].includes(item.status)" class="result"
        :class="item.status === 'failed' ? 'text-error' : item.status">
        <CircleCheck v-if="item.status === 'done'" :size="14" aria-hidden="true" />
        <Archive v-if="item.status === 'archived'" :size="14" aria-hidden="true" />
        {{ tm(item.status === 'done' ? 'attention.succeeded' : `attention.${item.status}`) }}
      </span>
      <button v-if="item.session_id && !inChat" type="button" class="source" @click="openChat">
        {{ tm("attention.source") }} <ArrowUpRight :size="15" aria-hidden="true" />
      </button>
      <v-btn v-if="item.status === 'unknown'" color="primary" variant="tonal" size="small"
        :loading="center.state.inbox.busy === item.id" :disabled="busy" @click="decide('archive')">
        {{ tm("attention.archive") }}
      </v-btn>
      <template v-if="item.status === 'needs_you'">
        <v-btn v-if="custom" variant="text" size="small" :disabled="blocked" @click="custom = false">
          {{ tm("attention.back") }}
        </v-btn>
        <v-btn v-else variant="text" size="small" :disabled="busy" @click="decide(approval ? 'reject' : 'cancel')">
          {{ tm(approval ? "attention.reject" : outgoing ? "attention.skipReply" : "attention.cancel") }}
        </v-btn>
        <v-btn v-if="writing" color="primary" variant="flat" size="small"
          :loading="center.state.inbox.busy === item.id" :disabled="!canSubmit" @click="decide('answer')">
          {{ tm(outgoing ? "attention.submitInstruction" : "attention.answer") }}
        </v-btn>
        <template v-else>
          <v-btn color="primary" variant="tonal" size="small" :disabled="busy" @click="custom = true">
            {{ tm(outgoing ? "attention.instruct" : "attention.custom") }}
          </v-btn>
          <v-btn v-if="item.draft" color="primary" variant="flat" size="small" :disabled="busy" @click="decide('send')">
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
.detail, dt, summary { color: var(--haulbot-sub); font-size: 12px; }
header { font-size: 12.5px; line-height: 20px; font-weight: 500; color: var(--haulbot-blue-ink); }
time { margin-inline-start: auto; color: var(--haulbot-muted); font-weight: 440; letter-spacing: .18px; }
summary { width: fit-content; cursor: pointer; }
summary:hover { color: rgb(var(--v-theme-primary)); }
h3 { font-size: 15px; font-weight: 600; }
p { white-space: pre-wrap; font-size: 14px; line-height: 1.6; }
.facts { gap: 4px 18px; font-size: 13px; }
.facts div { align-items: baseline; }
dd, .recipient { font-weight: 500; }
.preview, pre { max-height: 240px; overflow: auto; padding: 12px; background: var(--haulbot-subtle); border-radius: var(--astrbot-radius-control); }
pre { margin-top: 6px; font-size: 12px; white-space: pre-wrap; }
.suggestions button { padding: 6px 12px; border: 1px solid rgba(var(--v-theme-primary), .35); border-radius: 16px; font-size: 13px; color: rgb(var(--v-theme-primary)); text-align: start; }
.suggestions button:hover { background: rgba(var(--v-theme-primary), .08); }
.suggestions .recommended, .suggestions small { flex-basis: 100%; }
.suggestions .recommended { padding: 9px 12px; border-radius: 10px; background: var(--haulbot-blue-bg); }
.recommended strong { display: inline-flex; align-items: center; gap: 4px; margin-inline-end: 8px; }
.recommended span { display: block; margin-top: 3px; }
.uploads, .uploads button { display: flex; align-items: center; gap: 5px; }
.uploads { flex-wrap: wrap; margin-top: 6px; }
.uploads button { max-width: 100%; border-radius: 8px; padding: 5px 8px; font-size: 13px; background: rgba(var(--v-theme-on-surface), .05); }
.uploads button:hover { color: rgb(var(--v-theme-primary)); }
.uploads span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.uploads img { width: 40px; height: 40px; object-fit: cover; border-radius: 5px; }
.suggestions button:disabled { opacity: .55; }
.message-card {
  gap: 9px;
  padding: 14px 20px 12px;
}
.message-card h3 { font-size: 16.5px; font-weight: 625; line-height: 24px; color: var(--haulbot-ink); }
.message-card p { line-height: 23px; }
.message-card .recipient { line-height: 20px; }
.message-card .recipient span, .message-card .detail, .message-card dt, .message-card summary { color: var(--haulbot-sub); }
.message-card .recipient span { font-size: 13.5px; font-weight: 460; }
.message-card .reply-body { margin-top: 4px; font-size: 14.5px; font-weight: 510; }
.message-card :is(.preview, .quoted-reply) {
  position: relative;
  padding: 8px 15px;
  border-radius: 9px;
  background: var(--haulbot-subtle);
  line-height: 24px;
  font-weight: 440;
}
.message-card .preview { margin-top: 2px; }
.message-card :is(.preview, .quoted-reply)::before {
  content: "";
  position: absolute;
  inset-block: 8px;
  inset-inline-start: 1px;
  width: 3px;
  border-radius: 2px;
  background: color-mix(in srgb, var(--haulbot-link) 55%, var(--haulbot-subtle));
}
.message-card footer {
  justify-content: flex-end;
  margin-top: 4px;
  padding-top: 11px;
  border-top: 1px solid var(--haulbot-line);
}
.result {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-inline-end: auto;
  padding: 3px 10px;
  border-radius: 8px;
  color: var(--haulbot-sub);
  background: var(--haulbot-subtle);
  font-size: 12px;
  font-weight: 525;
  line-height: 18px;
}
.result.done { color: var(--haulbot-health-text); background: var(--haulbot-health-bg); }
.source { color: var(--haulbot-link); font-size: 13px; font-weight: 520; min-height: 24px; }
.source:not(:last-child) { margin-inline-end: auto; }
.source:hover { text-decoration: underline; }
.in-chat { gap: 6px; }
.in-chat p:not(.detail), .in-chat pre { max-height: min(14dvh, 110px); overflow: auto; }
.in-chat .preview { padding: 8px 10px; font-size: 13px; }
.in-chat footer {
  justify-content: flex-end;
  position: sticky;
  bottom: 0;
  padding-block: 4px;
  background: rgb(var(--v-theme-surface));
}
footer:empty { display: none; }
@media (max-width: 480px) {
  .message-card { padding-inline: 14px; }
  .source:not(:last-child) { flex-basis: 100%; }
  footer .v-btn { min-width: 0; padding-inline: 8px; }
}
</style>
