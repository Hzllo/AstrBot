<template>
  <section class="bot-editor__section">
    <h3>{{ tm("employee.title") }}</h3>
    <p class="mb-3">{{ tm("employee.description") }}</p>
    <div role="status" aria-live="polite" class="mb-3">
      <strong v-if="state.account?.name" class="mr-2">{{
        state.account.name
      }}</strong>
      {{
        tm(
          authorization
            ? `employee.stages.${authorization.stage}`
            : state.account?.open_id && state.missing_scopes?.length
            ? "employee.status.partial"
            : `employee.status.${state.status || "unauthorized"}`,
        )
      }}
    </div>
    <v-alert
      v-if="authorizationError"
      type="error"
      variant="tonal"
      class="mb-3"
      role="alert"
    >
      {{ authorizationError }}
    </v-alert>
    <div v-if="authorizationUrl" class="mb-4">
      <QrCodeViewer
        :key="authorizationUrl"
        :value="authorizationUrl"
        :alt="tm(`employee.stages.${authorization.stage}`)"
        :size="300"
      />
      <p v-if="authorization.user_code" class="mt-3">
        {{ tm("employee.userCode") }}:
        <code>{{ authorization.user_code }}</code>
      </p>
      <p v-if="authorization.expires_in" class="mt-2">
        {{ tm("employee.expires", { seconds: authorization.expires_in }) }}
      </p>
    </div>
    <div class="d-flex ga-2 flex-wrap">
      <v-btn
        v-if="state.status !== 'authorizing'"
        type="button"
        variant="tonal"
        color="primary"
        :loading="busy"
        :disabled="busy"
        @click="connect(true)"
      >
        {{ tm(state.app_ready ? "employee.authorize" : "employee.connect") }}
      </v-btn>
      <v-btn type="button" variant="text" :disabled="busy" @click="connect()">
        {{ tm("employee.refresh") }}
      </v-btn>
      <v-btn
        v-if="authorizationUrl"
        :href="authorizationUrl"
        target="_blank"
        rel="noopener noreferrer"
        color="primary"
        variant="text"
      >
        {{ tm("employee.openAuthorization") }}
      </v-btn>
    </div>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { pluginExtensionApi } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { safeAuthorizationUrl } from "@/utils/platformTemplates.mjs";
import QrCodeViewer from "@/components/shared/QrCodeViewer.vue";

const emit = defineEmits(["status"]);
const { tm } = useModuleI18n("features/platform");
const state = ref({ status: "unauthorized" });
const authorization = computed(() => state.value.authorization);
const busy = ref(false);
const error = ref("");
const authorizationError = computed(() => {
  if (error.value) return error.value;
  const missingScopes = state.value.missing_scopes || [];
  if (missingScopes.length)
    return tm("employee.missingScopes", {
      scopes: missingScopes
        .map((scope) =>
          scope === "im:message.send_as_user"
            ? `${tm("employee.sendAsEmployeePermission")} (${scope})`
            : scope,
        )
        .join(", "),
      action: tm("employee.authorize"),
    });
  return state.value.last_error;
});
const authorizationUrl = computed(() =>
  safeAuthorizationUrl(authorization.value?.verification_url),
);
let timer;
let generation = 0;

async function connect(start = false, initial = false) {
  clearTimeout(timer);
  if (busy.value) return;
  busy.value = true;
  const current = generation;
  try {
    const response = start
      ? await pluginExtensionApi.post("haulbot_feishu_employee/authorize")
      : await pluginExtensionApi.get("haulbot_feishu_employee/account");
    if (current !== generation) return;
    if (response.data.status !== "ok") throw new Error(response.data.message);
    state.value = response.data.data;
    error.value = "";
    if (state.value.status === "authorizing")
      timer = setTimeout(() => connect(), 3000);
  } catch (cause) {
    if (current === generation) {
      state.value = { ...state.value, status: "error", authorization: null };
      error.value =
        cause?.response?.data?.message ||
        cause.message ||
        tm("employee.failed");
    }
  } finally {
    if (current === generation) busy.value = false;
  }
  if (
    current === generation &&
    initial &&
    !error.value &&
    state.value.status === "unauthorized" &&
    !state.value.app_ready &&
    !state.value.last_error
  )
    void connect(true);
}

watch(state, (value) => emit("status", value), { immediate: true });
void connect(false, true);
onBeforeUnmount(() => {
  generation++;
  clearTimeout(timer);
});
</script>
