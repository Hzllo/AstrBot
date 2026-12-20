<template>
  <v-dialog v-model="isOpen" max-width="480" persistent>
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center justify-space-between">
        <span>{{ title }}</span>
        <v-btn icon="mdi-close" variant="text" @click="handleClose"></v-btn>
      </v-card-title>
      <v-card-text>
        <div class="message-text">{{ message }}</div>
      </v-card-text>
      <v-card-actions>
        <v-spacer></v-spacer>
        <v-btn variant="text" @click="handleCancel">{{ tm('unsavedChangesWarning.options.discardAndSwitch') }}</v-btn>
        <v-btn color="primary" variant="tonal" @click="handleConfirm">{{ tm('unsavedChangesWarning.options.saveAndSwitch') }}</v-btn>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<script setup>
import { ref } from "vue";
import { useI18n, useModuleI18n } from '@/i18n/composables';

const { t } = useI18n();
const { tm } = useModuleI18n('features/config');

const isOpen = ref(false);
const title = ref("");
const message = ref("");
let resolvePromise = null;

const open = (options) => {
  title.value = options.title || t('core.common.dialog.confirmTitle');
  message.value = options.message || t('core.common.dialog.confirmMessage');
  isOpen.value = true;

  return new Promise((resolve) => {
    resolvePromise = resolve;
  });
};

const handleConfirm = () => {
  isOpen.value = false;
  if (resolvePromise) resolvePromise(true);
};

const handleCancel = () => {
  isOpen.value = false;
  if (resolvePromise) resolvePromise(false);
};

const handleClose = () => {
  isOpen.value = false;
  if (resolvePromise) resolvePromise('close');
};

defineExpose({ open });
</script>


<style scoped>
.message-text {
  margin-bottom: 8px;
  line-height: 1.5;
  font-size: 16px;
  font-weight: 600;
}

.v-card-actions { flex-wrap: wrap; gap: 8px; padding: 16px 24px; }
</style>
