<template>
  <v-dialog v-model="isOpen" max-width="400" @after-enter="focusCancel">
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ title }}</v-card-title>
      <v-card-text>{{ message }}</v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn ref="cancelButton" color="gray" variant="text" @click="handleCancel">{{ cancelText || t('core.common.dialog.cancelButton') }}</v-btn>
        <v-btn :color="confirmColor" variant="tonal" @click="handleConfirm">{{ confirmText || t('core.common.dialog.confirmButton') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup>
import { ref, watch } from "vue";
import { useI18n } from '@/i18n/composables';

const { t } = useI18n();

const isOpen = ref(false);
const title = ref("");
const message = ref("");
const cancelText = ref("");
const confirmText = ref("");
const confirmColor = ref(undefined);
const cancelButton = ref(null);
let resolvePromise = null; // ✅ 确保 Promise 句柄可用

const open = (options) => {
  title.value = options.title || t('core.common.dialog.confirmTitle');
  message.value = options.message || t('core.common.dialog.confirmMessage');
  cancelText.value = options.cancelText || "";
  confirmText.value = options.confirmText || "";
  // No color by default keeps the neutral button; callers pass a theme token such
  // as "error" for destructive confirmations.
  confirmColor.value = options.color || undefined;
  isOpen.value = true;

  return new Promise((resolve) => {
    resolvePromise = resolve; // ✅ 赋值 Promise 解析方法
  });
};

// Keyboard users land in the dialog; Cancel is the safe default for confirmations.
const focusCancel = () => {
  cancelButton.value?.$el?.focus();
};

const handleConfirm = () => {
  isOpen.value = false;
  if (resolvePromise) resolvePromise(true); // ✅ 解析 Promise
};

const handleCancel = () => {
  isOpen.value = false;
  if (resolvePromise) resolvePromise(false); // ✅ 解析 Promise
};

watch(isOpen, (open) => {
  if (!open && resolvePromise) resolvePromise(false);
});

defineExpose({ open }); // ✅ 确保 `confirmPlugin.ts` 可以访问 `open`
</script>
