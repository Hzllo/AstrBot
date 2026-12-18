<template>
  <v-dialog
    v-for="pending in request ? [request] : []"
    :key="pending.id"
    :model-value="true"
    :transition="false"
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
import { ref, shallowRef, onBeforeUnmount } from "vue";
import { getAuthSession, onAuthSessionChange } from "@/api/http";
import { useI18n } from "@/i18n/composables";

const { t } = useI18n();
const request = shallowRef(null);
const cancelButton = ref(null);
let nextId = 0;

const finish = (pending, confirmed = false) => {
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
      title: options.title || t("core.common.dialog.confirmTitle"),
      message: options.message || t("core.common.dialog.confirmMessage"),
      cancelText: options.cancelText || "",
      confirmText: options.confirmText || "",
      color: options.color || undefined,
      resolve,
      confirm: () => finish(pending, true),
      cancel: () => finish(pending),
      dismiss: (visible) => {
        if (!visible) finish(pending);
      },
      focusCancel: () => {
        if (request.value === pending) cancelButton.value?.[0]?.$el?.focus();
      },
      dispose: () => signal?.removeEventListener("abort", pending.cancel),
    };
    request.value = pending;
    signal?.addEventListener("abort", pending.cancel, { once: true });
  });
};

const stopSessionWatch = onAuthSessionChange(() => {
  const pending = request.value;
  if (pending && pending.session !== getAuthSession()) finish(pending);
});
onBeforeUnmount(() => {
  stopSessionWatch();
  if (request.value) finish(request.value);
});

defineExpose({ open });
</script>
