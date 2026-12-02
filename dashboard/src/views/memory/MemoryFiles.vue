<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import { memoryApi, type MemoryFile } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import {
  appendMemoryPage,
  createMemoryRequest,
  memoryData,
  memoryError,
} from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const confirm = useConfirmDialog();
const uri = ref("viking://");
const path = ref(uri.value);
const query = ref("");
const searching = ref(false);
const hasMore = ref(false);
let offset = 0;
const items = ref<MemoryFile[]>([]);
const loading = ref(false);
const error = ref("");
const notice = ref("");
const busy = ref(false);
const dialog = ref(false);
const fileUri = ref("");
const content = ref("");
const original = ref("");
const editorLoading = ref(false);
const editorError = ref("");
const editorLoadFailed = ref(false);
const revision = ref<string>();
const editable = ref(true);
const isNew = ref(false);
const upload = ref<HTMLInputElement>();
const listRequest = createMemoryRequest();
const fileRequest = createMemoryRequest();
let active = true;
const dirty = computed(() => content.value !== original.value);

async function load(target = uri.value, search = false, append = false) {
  const nextOffset = append ? offset + 50 : 0;
  const signal = listRequest.start();
  loading.value = true;
  error.value = "";
  notice.value = "";
  try {
    const data = memoryData(
      await (search
        ? memoryApi.search((query.value || "").trim(), signal)
        : memoryApi.files(target, signal, nextOffset)),
    );
    if (!listRequest.current(signal)) return;
    items.value = append
      ? appendMemoryPage(items.value, data.items)
      : data.items;
    hasMore.value = !search && "has_more" in data && Boolean(data.has_more);
    offset = nextOffset;
    searching.value = search;
    if (!search) {
      uri.value = target;
      path.value = target;
    }
  } catch (err) {
    if (listRequest.current(signal)) {
      if (!append) items.value = [];
      error.value = memoryError(err, t("requestFailed"));
    }
  } finally {
    if (listRequest.current(signal)) loading.value = false;
  }
}
async function openFile(item: MemoryFile) {
  if (item.is_dir) {
    void load(item.uri);
    return;
  }
  const signal = fileRequest.start();
  dialog.value = true;
  isNew.value = false;
  fileUri.value = item.uri;
  content.value = "";
  original.value = "";
  editorError.value = "";
  editorLoadFailed.value = false;
  editable.value = false;
  revision.value = undefined;
  editorLoading.value = true;
  try {
    const data = memoryData(await memoryApi.file(item.uri, signal));
    if (fileRequest.current(signal)) {
      content.value = data.content;
      original.value = data.content;
      editable.value = data.editable;
      revision.value = data.revision;
    }
  } catch (err) {
    if (fileRequest.current(signal)) {
      editorLoadFailed.value = true;
      editorError.value = memoryError(err, t("requestFailed"));
    }
  } finally {
    if (fileRequest.current(signal)) editorLoading.value = false;
  }
}
function newFile() {
  fileRequest.cancel();
  isNew.value = true;
  editable.value = true;
  revision.value = undefined;
  fileUri.value =
    uri.value === "viking://"
      ? "viking://resources/"
      : `${uri.value.replace(/\/$/, "")}/`;
  content.value = "";
  original.value = "";
  editorError.value = "";
  editorLoadFailed.value = false;
  editorLoading.value = false;
  dialog.value = true;
}
async function closeEditor() {
  if (busy.value) return;
  if (dirty.value && !(await askForConfirmation(t("files.discard"), confirm)))
    return;
  fileRequest.cancel();
  content.value = original.value;
  dialog.value = false;
}
async function save() {
  if (!editable.value || editorLoadFailed.value || busy.value) return;
  if (!fileUri.value.trim()) {
    editorError.value = t("required");
    return;
  }
  busy.value = true;
  editorError.value = "";
  try {
    memoryData(
      await memoryApi.writeFile({
        uri: fileUri.value.trim(),
        content: content.value,
        expected_revision: revision.value,
      }),
    );
    if (!active) return;
    original.value = content.value;
    dialog.value = false;
    await load();
    notice.value = t("files.saved");
  } catch (err) {
    if (active) editorError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (active) busy.value = false;
  }
}
async function remove(item: MemoryFile) {
  if (
    !(await askForConfirmation(
      t("files.deleteConfirm", { name: item.name }),
      confirm,
    )) ||
    !active
  )
    return;
  busy.value = true;
  try {
    memoryData(await memoryApi.deleteFile(item.uri));
    if (active) await load();
  } catch (err) {
    if (active) error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (active) busy.value = false;
  }
}
async function importFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  busy.value = true;
  error.value = "";
  try {
    memoryData(await memoryApi.importFile(file));
    if (active) {
      await load();
      notice.value = t("files.imported");
    }
  } catch (err) {
    if (active) error.value = memoryError(err, t("requestFailed"));
  } finally {
    input.value = "";
    if (active) busy.value = false;
  }
}
function search() {
  void load(uri.value, Boolean((query.value || "").trim()));
}
onBeforeRouteLeave(
  async () =>
    !dirty.value || (await askForConfirmation(t("files.discard"), confirm)),
);
onMounted(() => void load());
onBeforeUnmount(() => {
  active = false;
  listRequest.cancel();
  fileRequest.cancel();
});
</script>

