<template>
  <v-dialog
    v-for="pending in request ? [request] : []"
    :key="pending.id"
    :model-value="true"
    :transition="false"
    :content-props="{ onKeydown: pending.onKeydown }"
    max-width="400"
    @update:model-value="pending.dismiss"
    @after-enter="pending.focusCancel"
  >
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{
        pending.title
      }}</v-card-title>
      <v-card-text>{{ pending.message }}</v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn
          ref="cancelButton"
          color="gray"
          variant="text"
          @click="pending.cancel"
          >{{
            pending.cancelText || t("core.common.dialog.cancelButton")
          }}</v-btn
        >
        <v-btn
          :color="pending.color"
          variant="tonal"
          @click="pending.confirm"
          >{{
            pending.confirmText || t("core.common.dialog.confirmButton")
          }}</v-btn
        >
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup>
import { ref, shallowRef, nextTick, onBeforeUnmount } from "vue";
import { focusChild } from "vuetify/lib/util/helpers.mjs";
import { getAuthSession, onAuthSessionChange } from "@/api/http";
import { useI18n } from "@/i18n/composables";

const { t } = useI18n();
const request = shallowRef(null);
const cancelButton = ref(null);
let nextId = 0;
let disposed = false;

const finish = (pending, confirmed = false, restoreFocus = false) => {
  if (request.value !== pending) return;
  request.value = null;
  pending.dispose();
  const allowed =
    confirmed &&
    pending.session === getAuthSession() &&
    !pending.signal?.aborted;
  pending.title =
    pending.message =
    pending.cancelText =
    pending.confirmText =
      "";
  if (restoreFocus)
    nextTick(() => {
      const trigger = pending.trigger;
      if (
        !disposed &&
        !request.value &&
        nextId === pending.id &&
        pending.session === getAuthSession() &&
        !pending.signal?.aborted &&
        trigger?.isConnected &&
        trigger !== document.body &&
        trigger !== document.documentElement &&
        !trigger.matches(":disabled") &&
        !trigger.closest("[inert], [hidden]") &&
        trigger.getClientRects().length &&
        [document.body, document.documentElement, trigger].includes(
          document.activeElement,
        )
      )
        trigger.focus({ preventScroll: true });
    });
  pending.resolve(allowed);
};

const open = (options) => {
  const signal = options.signal;
  if (signal?.aborted) return Promise.resolve(false);
  if (request.value) finish(request.value);
  return new Promise((resolve) => {
    const pending = {
      id: ++nextId,
      session: getAuthSession(),
      signal,
      trigger: document.activeElement,
      title: options.title || t("core.common.dialog.confirmTitle"),
      message: options.message || t("core.common.dialog.confirmMessage"),
      cancelText: options.cancelText || "",
      confirmText: options.confirmText || "",
      color: options.color || undefined,
      resolve,
      confirm: () => finish(pending, true, true),
      cancel: () => finish(pending, false, true),
      abort: () => finish(pending),
      dismiss: (visible) => {
        if (!visible) finish(pending, false, true);
      },
      onKeydown: (event) => {
        if (
          request.value !== pending ||
          event.key !== "Tab" ||
          event.altKey ||
          event.ctrlKey ||
          event.metaKey
        )
          return;
        if (pending.session !== getAuthSession() || signal?.aborted)
          return finish(pending);
        // Browser chrome does not emit focusin for Vuetify to pull focus back.
        event.preventDefault();
        focusChild(event.currentTarget, event.shiftKey ? "prev" : "next");
      },
      focusCancel: () => {
        if (request.value === pending) cancelButton.value?.[0]?.$el?.focus();
      },
      dispose: () => signal?.removeEventListener("abort", pending.abort),
    };
    request.value = pending;
    signal?.addEventListener("abort", pending.abort, { once: true });
  });
};

const stopSessionWatch = onAuthSessionChange(() => {
  const pending = request.value;
  if (pending && pending.session !== getAuthSession()) finish(pending);
});
onBeforeUnmount(() => {
  disposed = true;
  stopSessionWatch();
  if (request.value) finish(request.value);
});

defineExpose({ open });
</script>
