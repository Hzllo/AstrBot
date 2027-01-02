<script setup lang="ts">
import SkillsSection from "@/components/extension/SkillsSection.vue";
import { useModuleI18n } from "@/i18n/composables";

const { tm } = useModuleI18n("features/extension");
</script>

<template>
  <div class="plugin-section-page">
    <div class="mb-4">
      <h2 class="dashboard-title">{{ tm("tabs.skills") }}</h2>
      <div class="dashboard-subtitle">
        {{ tm("skills.runtimeHint") }}
      </div>
    </div>
    <SkillsSection />
  </div>
</template>
