<template>
  <div>
    <FeishuEmployeeAuthorization status-only @status="accountStatus = $event" @open-connection="openConnection" />
    <p class="dashboard-subtitle mt-4 mb-3">{{ tm("employee.setupDescription") }}</p>
    <v-switch
      :model-value="modelValue.enable === true"
      :label="tm('workspace.enabled')"
      :hint="tm('employee.enableHint')"
      persistent-hint
      color="primary"
      @update:model-value="update('enable', $event === true)"
    />
    <v-select
      class="mt-4"
      :model-value="replyMode"
      :items="['smart', 'off', 'auto'].map(value => ({ value, title: tm(`employee.replyModes.${value}`) }))"
      :label="tm('employee.replyOptions')"
      :hint="tm(`employee.replyHints.${replyMode}`)"
      persistent-hint
      variant="outlined"
      density="compact"
      @update:model-value="update('reply_mode', $event)"
    />
    <v-text-field
      class="mt-4"
      :model-value="replyDelaySeconds"
      type="number"
      min="0"
      :label="tm('employee.replyDelay')"
      :hint="tm('employee.replyDelayHint')"
      persistent-hint
      variant="outlined"
      density="compact"
      @update:model-value="
        update('reply_delay_seconds', Math.max(0, Math.trunc(Number($event) || 0)))
      "
    />
    <p v-if="!accountKey" class="dashboard-subtitle mt-3">{{ tm("employee.connectToChoose") }}</p>
    <div v-for="kind in ['group', 'user']" :key="kind" class="mt-4">
      <v-autocomplete
        :model-value="
          (modelValue[targetFields[kind]] || []).map((item) => item.id)
        "
        :search="searches[kind].query"
        :items="targetItems[kind]"
        :label="tm(`employee.targets.${kind}.label`)"
        :hint="tm(`employee.targets.${kind}.hint`)"
        :no-data-text="
          tm(
            kind === 'user' && !searches[kind].query.trim()
              ? 'employee.typeName'
              : 'employee.noTargets',
          )
        "
        :maxlength="kind === 'group' ? 64 : 50"
        :loading="searches[kind].busy"
        :disabled="!canSearch[kind]"
        item-title="name"
        item-value="id"
        variant="outlined"
        density="compact"
        autocomplete="off"
        autocorrect="off"
        autocapitalize="none"
        :spellcheck="false"
        multiple
        chips
        closable-chips
        no-filter
        persistent-hint
        @update:search="scheduleSearch(kind, $event)"
        @update:model-value="updateTargets(kind, $event)"
      >
        <template #item="{ props: itemProps, item }">
          <v-list-item v-bind="itemProps" :subtitle="item.raw.description" />
        </template>
      </v-autocomplete>
      <p
        v-if="accountKey && !canSearch[kind]"
        class="dashboard-section-subtitle mt-2"
      >
        {{ tm(`employee.targets.${kind}.permission`) }}
      </p>
      <v-alert
        v-if="searches[kind].error"
        type="error"
        variant="tonal"
        role="alert"
        class="mt-2"
      >
        {{ searches[kind].error }}
        <v-btn type="button" variant="text" @click="searchTargets(kind)">
          {{ tm(`employee.targets.${kind}.retry`) }}
        </v-btn>
      </v-alert>
      <v-btn
        v-if="searches[kind].hasMore && searches[kind].pageToken"
        type="button"
        variant="text"
        :disabled="searches[kind].busy"
        @click="searchTargets(kind, true)"
      >
        {{ tm(`employee.targets.${kind}.more`) }}
      </v-btn>
      <p v-else-if="searches[kind].hasMore" class="dashboard-section-subtitle mt-2">
        {{ tm("employee.narrowSearch") }}
      </p>
    </div>
    <p
      v-if="
        modelValue.enable === true &&
        !modelValue.group_targets?.length &&
        !modelValue.private_targets?.length
      "
      class="dashboard-section-subtitle mt-3"
    >
      {{ tm("employee.chooseTarget") }}
    </p>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from "vue";
import { pluginExtensionApi } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { useRouter } from "vue-router";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import FeishuEmployeeAuthorization from "./FeishuEmployeeAuthorization.vue";

