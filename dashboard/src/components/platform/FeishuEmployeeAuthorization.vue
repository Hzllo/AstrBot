<template>
  <section class="bot-editor__section">
    <div :class="{ 'employee-account-summary': statusOnly }">
      <div>
        <h3>{{ tm("employee.title") }}</h3>
        <p v-if="!statusOnly" class="mb-3">{{ tm("employee.description") }}</p>
        <div role="status" aria-live="polite" :class="statusOnly ? 'mt-2' : 'mb-3'">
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
      </div>
      <v-btn v-if="statusOnly" type="button" variant="tonal" color="primary"
        @click="emit('open-connection')">
        {{ tm("employee.openConnection") }}
      </v-btn>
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
    <div v-if="!statusOnly && applicationQrUrl" class="feishu-employee-qr-flow mb-4">
      <div class="feishu-employee-qr-step" :class="{ 'is-complete': employeeQrUrl }">
        <div class="feishu-employee-qr-title">{{ tm("employee.stages.application") }}</div>
        <div class="feishu-employee-qr-frame">
          <QrCodeViewer
            :key="applicationQrUrl"
            :value="applicationQrUrl"
            :alt="tm('employee.stages.application')"
            :size="260"
          />
          <div v-if="employeeQrUrl" class="feishu-employee-qr-complete" aria-label="completed">
            <v-icon size="54" color="success">mdi-check-circle</v-icon>
          </div>
        </div>
        <p v-if="applicationAuthorization?.user_code" class="mt-2">
          <code>{{ applicationAuthorization.user_code }}</code>
        </p>
      </div>
      <div v-if="employeeQrUrl" class="feishu-employee-qr-step">
        <div class="feishu-employee-qr-title">{{ tm("employee.stages.employee") }}</div>
        <QrCodeViewer
          :key="employeeQrUrl"
          :value="employeeQrUrl"
          :alt="tm('employee.stages.employee')"
          :size="260"
        />
        <p v-if="authorization?.user_code" class="mt-2">
          <code>{{ authorization.user_code }}</code>
        </p>
      </div>
    </div>
    <div v-if="!statusOnly" class="d-flex ga-2 flex-wrap">
      <v-btn
        v-if="canReconnect && state.status !== 'authorizing'"
        type="button"
        variant="tonal"
        color="primary"
        :loading="busy"
        :disabled="busy || reconnectPending"
        @click="reconnect"
      >
        {{ tm("employee.reconnect") }}
      </v-btn>
      <v-btn
        v-else-if="state.status !== 'authorizing'"
        type="button"
        variant="tonal"
        color="primary"
        :loading="busy"
        :disabled="busy"
        @click="connect(true)"
      >
        {{ tm(state.app_ready ? "employee.authorize" : "employee.connect") }}
      </v-btn>
      <v-btn type="button" variant="text" :disabled="busy || reconnectPending" @click="connect()">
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
      <slot />
    </div>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { pluginExtensionApi } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { safeAuthorizationUrl } from "@/utils/platformTemplates.mjs";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import QrCodeViewer from "@/components/shared/QrCodeViewer.vue";

const props = defineProps({ statusOnly: { type: Boolean, default: false } });
const emit = defineEmits(["status", "open-connection"]);
const { tm } = useModuleI18n("features/platform");
const state = ref({ status: "unauthorized" });
const authorization = computed(() => state.value.authorization);
const canReconnect = computed(() => Boolean(state.value.account?.open_id));
const busy = ref(false);
const reconnectPending = ref(false);
const error = ref("");
const confirmDialog = useConfirmDialog();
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
      action: tm(
        props.statusOnly
          ? "employee.openConnection"
          : canReconnect.value
          ? "employee.reconnect"
          : "employee.authorize",
      ),
    });
  return state.value.last_error;
});
const authorizationUrl = computed(() =>
  props.statusOnly ? "" : safeAuthorizationUrl(authorization.value?.verification_url),
);
const applicationAuthorization = ref(null);
const employeeAuthorization = ref(null);
const applicationQrUrl = computed(() => safeAuthorizationUrl(applicationAuthorization.value?.verification_url));
const employeeQrUrl = computed(() => safeAuthorizationUrl(employeeAuthorization.value?.verification_url));
let timer;
let generation = 0;

watch(authorization, (value) => {
  if (!value) return;
  if (value.stage === "application") applicationAuthorization.value = value;
  if (value.stage === "employee") employeeAuthorization.value = value;
}, { immediate: true });

async function connect(start = false, initial = false, restart = false) {
  if (start && props.statusOnly) return;
  clearTimeout(timer);
  if (busy.value || reconnectPending.value) return;
  if (start) {
    applicationAuthorization.value = null;
    employeeAuthorization.value = null;
  }
  busy.value = true;
  const current = generation;
  try {
    const response = start
      ? await pluginExtensionApi.post(
          "haulbot_feishu_employee/authorize",
          restart ? { restart: true } : undefined,
        )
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
    !props.statusOnly &&
    initial &&
    !error.value &&
    state.value.status === "unauthorized" &&
    !state.value.app_ready &&
    !state.value.last_error
  )
    void connect(true);
}

async function reconnect() {
  if (busy.value || reconnectPending.value || props.statusOnly) return;
  reconnectPending.value = true;
  const current = generation;
  try {
    if (
      !(await askForConfirmation(
        tm("employee.reconnectConfirm"),
        confirmDialog,
        {
          title: tm("employee.reconnectTitle"),
          cancelText: tm("employee.cancel"),
          confirmText: tm("employee.reconnectAction"),
        },
      ))
    )
      return;
    if (current !== generation) return;
    reconnectPending.value = false;
    await connect(true, false, true);
  } finally {
    reconnectPending.value = false;
  }
}

watch(state, (value) => emit("status", value), { immediate: true });
void connect(false, true);
onBeforeUnmount(() => {
  generation++;
  clearTimeout(timer);
});
</script>

<style scoped>
.employee-account-summary { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 16px; }
.employee-account-summary + .v-alert { margin-top: 12px; }
.feishu-employee-qr-flow { display: grid; grid-template-columns: repeat(2, minmax(260px, 1fr)); gap: 20px; max-width: 620px; }
.feishu-employee-qr-step { min-width: 0; text-align: center; }
.feishu-employee-qr-title { margin-bottom: 8px; font-weight: 600; }
.feishu-employee-qr-frame { position: relative; display: inline-flex; }
.feishu-employee-qr-frame :deep(img), .feishu-employee-qr-frame :deep(canvas) { display: block; border-radius: 12px; }
.feishu-employee-qr-complete { position: absolute; inset: 0; display: grid; place-items: center; border-radius: 12px; background: rgba(var(--v-theme-surface), .72); backdrop-filter: blur(5px); }
@media (max-width: 700px) {
  .feishu-employee-qr-flow { grid-template-columns: 1fr; }
}
</style>
