<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  memoryApi,
  type MemoryMount,
  type MemorySource,
  type MemorySourceInput,
} from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import {
  createMemoryRequest,
  memoryData,
  memoryError,
  parseMemoryObject,
} from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const confirm = useConfirmDialog();
const sources = ref<MemorySource[]>([]);
const mounts = ref<MemoryMount[]>([]);
const loading = ref(false);
const busy = ref(false);
const error = ref("");
const sourceDialog = ref(false);
const mountDialog = ref(false);
const formError = ref("");
const validated = ref(false);
const name = ref("");
const url = ref("");
const headers = ref("{}");
const nodeUri = ref("viking://resources/context.md");
const toolUri = ref("");
const title = ref("");
const argumentsText = ref("{}");
const previewDialog = ref(false);
const previewUri = ref("");
const previewContent = ref("");
const previewLoading = ref(false);
const previewError = ref("");
const previewRequest = createMemoryRequest();
const requests = createMemoryRequest();
let active = true;
const tools = computed(() =>
  sources.value.flatMap((source) =>
    source.tools.map((tool) => ({
      ...tool,
      label: `${source.name} / ${tool.name}`,
    })),
  ),
);
const selectedTool = computed(() =>
  tools.value.find((tool) => tool.uri === toolUri.value),
);
watch([name, url, headers], () => {
  validated.value = false;
});

async function load() {
  const signal = requests.start();
  loading.value = true;
  error.value = "";
  try {
    const [sourceResult, mountResult] = await Promise.all([
      memoryApi.sources(signal),
      memoryApi.mounts(signal),
    ]);
    const sourceData = memoryData(sourceResult);
    const mountData = memoryData(mountResult);
    if (requests.current(signal)) {
      sources.value = sourceData.items;
      mounts.value = mountData.items;
    }
  } catch (err) {
    if (requests.current(signal))
      error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (requests.current(signal)) loading.value = false;
  }
}
function openSource() {
  name.value = "";
  url.value = "";
  headers.value = "{}";
  formError.value = "";
  validated.value = false;
  sourceDialog.value = true;
}
function sourcePayload(): MemorySourceInput {
  if (!name.value.trim() || !url.value.trim()) throw new Error(t("required"));
  const parsed = parseMemoryObject(headers.value);
  if (Object.values(parsed).some((value) => typeof value !== "string"))
    throw new Error(t("arranger.headersInvalid"));
  const endpoint = new URL(url.value.trim());
  if (!["http:", "https:"].includes(endpoint.protocol))
    throw new Error(t("arranger.urlInvalid"));
  return {
    name: name.value.trim(),
    url: endpoint.href,
    headers: parsed as Record<string, string>,
  };
}
async function saveSource(validateOnly = false) {
  busy.value = true;
  formError.value = "";
  try {
    let payload: MemorySourceInput;
    try {
      payload = sourcePayload();
    } catch {
      throw new Error(t("arranger.sourceInvalid"));
    }
    memoryData(
      await (validateOnly
        ? memoryApi.validateSource(payload)
        : memoryApi.addSource(payload)),
    );
    if (!active) return;
    if (validateOnly) validated.value = true;
    else {
      sourceDialog.value = false;
      headers.value = "{}";
      await load();
    }
  } catch (err) {
    if (active) formError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (active) busy.value = false;
  }
}
async function sourceAction(source: MemorySource, remove: boolean) {
  if (
    remove &&
    !(await askForConfirmation(
      t("arranger.deleteSourceConfirm", { name: source.name }),
      confirm,
    ))
  )
    return;
  if (!active) return;
  busy.value = true;
  error.value = "";
  try {
    memoryData(
      await (remove
        ? memoryApi.deleteSource(source.name)
        : memoryApi.syncSource(source.name)),
    );
    if (active) await load();
  } catch (err) {
    if (active) error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (active) busy.value = false;
  }
}
function openMount() {
  toolUri.value = "";
  nodeUri.value = "viking://resources/context.md";
  title.value = "";
  argumentsText.value = "{}";
  formError.value = "";
  mountDialog.value = true;
}
async function saveMount() {
  busy.value = true;
  formError.value = "";
  try {
    if (!toolUri.value || !nodeUri.value.trim()) throw new Error(t("required"));
    if (!nodeUri.value.trim().endsWith(".md"))
      throw new Error(t("arranger.nodeUriInvalid"));
    let args: Record<string, unknown>;
    try {
      args = parseMemoryObject(argumentsText.value);
    } catch {
      throw new Error(t("arranger.argumentsInvalid"));
    }
    memoryData(
      await memoryApi.addMount({
        node_uri: nodeUri.value.trim(),
        tool_uri: toolUri.value,
        title: title.value.trim() || undefined,
        arguments: args,
      }),
    );
    if (active) {
      mountDialog.value = false;
      await load();
    }
  } catch (err) {
    if (active) formError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (active) busy.value = false;
  }
}
async function previewMount(mount: MemoryMount) {
  const signal = previewRequest.start();
  previewDialog.value = true;
  previewUri.value = mount.node_uri;
  previewContent.value = "";
  previewError.value = "";
  previewLoading.value = true;
  try {
    const data = memoryData(await memoryApi.file(mount.node_uri, signal));
    if (previewRequest.current(signal)) previewContent.value = data.content;
  } catch (err) {
    if (previewRequest.current(signal))
      previewError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (previewRequest.current(signal)) previewLoading.value = false;
  }
}
async function removeMount(mount: MemoryMount) {
  if (
    !(await askForConfirmation(
      t("arranger.deleteMountConfirm", { uri: mount.node_uri }),
      confirm,
    )) ||
    !active
  )
    return;
  busy.value = true;
  try {
    memoryData(await memoryApi.deleteMount(mount.node_uri));
    if (active) await load();
  } catch (err) {
    if (active) error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (active) busy.value = false;
  }
}
onMounted(() => void load());
onBeforeUnmount(() => {
  active = false;
  requests.cancel();
  previewRequest.cancel();
  headers.value = "{}";
});
</script>

