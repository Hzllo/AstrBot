<template>
  <section class="bot-editor__section">
    <h3>{{ tm("employee.title") }}</h3>
    <p class="mb-3">{{ tm("employee.description") }}</p>
    <v-alert v-if="disabled" type="info" variant="tonal" class="mb-3">
      {{ tm("employee.saveFirst") }}
    </v-alert>
    <div role="status" aria-live="polite" class="mb-3">
      {{ tm(`employee.status.${state.status || "unauthorized"}`) }}
      <template v-if="state.account?.open_id">
        · {{ state.account.name || state.account.open_id }} ·
        {{ tm("employee.tenant") }}: {{ state.account.tenant_key }}
      </template>
    </div>
    <p v-if="state.scope?.length" class="mb-3">
      {{ tm("employee.scope") }}: {{ state.scope.join(", ") }}
    </p>
    <v-alert
      v-if="error || state.last_error"
      type="error"
      variant="tonal"
      class="mb-3"
    >
      {{ error || state.last_error }}
    </v-alert>
    <div class="d-flex ga-2 flex-wrap">
      <v-btn
        type="button"
        variant="tonal"
        color="primary"
        :loading="busy"
        :disabled="disabled"
        @click="authorize"
      >
        {{ tm("employee.authorize") }}
      </v-btn>
      <v-btn
        type="button"
        variant="text"
        :disabled="disabled || busy"
        @click="refresh"
      >
        {{ tm("employee.refresh") }}
      </v-btn>
      <v-btn
        v-if="authorizationUrl"
        :href="authorizationUrl"
        target="_blank"
        rel="noopener noreferrer"
        color="primary"
        variant="outlined"
      >
        {{ tm("employee.openAuthorization") }}
      </v-btn>
    </div>
    <p v-if="authorization.user_code" class="mt-3">
      {{ tm("employee.userCode") }}: <code>{{ authorization.user_code }}</code>
    </p>
    <p v-if="authorization.expires_in" class="mt-3">
      {{ tm("employee.expires", { seconds: authorization.expires_in }) }}
    </p>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { pluginExtensionApi } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { safeAuthorizationUrl } from "@/utils/platformTemplates.mjs";

const props = defineProps({
  botId: { type: String, required: true },
  disabled: Boolean,
});
const { tm } = useModuleI18n("features/platform");
const state = ref({ status: "unauthorized" });
const authorization = ref({});
const busy = ref(false);
const error = ref("");
const authorizationUrl = computed(() =>
  safeAuthorizationUrl(authorization.value.verification_url),
);
let timer;
let generation = 0;

async function refresh() {
  clearTimeout(timer);
  if (props.disabled) return;
  const current = generation;
  try {
    const response = await pluginExtensionApi.get(
      `haulbot_feishu_employee/${encodeURIComponent(props.botId)}/status`,
    );
    if (current !== generation) return;
    if (response.data.status !== "ok") throw new Error(response.data.message);
    state.value = response.data.data;
    error.value = "";
    if (state.value.status === "authorizing") timer = setTimeout(refresh, 3000);
    else authorization.value = {};
  } catch (cause) {
    if (current === generation)
      error.value =
        cause?.response?.data?.message ||
        cause.message ||
        tm("employee.failed");
  }
}

async function authorize() {
  busy.value = true;
  error.value = "";
  const current = generation;
  try {
    const response = await pluginExtensionApi.post(
      `haulbot_feishu_employee/${encodeURIComponent(props.botId)}/authorize`,
    );
    if (current !== generation) return;
    if (response.data.status !== "ok") throw new Error(response.data.message);
    authorization.value = response.data.data;
    state.value.status = "authorizing";
    timer = setTimeout(refresh, 3000);
  } catch (cause) {
    if (current === generation)
      error.value =
        cause?.response?.data?.message ||
        cause.message ||
        tm("employee.failed");
  } finally {
    if (current === generation) busy.value = false;
  }
}

watch(
  () => [props.botId, props.disabled],
  () => {
    generation++;
    clearTimeout(timer);
    state.value = { status: "unauthorized" };
    authorization.value = {};
    error.value = "";
    busy.value = false;
    void refresh();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  generation++;
  clearTimeout(timer);
});
</script>
