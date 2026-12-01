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
    <p class="text-body-2 mt-2">{{ commonStore.astrbotVersion }} · Build 1</p>
    <p class="text-body-2 mt-5">{{ tm('upstream.description') }}</p>
    <div class="haulbot-about-links mt-5">
      <v-btn href="https://github.com/Hzllo/AstrBot" target="_blank" rel="noopener noreferrer" variant="tonal" color="primary" size="small">
        {{ tm('hero.sourceButton') }}
      </v-btn>
      <v-btn href="https://github.com/Hzllo/HaulBot-desktop" target="_blank" rel="noopener noreferrer" variant="tonal" color="primary" size="small">
        {{ tm('hero.desktopSourceButton') }}
      </v-btn>
      <v-btn href="https://github.com/Hzllo/AstrBot/issues" target="_blank" rel="noopener noreferrer" variant="tonal" size="small">
        {{ tm('hero.issueButton') }}
      </v-btn>
    </div>
    <div class="haulbot-about-links mt-4 text-body-2">
      <a href="https://github.com/AstrBotDevs/AstrBot" target="_blank" rel="noopener noreferrer">{{ tm('upstream.core') }}</a>
      <a href="https://github.com/AstrBotDevs/AstrBot-desktop" target="_blank" rel="noopener noreferrer">{{ tm('upstream.desktop') }}</a>
      <a href="https://github.com/Hzllo/AstrBot/blob/feat/haulbot-branding/LICENSE" target="_blank" rel="noopener noreferrer">AGPL-3.0</a>
    </div>
    <p class="text-caption mt-4">{{ tm('upstream.license') }}</p>
  </div>
</template>

<style scoped>
.haulbot-about { text-align: center; max-width: 720px; margin: auto; }
.haulbot-company-logo { max-width: 100%; height: auto; padding: 12px; background: #fff; border-radius: 12px; }
.haulbot-about-links { display: flex; justify-content: center; flex-wrap: wrap; gap: 12px; }
</style>
