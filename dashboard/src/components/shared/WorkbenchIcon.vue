<template>
  <svg :width="size" :height="size" viewBox="0 0 100 100" aria-hidden="true">
    <template v-if="icon?.length">
      <path v-for="(layer, index) in icon" :key="index" :d="layer.d" :fill="layer.fill" />
    </template>
    <g v-else stroke="#d7e9fb" stroke-width="1.5">
      <rect x="15" y="15" width="30" height="30" rx="8" fill="#c7dcec" />
      <rect x="55" y="15" width="30" height="30" rx="8" fill="#94b4d1" />
      <rect x="15" y="55" width="30" height="30" rx="8" fill="#94b4d1" />
      <rect x="55" y="55" width="30" height="30" rx="8" fill="#658baf" />
    </g>
  </svg>
</template>

<script setup lang="ts">
import type { CustomWorkbenchApp } from '@/composables/useCustomWorkbenchApps';

defineProps<{ icon?: CustomWorkbenchApp['icon']; size: number }>();
</script>
