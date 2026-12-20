<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import { useTheme } from "vuetify";
import { getAuthSession, onAuthSessionChange } from "@/api/http";
import { memoryApi, type MemoryFile } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import {
  appendMemoryPage,
  displayMemoryPath,
  memoryPathUri,
  memoryRoots,
  createMemoryRequest,
  memoryData,
  memoryAlertClass,
  memoryError,
} from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const theme = useTheme();
const alertClass = computed(() => memoryAlertClass(theme.current.value.dark));
const confirm = useConfirmDialog();
const props = defineProps<{ userRoot?: string | null }>();
const roots = computed(() => memoryRoots(props.userRoot, t));
const show = (uri: string) => displayMemoryPath(uri, roots.value);
const uri = ref("viking://");
const path = ref(show(uri.value));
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
const session = getAuthSession();
const listRequest = createMemoryRequest(session);
const fileRequest = createMemoryRequest(session);
const mutationRequest = createMemoryRequest(session);
let active = true;
const dirty = computed(() => content.value !== original.value);

function reset() {
  listRequest.cancel();
  fileRequest.cancel();
  mutationRequest.cancel();
  items.value = [];
  content.value = original.value = fileUri.value = query.value = "";
  dialog.value = busy.value = loading.value = editorLoading.value = false;
  editable.value = false;
  revision.value = undefined;
  isNew.value = editorLoadFailed.value = false;
  error.value = editorError.value = notice.value = "";
  uri.value = "viking://";
  path.value = show(uri.value);
  hasMore.value = searching.value = false;
  offset = 0;
}
function currentSession() {
  if (active && session === getAuthSession()) return true;
  reset();
  return false;
}
const stopSessionWatch = onAuthSessionChange(() => {
  currentSession();
});

async function load(target = uri.value, search = false, append = false) {
  if (!currentSession()) return;
  const nextOffset = append ? offset + 50 : 0;
  const signal = listRequest.start();
  loading.value = true;
  error.value = "";
  notice.value = "";
  try {
    const data = memoryData(
      await (search
        ? memoryApi.search((query.value || "").trim(), signal, session)
        : memoryApi.files(target, signal, nextOffset, session)),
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
      path.value = show(target);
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
  if (!currentSession()) return;
  if (item.is_dir) {
    void load(item.uri);
    return;
  }
  const signal = fileRequest.start();
  dialog.value = true;
  isNew.value = false;
  fileUri.value = show(item.uri);
  content.value = "";
  original.value = "";
  editorError.value = "";
  editorLoadFailed.value = false;
  editable.value = false;
  revision.value = undefined;
  editorLoading.value = true;
  try {
    const data = memoryData(await memoryApi.file(item.uri, signal, session));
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
  if (!currentSession()) return;
  fileRequest.cancel();
  isNew.value = true;
  editable.value = true;
  revision.value = undefined;
  fileUri.value = `${show(
    uri.value === "viking://" && props.userRoot
      ? `${props.userRoot}/resources`
      : uri.value.replace(/\/$/, ""),
  )}/`;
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
  if (!currentSession()) return;
  if (!editable.value || editorLoadFailed.value || busy.value) return;
  if (!fileUri.value.trim()) {
    editorError.value = t("required");
    return;
  }
  const signal = mutationRequest.start();
  busy.value = true;
  editorError.value = "";
  try {
    memoryData(
      await memoryApi.writeFile(
        {
          uri: memoryPathUri(fileUri.value.trim(), roots.value),
          content: content.value,
          expected_revision: revision.value,
        },
        signal,
        session,
      ),
    );
    if (!currentSession() || !mutationRequest.current(signal)) return;
    original.value = content.value;
    dialog.value = false;
    await load();
    if (currentSession() && mutationRequest.current(signal))
      notice.value = t("files.saved");
  } catch (err) {
    if (currentSession() && mutationRequest.current(signal))
      editorError.value = memoryError(err, t("requestFailed"));
  } finally {
    if (currentSession() && mutationRequest.current(signal)) busy.value = false;
  }
}
async function remove(item: MemoryFile) {
  if (
    !currentSession() ||
    busy.value ||
    roots.value.some(([root]) => root === item.uri)
  )
    return;
  const signal = mutationRequest.start();
  if (
    !(await askForConfirmation(
      t("files.deleteConfirm", { name: item.name }),
      confirm,
      { signal },
    )) ||
    !currentSession() ||
    !mutationRequest.current(signal)
  )
    return;
  busy.value = true;
  try {
    memoryData(await memoryApi.deleteFile(item.uri, signal, session));
    if (currentSession() && mutationRequest.current(signal)) await load();
  } catch (err) {
    if (currentSession() && mutationRequest.current(signal))
      error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (currentSession() && mutationRequest.current(signal)) busy.value = false;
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
// Another signed-in account never sees the previous account's listing.
watch(
  () => props.userRoot,
  () => {
    reset();
    void load("viking://");
  },
);
onBeforeUnmount(() => {
  active = false;
  stopSessionWatch();
  reset();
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
      <v-spacer />
      <v-btn
        variant="text"
        prepend-icon="mdi-refresh"
        :disabled="busy"
        @click="load()"
        >{{ t("refresh") }}</v-btn
      >
    </div>
    <form
      class="d-flex ga-2 mb-3"
      @submit.prevent="load(memoryPathUri(path.trim(), roots) || 'viking://')"
    >
      <v-text-field
        v-model="path"
        :label="t('files.path')"
        variant="outlined"
        density="compact"
        hide-details
      />
      <v-btn type="submit" variant="tonal" :disabled="loading">{{
        t("files.go")
      }}</v-btn>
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
      :class="alertClass"
      role="alert"
      closable
      @click:close="error = ''"
      >{{ error }}</v-alert
    >
    <v-alert
      v-if="notice"
      type="success"
      variant="tonal"
      :class="alertClass"
      role="status"
      closable
      @click:close="notice = ''"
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
        rounded="control"
        :key="item.uri"
        :title="
          roots.some(([root]) => root === item.uri) ? show(item.uri) : item.name
        "
        :subtitle="show(item.uri)"
        :prepend-icon="
          item.is_dir ? 'mdi-folder-outline' : 'mdi-file-document-outline'
        "
        :disabled="busy"
        @click="openFile(item)"
      >
        <template v-if="!roots.some(([root]) => root === item.uri)" #append>
          <v-btn
            :aria-label="t('files.delete', { name: item.name })"
            icon="mdi-delete-outline"
            variant="text"
            density="comfortable"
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
/* Tonal alerts use the status color for text, which fails contrast on light
   surfaces. Keep the tinted background (it follows the root color) and give the
   text and icons on-surface colors. */
.memory-alert--light :deep(.v-alert__content) {
  color: rgba(var(--v-theme-on-surface), 0.87);
}
.memory-alert--light :deep(.v-alert__prepend),
.memory-alert--light :deep(.v-alert__close) {
  color: rgba(var(--v-theme-on-surface), 0.7);
}
.memory-file-list :deep(.v-list-item) {
  border: 1px solid rgba(var(--v-border-color), var(--v-border-opacity));
  margin-bottom: 8px;
}
.memory-file-list :deep(.v-list-item-subtitle) {
  overflow-wrap: anywhere;
  white-space: normal;
}
</style>