<template>
  <section>
    <div class="d-flex flex-wrap align-center ga-2 mb-4">
      <p class="text-body-2 text-medium-emphasis flex-grow-1">
        {{ t("arranger.description") }}
      </p>
      <v-btn
        variant="text"
        prepend-icon="mdi-refresh"
        :disabled="busy"
        @click="load"
        >{{ t("refresh") }}</v-btn
      >
    </div>
    <v-alert
      v-if="error"
      type="error"
      variant="tonal"
      class="mb-4"
      role="alert"
      >{{ error }}</v-alert
    >
    <v-progress-linear
      v-if="loading"
      indeterminate
      color="primary"
      :aria-label="t('loading')"
    />
    <div class="arranger-columns">
      <v-card variant="outlined" class="rounded-lg">
        <v-card-text>
          <div class="d-flex align-center ga-2 mb-4">
            <h2 class="text-h4">{{ t("arranger.sources") }}</h2>
            <v-spacer />
            <v-btn
              variant="tonal"
              color="primary"
              prepend-icon="mdi-plus"
              :disabled="busy"
              @click="openSource"
              >{{ t("arranger.addSource") }}</v-btn
            >
          </div>
          <p
            v-if="!loading && !sources.length"
            class="text-medium-emphasis py-6 text-center"
          >
            {{ t("arranger.noSources") }}
          </p>
          <v-list lines="three" bg-color="transparent">
            <v-list-item
              v-for="source in sources"
              :key="source.name"
              :title="source.name"
              :subtitle="source.url"
              class="source-row"
            >
              <div class="text-caption text-medium-emphasis">
                {{ t("arranger.toolCount", { count: source.tools.length }) }}
              </div>
              <template #append>
                <v-btn
                  variant="text"
                  icon="mdi-sync"
                  :aria-label="t('arranger.syncSource', { name: source.name })"
                  :disabled="busy"
                  @click="sourceAction(source, false)"
                />
                <v-btn
                  variant="text"
                  icon="mdi-delete-outline"
                  :aria-label="
                    t('arranger.deleteSource', { name: source.name })
                  "
                  :disabled="busy"
                  @click="sourceAction(source, true)"
                />
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
      </v-card>
      <v-card variant="outlined" class="rounded-lg">
        <v-card-text>
          <div class="d-flex align-center ga-2 mb-4">
            <h2 class="text-h4">{{ t("arranger.mounts") }}</h2>
            <v-spacer />
            <v-btn
              variant="tonal"
              color="primary"
              prepend-icon="mdi-plus"
              :disabled="busy || !tools.length"
              @click="openMount"
              >{{ t("arranger.addMount") }}</v-btn
            >
          </div>
          <p
            v-if="!loading && !mounts.length"
            class="text-medium-emphasis py-6 text-center"
          >
            {{ t("arranger.noMounts") }}
          </p>
          <v-list lines="three" bg-color="transparent">
            <v-list-item
              v-for="mount in mounts"
              :key="mount.node_uri"
              :title="mount.title || mount.node_uri"
              :subtitle="mount.node_uri"
              class="source-row"
            >
              <div class="text-caption text-medium-emphasis text-break">
                {{ mount.tool_uri }}
              </div>
              <template #append>
                <v-btn
                  icon="mdi-eye-outline"
                  variant="text"
                  :aria-label="t('arranger.preview')"
                  :disabled="busy"
                  @click="previewMount(mount)"
                />
                <v-btn
                  icon="mdi-link-off"
                  variant="text"
                  :aria-label="
                    t('arranger.removeMount', { uri: mount.node_uri })
                  "
                  :disabled="busy"
                  @click="removeMount(mount)"
                />
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
      </v-card>
    </div>
    <v-dialog
      v-model="sourceDialog"
      max-width="640"
      :persistent="busy"
      aria-labelledby="memory-source-title"
    >
      <v-card>
        <v-card-title id="memory-source-title" class="text-h3 pa-4 pb-0 pl-6">{{
          t("arranger.addSource")
        }}</v-card-title>
        <v-card-text class="pt-5">
          <v-alert type="info" variant="tonal" class="mb-4">{{
            t("arranger.httpOnly")
          }}</v-alert>
          <v-text-field
            v-model="name"
            :label="t('arranger.sourceName')"
            :disabled="busy"
            variant="outlined"
            required
            autofocus
          />
          <v-text-field
            v-model="url"
            :label="t('arranger.sourceUrl')"
            :disabled="busy"
            variant="outlined"
            type="url"
            required
          />
          <v-textarea
            v-model="headers"
            :label="t('arranger.headers')"
            :hint="t('arranger.headersHint')"
            persistent-hint
            :disabled="busy"
            variant="outlined"
            rows="3"
            autocomplete="off"
            spellcheck="false"
          />
          <v-alert
            v-if="formError"
            type="error"
            variant="tonal"
            class="mt-3"
            role="alert"
            >{{ formError }}</v-alert
          >
          <v-alert
            v-if="validated"
            type="success"
            variant="tonal"
            class="mt-3"
            role="status"
            >{{ t("arranger.validated") }}</v-alert
          >
        </v-card-text>
        <v-card-actions class="pa-4">
          <v-btn
            variant="text"
            :disabled="busy || !name.trim() || !url.trim()"
            @click="saveSource(true)"
            >{{ t("arranger.validate") }}</v-btn
          >
          <v-spacer /><v-btn
            variant="text"
            :disabled="busy"
            @click="
              sourceDialog = false;
              headers = '{}';
            "
            >{{ t("cancel") }}</v-btn
          >
          <v-btn
            variant="tonal"
            color="primary"
            :loading="busy"
            :disabled="!name.trim() || !url.trim()"
            @click="saveSource()"
            >{{ t("save") }}</v-btn
          >
        </v-card-actions>
      </v-card>
    </v-dialog>
    <v-dialog
      v-model="mountDialog"
      max-width="720"
      :persistent="busy"
      aria-labelledby="memory-mount-title"
    >
      <v-card>
        <v-card-title id="memory-mount-title" class="text-h3 pa-4 pb-0 pl-6">{{
          t("arranger.addMount")
        }}</v-card-title>
        <v-card-text class="pt-5">
          <v-select
            v-model="toolUri"
            :items="tools"
            item-title="label"
            item-value="uri"
            :label="t('arranger.tool')"
            :disabled="busy"
            variant="outlined"
          />
          <p
            v-if="selectedTool?.description"
            class="text-body-2 text-medium-emphasis mb-4"
          >
            {{ selectedTool.description }}
          </p>
          <v-text-field
            v-model="nodeUri"
            :label="t('arranger.nodeUri')"
            :hint="t('arranger.nodeUriHint')"
            persistent-hint
            :disabled="busy"
            variant="outlined"
            required
          />
          <v-text-field
            v-model="title"
            :label="t('arranger.nodeTitle')"
            :disabled="busy"
            variant="outlined"
          />
          <v-textarea
            v-model="argumentsText"
            :label="t('arranger.arguments')"
            :disabled="busy"
            variant="outlined"
            rows="5"
            spellcheck="false"
          />
          <details v-if="selectedTool?.input_schema">
            <summary>{{ t("arranger.inputSchema") }}</summary>
            <pre class="schema-content">{{
              JSON.stringify(selectedTool.input_schema, null, 2)
            }}</pre>
          </details>
          <v-alert
            v-if="formError"
            type="error"
            variant="tonal"
            class="mt-3"
            role="alert"
            >{{ formError }}</v-alert
          >
        </v-card-text>
        <v-card-actions class="pa-4"
          ><v-spacer />
          <v-btn variant="text" :disabled="busy" @click="mountDialog = false">{{
            t("cancel")
          }}</v-btn>
          <v-btn
            variant="tonal"
            color="primary"
            :loading="busy"
            :disabled="!toolUri || !nodeUri.trim()"
            @click="saveMount"
            >{{ t("save") }}</v-btn
          >
        </v-card-actions>
      </v-card>
    </v-dialog>
    <v-dialog
      v-model="previewDialog"
      max-width="960"
      aria-labelledby="memory-preview-title"
      @update:model-value="!$event && previewRequest.cancel()"
    >
      <v-card>
        <v-card-title
          id="memory-preview-title"
          class="text-h3 pa-4 pb-0 pl-6"
          >{{ t("arranger.preview") }}</v-card-title
        >
        <v-card-text class="pt-5">
          <p class="text-caption text-medium-emphasis text-break mb-3">
            {{ previewUri }}
          </p>
          <v-progress-linear
            v-if="previewLoading"
            indeterminate
            color="primary"
            :aria-label="t('loading')"
          />
          <v-alert
            v-if="previewError"
            type="error"
            variant="tonal"
            role="alert"
            >{{ previewError }}</v-alert
          >
          <pre v-else-if="!previewLoading" class="schema-content">{{
            previewContent
          }}</pre>
        </v-card-text>
        <v-card-actions class="pa-4"
          ><v-spacer /><v-btn
            variant="text"
            @click="
              previewDialog = false;
              previewRequest.cancel();
            "
            >{{ t("close") }}</v-btn
          ></v-card-actions
        >
      </v-card>
    </v-dialog>
  </section>
</template>

<style scoped>
.arranger-columns {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 20px;
}
.arranger-columns > * {
  min-width: 0;
}
.source-row {
  padding-inline: 0;
}
.source-row :deep(.v-list-item-subtitle) {
  overflow-wrap: anywhere;
  white-space: normal;
}
.schema-content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 0.8rem;
  margin-top: 12px;
}
@media (max-width: 1100px) {
  .arranger-columns {
    grid-template-columns: 1fr;
  }
}
</style>
