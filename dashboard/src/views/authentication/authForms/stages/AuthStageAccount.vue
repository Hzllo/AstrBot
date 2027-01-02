<script setup lang="ts">
import { ref } from "vue";
import { Eye, EyeOff, LockKeyhole, UserRound } from "@lucide/vue";
import { useModuleI18n } from "@/i18n/composables";

const { tm: t } = useModuleI18n("features/auth");

const props = defineProps<{
  username: string;
  password: string;
  loading: boolean;
  tms: boolean;
}>();

const emit = defineEmits<{
  (e: "update:username", value: string): void;
  (e: "update:password", value: string): void;
  (e: "submit"): void;
}>();

const showPassword = ref(false);

function onSubmit() {
  emit("submit");
}
</script>

<template>
  <form autocomplete="on" @submit.prevent="onSubmit">
    <v-text-field
      :model-value="props.username"
      :label="props.tms ? t('tms.account') : t('username')"
      name="username"
      autocomplete="username"
      required
      hide-details="auto"
      variant="outlined"
      :prepend-inner-icon="UserRound"
      :disabled="props.loading"
      @update:model-value="(value: string) => emit('update:username', value)"
    ></v-text-field>

    <v-text-field
      :model-value="props.password"
      :label="t('password')"
      name="password"
      autocomplete="current-password"
      required
      variant="outlined"
      hide-details="auto"
      :append-inner-icon="showPassword ? Eye : EyeOff"
      :type="showPassword ? 'text' : 'password'"
      @click:append-inner="showPassword = !showPassword"
      class="password-input"
      :prepend-inner-icon="LockKeyhole"
      :disabled="props.loading"
      @update:model-value="(value: string) => emit('update:password', value)"
    ></v-text-field>

    <v-btn
      type="submit"
      color="primary"
      block
      class="login-btn"
      variant="flat"
      size="large"
      :loading="props.loading"
      :disabled="props.loading || !props.username || !props.password"
    >
      {{ t("login") }}
    </v-btn>
  </form>
</template>

<style scoped>
.password-input {
  margin-block: 18px 26px;
}
</style>
