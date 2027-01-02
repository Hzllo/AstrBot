<script setup lang="ts">
import McpServersSection from "@/components/extension/McpServersSection.vue";
import { useI18n, useModuleI18n } from "@/i18n/composables";

const { t } = useI18n();
const { tm } = useModuleI18n("features/extension");
</script>

<template>
  <div class="plugin-section-page">
    <div class="mb-4">
      <h2 class="dashboard-title">{{ tm("tabs.installedMcpServers") }}</h2>
      <div class="dashboard-subtitle">
        {{ t("features.tooluse.mcpServers.description") }}
      </div>
    </div>
    <McpServersSection />
  </div>
</template>
