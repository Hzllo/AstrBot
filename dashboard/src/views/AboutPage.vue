<script setup lang="ts">
import { useModuleI18n } from '@/i18n/composables';
import { useCommonStore } from '@/stores/common';

const { tm } = useModuleI18n('features/about');
const commonStore = useCommonStore();
</script>

<template>
  <div class="haulbot-about pa-6">
    <img src="/haulgo-logo.png" alt="HAULGO LOGISTICS" width="300" class="haulbot-company-logo mb-5" />
    <h1 class="font-weight-bold">HaulBot</h1>
    <p class="text-subtitle-1 mt-2">{{ tm('hero.subtitle') }}</p>
    <p v-if="commonStore.astrbotVersion" class="text-body-2 mt-2">v{{ commonStore.astrbotVersion }}</p>
  </div>
</template>

<style scoped>
.haulbot-about { text-align: center; max-width: 720px; margin: auto; }
.haulbot-company-logo { max-width: 100%; height: auto; padding: 12px; background: #fff; border-radius: 12px; }
</style>
