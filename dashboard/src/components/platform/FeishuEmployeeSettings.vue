<template>
  <div>
    <p class="mb-3">{{ tm("employee.setupDescription") }}</p>
    <v-switch
      :model-value="modelValue.enable === true"
      :label="tm('workspace.enabled')"
      color="primary"
      hide-details
      @update:model-value="update('enable', $event === true)"
    />
    <v-switch
      :model-value="modelValue.allow_all_chats === true"
      :label="tm('employee.allowReplies')"
      color="primary"
      :hint="tm('employee.replyScopeHint')"
      persistent-hint
      @update:model-value="update('allow_all_chats', $event === true)"
    />
    <v-expansion-panels variant="accordion" class="mt-3">
      <v-expansion-panel>
        <v-expansion-panel-title>{{
          tm("employee.advanced")
        }}</v-expansion-panel-title>
        <v-expansion-panel-text>
          <v-text-field
            :model-value="modelValue.id"
            :label="tm('registrationAction.platformIdLabel')"
            variant="outlined"
            density="compact"
            autocapitalize="none"
            :spellcheck="false"
            @update:model-value="update('id', $event)"
          />
          <v-combobox
            :model-value="modelValue.allowed_chat_ids || []"
            :label="tm('employee.allowedChats')"
            :hint="tm('employee.allowedChatsHint')"
            persistent-hint
            multiple
            chips
            closable-chips
            variant="outlined"
            density="compact"
            :disabled="modelValue.allow_all_chats === true"
            @update:model-value="update('allowed_chat_ids', $event)"
          />
        </v-expansion-panel-text>
      </v-expansion-panel>
    </v-expansion-panels>
  </div>
</template>

<script setup>
import { useModuleI18n } from "@/i18n/composables";

const props = defineProps({ modelValue: { type: Object, required: true } });
const emit = defineEmits(["update:modelValue"]);
const { tm } = useModuleI18n("features/platform");

function update(key, value) {
  emit("update:modelValue", { ...props.modelValue, [key]: value });
}
</script>
