<script setup lang="ts">
import { Check, ChevronUp, RefreshCw, ShieldCheck } from "@lucide/vue";
import StyledMenu from "@/components/shared/StyledMenu.vue";
import { useModuleI18n } from "@/i18n/composables";
import { useSessionPermission } from "@/stores/sessionPermission";

const permission = useSessionPermission();
const { tm } = useModuleI18n("features/chat");
const choices = ["ask", "auto", "full"] as const;
</script>

<template>
  <button v-if="permission.failed" type="button" class="mode-trigger mode-failed"
    :title="tm('permission.failed')" @click="permission.open(permission.sessionId)">
    <RefreshCw :size="13" />
    <span>{{ tm("permission.retry") }}</span>
  </button>
  <StyledMenu v-else location="top start" :offset="8" :max-width="390">
    <template #activator="{ props }">
      <button v-bind="props" type="button" class="mode-trigger"
        :class="{ 'full-access': permission.mode === 'full' }"
        :title="tm(`permission.${permission.mode}`)" :disabled="permission.busy" :aria-label="tm('permission.title') + ' ' + tm(`permission.${permission.mode}`)">
        <v-progress-circular v-if="permission.busy" indeterminate size="14" width="2" />
        <template v-else>
          <ShieldCheck :size="15" :stroke-width="1.9" aria-hidden="true" />
          <span>{{ tm(`permission.${permission.mode}`) }}</span>
          <ChevronUp :size="13" />
        </template>
      </button>
    </template>
    <v-list-subheader>{{ tm("permission.title") }}</v-list-subheader>
    <v-list-item v-for="choice in choices" :key="choice"
      class="styled-menu-item" :class="{ 'full-access': permission.mode === choice && choice === 'full' }"
      :active="permission.mode === choice" @click="permission.select(choice)">
      <v-list-item-title>{{ tm(`permission.${choice}`) }}</v-list-item-title>
      <div class="mode-description">{{ tm(`permission.${choice}Hint`) }}</div>
      <template #append><Check v-if="permission.mode === choice" :size="16" /></template>
    </v-list-item>
  </StyledMenu>
</template>

<style scoped>
.mode-trigger {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
  min-width: 0;
  min-height: 30px;
  padding: 3px 10px;
  font-size: 13px;
  font-weight: 520;
  color: var(--haulbot-text);
  border: 1px solid var(--haulbot-line);
  border-radius: 10px;
  background: var(--haulbot-subtle);
}
.mode-trigger span { overflow: hidden; text-overflow: ellipsis; }
.mode-trigger svg { flex: none; }
.mode-trigger.full-access {
  color: #9c5700;
  background: rgb(var(--v-theme-lightwarning));
  border-color: #f5d797;
}
.v-theme--PurpleThemeDark .mode-trigger.full-access {
  color: rgb(var(--v-theme-warning));
  border-color: #674f30;
}
.mode-trigger:hover { box-shadow: inset 0 0 0 16px rgba(var(--v-theme-on-surface), .05); }
.mode-failed { color: rgb(var(--v-theme-error)); }
.styled-menu-item.full-access { color: #af4800 !important; }
.v-theme--PurpleThemeDark .styled-menu-item.full-access { color: #ff9149 !important; }
.mode-description { font-size: 12px; opacity: .78; line-height: 1.5; margin: 2px 10px 2px 0; white-space: normal; }
</style>