<template>
  <section>
    <div class="d-flex flex-wrap ga-2 mb-4">
      <v-btn
        variant="tonal"
        prepend-icon="mdi-file-plus-outline"
        :disabled="busy"
        @click="newFile"
        >{{ t("files.new") }}</v-btn
      >
      <v-btn
        variant="text"
        prepend-icon="mdi-upload"
        :loading="busy"
        @click="upload?.click()"
        >{{ t("files.import") }}</v-btn
      >
      <input
        ref="upload"
        type="file"
        accept=".txt,.md,.pdf,.docx,.csv,.json"
        hidden
        @change="importFile"
      />
      <v-spacer />
      <v-btn
        variant="text"
        prepend-icon="mdi-refresh"
        :disabled="busy"
        @click="load()"
        >{{ t("refresh") }}</v-btn
      >
    </div>
    <form class="d-flex ga-2 mb-3" @submit.prevent="load(path.trim())">
      <v-text-field
        v-model="path"
        :label="t('files.path')"
        variant="outlined"
        density="compact"
        hide-details
      />
      <v-btn
        type="submit"
        variant="tonal"
        :disabled="!path.trim() || loading"
        >{{ t("files.go") }}</v-btn
      >
    </form>
    <form class="d-flex ga-2 mb-4" @submit.prevent="search">
      <v-text-field
        v-model="query"
        :label="t('files.search')"
        variant="outlined"
        density="compact"
        hide-details
        clearable
        @click:clear="load()"
      />
      <v-btn type="submit" variant="tonal" :disabled="loading">{{
        t("files.searchButton")
      }}</v-btn>
    </form>
    <v-alert
      v-if="error"
      type="error"
      variant="tonal"
      class="mb-4"
      role="alert"
      >{{ error }}</v-alert
    >
    <v-alert
      v-if="notice"
      type="success"
      variant="tonal"
      class="mb-4"
      role="status"
      >{{ notice }}</v-alert
    >
    <v-progress-linear
      v-if="loading"
      indeterminate
      color="primary"
      :aria-label="t('loading')"
    />
    <v-card
      v-if="!loading && !items.length && !error"
      variant="outlined"
      class="pa-8 text-center text-medium-emphasis"
    >
      {{ searching ? t("files.noResults") : t("files.empty") }}
    </v-card>
    <v-list v-else lines="two" class="memory-file-list" bg-color="transparent">
      <v-list-item
        v-for="item in items"
        :key="item.uri"
        :title="item.name"
        :subtitle="item.uri"
        :prepend-icon="
          item.is_dir ? 'mdi-folder-outline' : 'mdi-file-document-outline'
        "
        :disabled="busy"
        @click="openFile(item)"
      >
        <template #append>
          <v-btn
            :aria-label="t('files.delete', { name: item.name })"
            icon="mdi-delete-outline"
            variant="text"
            :disabled="busy"
            @click.stop="remove(item)"
          />
        </template>
      </v-list-item>
    </v-list>
    <div v-if="hasMore && !searching" class="text-center mt-4">
      <v-btn
        variant="tonal"
        :loading="loading"
        :disabled="busy"
        @click="load(uri, false, true)"
        >{{ t("loadMore") }}</v-btn
      >
    </div>
    <v-dialog
      :model-value="dialog"
      max-width="960"
      persistent
      aria-labelledby="memory-editor-title"
    >
      <v-card>
        <v-card-title id="memory-editor-title" class="text-h3 pa-4 pb-0 pl-6">{{
          isNew ? t("files.new") : t("files.edit")
        }}</v-card-title>
        <v-card-text class="pt-5">
          <v-text-field
            v-model="fileUri"
            :label="t('files.path')"
            :readonly="!isNew"
            :disabled="busy"
            variant="outlined"
          />
          <v-progress-linear
            v-if="editorLoading"
            indeterminate
            color="primary"
          />
          <v-alert
            v-if="editorError"
            type="error"
            variant="tonal"
            class="mb-3"
            role="alert"
            >{{ editorError }}</v-alert
          >
          <v-alert
            v-if="!editorLoading && !editable && !editorLoadFailed"
            type="info"
            variant="tonal"
            class="mb-3"
            >{{ t("files.readOnly") }}</v-alert
          >
          <v-textarea
            v-model="content"
            :label="t('files.content')"
            rows="16"
            variant="outlined"
            :disabled="editorLoading || busy || editorLoadFailed || !editable"
            hide-details
          />
        </v-card-text>
        <v-card-actions class="pa-4">
          <v-spacer />
          <v-btn variant="text" :disabled="busy" @click="closeEditor">{{
            t("cancel")
          }}</v-btn>
          <v-btn
            variant="tonal"
            color="primary"
            :loading="busy"
            :disabled="
              editorLoading ||
              !fileUri.trim() ||
              (!isNew && !dirty) ||
              editorLoadFailed ||
              !editable
            "
            @click="save"
            >{{ t("save") }}</v-btn
          >
        </v-card-actions>
      </v-card>
    </v-dialog>
  </section>
</template>

<style scoped>
.memory-file-list :deep(.v-list-item) {
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  border-radius: 8px;
  margin-bottom: 8px;
}
.memory-file-list :deep(.v-list-item-subtitle) {
  overflow-wrap: anywhere;
  white-space: normal;
}
</style>
