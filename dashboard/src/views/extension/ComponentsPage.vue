<script setup lang="ts">
import ComponentPanel from "@/components/extension/componentPanel/index.vue";
import { useModuleI18n } from "@/i18n/composables";

const { tm } = useModuleI18n("features/extension");
</script>

<template>
  <div class="px-3 pt-4">
    <div class="mb-4">
      <h2 class="dashboard-title">{{ tm("tabs.handlersOperation") }}</h2>
    </div>
    <ComponentPanel :active="true" />
  </div>
</template>