const props = defineProps({
  modelValue: { type: Object, required: true },
  hasUnsavedChanges: { type: Boolean, default: false },
});
const emit = defineEmits(["update:modelValue"]);
const { tm } = useModuleI18n("features/platform");
const router = useRouter();
const confirmDialog = useConfirmDialog();
const openingConnection = ref(false);
const replyMode = computed(() => props.modelValue.reply_mode ?? "smart");
const replyDelaySeconds = computed(
  () => props.modelValue.reply_delay_seconds ?? 60,
);
const targetFields = { group: "group_targets", user: "private_targets" };
const accountStatus = ref({ status: "unauthorized" });
const accountKey = computed(() => {
  const account = accountStatus.value.account;
  return account?.open_id && account?.tenant_key
    ? `${account.tenant_key}:${account.open_id}`
    : "";
});
const canSearch = computed(() => ({
  group: Boolean(
    accountKey.value && accountStatus.value.scope?.includes("im:chat:read"),
  ),
  user: Boolean(
    accountKey.value &&
      accountStatus.value.scope?.includes("contact:user:search"),
  ),
}));
const searches = reactive(
  Object.fromEntries(
    Object.keys(targetFields).map((kind) => [
      kind,
      {
        query: "",
        items: [],
        busy: false,
        error: "",
        hasMore: false,
        pageToken: "",
        generation: 0,
      },
    ]),
  ),
);
const targetItems = computed(() =>
  Object.fromEntries(
    Object.entries(targetFields).map(([kind, field]) => [
      kind,
      [
        ...new Map(
          [...(props.modelValue[field] || []), ...searches[kind].items].map(
            (item) => [item.id, item],
          ),
        ).values(),
      ],
    ]),
  ),
);
const timers = {};
let disposed = false;

async function openConnection() {
  if (disposed || openingConnection.value) return;
  openingConnection.value = true;
  try {
    if (props.hasUnsavedChanges) {
      const options = {
        title: tm("employee.leaveTitle"),
        message: tm("employee.leaveConfirm"),
        cancelText: tm("employee.keepEditing"),
        confirmText: tm("employee.discardAndConnect"),
      };
      const confirmed = confirmDialog
        ? await confirmDialog(options).catch(() => false)
        : await askForConfirmation(options.message);
      if (!confirmed) return;
    }
    if (!disposed) await router.push({ name: "FeishuEmployee" });
  } finally {
    if (!disposed) openingConnection.value = false;
  }
}

function update(key, value) {
  emit("update:modelValue", {
    type: "feishu_employee",
    id: props.modelValue.id,
    name: props.modelValue.name || "",
    enable: props.modelValue.enable === true,
    reply_mode: replyMode.value,
    reply_delay_seconds: replyDelaySeconds.value,
    group_targets: (props.modelValue.group_targets || []).map(
      ({ id, name }) => ({
        id,
        name,
      }),
    ),
    private_targets: (props.modelValue.private_targets || []).map(
      ({ id, name }) => ({
        id,
        name,
      }),
    ),
    [key]: value,
  });
}

function updateTargets(kind, ids) {
  const items = new Map(targetItems.value[kind].map((item) => [item.id, item]));
  update(
    targetFields[kind],
    [...new Set(ids)]
      .filter((id) => items.has(id))
      .map((id) => ({ id, name: items.get(id).name })),
  );
}

function scheduleSearch(kind, query) {
  const search = searches[kind];
  clearTimeout(timers[kind]);
  search.generation++;
  search.query = String(query || "");
  search.items = [];
  search.busy = false;
  search.error = "";
  search.hasMore = false;
  search.pageToken = "";
  if (!canSearch.value[kind] || (kind === "user" && !search.query.trim()))
    return;
  timers[kind] = setTimeout(() => void searchTargets(kind), 300);
}

async function searchTargets(kind, append = false) {
  const search = searches[kind];
  clearTimeout(timers[kind]);
  if (
    disposed ||
    search.busy ||
    !canSearch.value[kind] ||
    (kind === "user" && !search.query.trim())
  )
    return;
  const current = search.generation;
  const identity = accountKey.value;
  const query = search.query.trim();
  const pageToken = append ? search.pageToken : "";
  search.busy = true;
  search.error = "";
  try {
    const response = await pluginExtensionApi.get(
      "haulbot_feishu_employee/targets",
      {
        params: { kind, query, page_token: pageToken || undefined },
      },
    );
    if (
      disposed ||
      current !== search.generation ||
      identity !== accountKey.value ||
      !canSearch.value[kind]
    )
      return;
    if (response.data.status !== "ok") throw new Error(response.data.message);
    const data = response.data.data;
    search.items = [
      ...new Map(
        [...(append ? search.items : []), ...data.items].map((item) => [
          item.id,
          item,
        ]),
      ).values(),
    ];
    search.hasMore = data.has_more === true;
    search.pageToken = data.page_token || "";
  } catch (cause) {
    if (
      !disposed &&
      current === search.generation &&
      identity === accountKey.value
    )
      search.error =
        cause?.response?.data?.message ||
        cause.message ||
        tm("employee.searchFailed");
  } finally {
    if (
      !disposed &&
      current === search.generation &&
      identity === accountKey.value
    )
      search.busy = false;
  }
}

watch(
  [accountKey, () => canSearch.value.group, () => canSearch.value.user],
  () => {
    for (const kind of Object.keys(targetFields))
      scheduleSearch(kind, searches[kind].query);
  },
);
onBeforeUnmount(() => {
  disposed = true;
  for (const kind of Object.keys(targetFields)) {
    searches[kind].generation++;
    clearTimeout(timers[kind]);
  }
});
</script>
