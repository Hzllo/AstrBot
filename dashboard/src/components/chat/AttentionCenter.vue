<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, watch } from "vue";
import { Inbox, X } from "@lucide/vue";
import { useRoute, useRouter } from "vue-router";
import { authSession, getAuthSession, onAuthSessionChange } from "@/api/http";
import { useModuleI18n } from "@/i18n/composables";
import { useAttentionStore } from "@/stores/attention";
import { useSessionPermission } from "@/stores/sessionPermission";

const route = useRoute();
const router = useRouter();
const { tm } = useModuleI18n("features/chat");
const center = useAttentionStore();
const permission = useSessionPermission();
const enabled = computed(() => Boolean(authSession.value && (route.meta.requiresAuth || center.embedded) &&
  route.meta.chatWorkspace !== "onboarding"));
let timer: number | undefined;
let session: string | null = null;
function openInbox() {
  center.notice = null;
  center.group = "needs_you";
  void router.push({ name: "Inbox" });
}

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
  <v-snackbar v-if="!center.embedded && center.notice" :key="center.notice.id + ':' + center.notice.version"
    :model-value="true" location="top right" :timeout="9000" color="surface" rounded="lg"
    @update:model-value="(show: boolean) => { if (!show) center.notice = null; }">
    <div class="notice"><Inbox :size="18" />{{ tm("attention.pending", { count: center.needsYou.length }) }}</div>
    <template #actions>
      <v-btn color="primary" @click="openInbox">{{ tm("attention.view") }}</v-btn>
      <v-btn icon size="small" :aria-label="tm('attention.close')" @click="center.notice = null"><X :size="16" /></v-btn>
    </template>
  </v-snackbar>
</template>

<style scoped>
.notice { display: flex; align-items: center; gap: 8px; }
</style>
