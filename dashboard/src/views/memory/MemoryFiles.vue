<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  ArrowRight, ArrowUp, Brain, ChevronRight, FileText, Folder, FolderOpen,
  PencilLine, Search, Trash2, Users,
} from "@lucide/vue";
import { onBeforeRouteLeave } from "vue-router";
import { useTheme } from "vuetify";
import { getAuthSession, onAuthSessionChange } from "@/api/http";
import { memoryApi, type MemoryFile } from "@/api/v1";
import { useModuleI18n } from "@/i18n/composables";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import {
  type FileTab,
  appendMemoryPage,
  canDeleteMemoryFile,
  directoryTab,
  memoryDirectories,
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
const props = defineProps<{ userRoot?: string | null; tab: FileTab }>();
const emit = defineEmits<{ navigate: [tab: Exclude<FileTab, "search">] }>();
const searching = computed(() => props.tab === "search");
const root = computed(() =>
  props.tab === "search" ? "" : memoryDirectories(props.userRoot)[props.tab],
);
const roots = computed(() => memoryRoots(props.userRoot, t));
const show = (uri: string) => displayMemoryPath(uri, roots.value);
const uri = ref(root.value);
const path = ref(show(uri.value));
const query = ref("");
const lastQuery = ref("");
const enteringPath = ref(false);
const crumbs = computed(() => {
  const parts = show(uri.value).split("/");
  return parts.map((label, index) => ({
    label,
    target: memoryPathUri(parts.slice(0, index + 1).join("/"), roots.value),
  }));
});
const parent = computed(() => crumbs.value[crumbs.value.length - 2]?.target);
const locationIcons = { memories: Brain, resources: Folder, shared: Users };

function fileSize(item: MemoryFile) {
  if (item.is_dir || item.size == null) return "—";
  let size = item.size;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit++;
  }
  return Math.round(size * 10) / 10 + " " + units[unit];
}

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
  uri.value = root.value;
  lastQuery.value = "";
  path.value = show(uri.value);
  hasMore.value = enteringPath.value = false;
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
  if (search ? !lastQuery.value : !target) return;
  const nextOffset = append ? offset + 50 : 0;
  const signal = listRequest.start();
  loading.value = true;
  error.value = "";
  notice.value = "";
  try {
    const data = search
      ? {
          items: memoryData(await memoryApi.search(lastQuery.value, signal, session)).items,
          uri: undefined,
          has_more: false,
        }
      : memoryData(await memoryApi.files(target, signal, nextOffset, session));
    if (!listRequest.current(signal)) return;
    items.value = append
      ? appendMemoryPage(items.value, data.items)
      : data.items;
    hasMore.value = data.has_more;
    offset = nextOffset;
    if (data.uri) {
      uri.value = data.uri;
      path.value = show(uri.value);
      enteringPath.value = false;
      const tab = directoryTab(uri.value, props.userRoot);
      if (tab && tab !== props.tab) emit("navigate", tab);
    }
  } catch (err) {
    if (listRequest.current(signal)) {
      if (!append && (search || uri.value === target)) {
        items.value = [];
        hasMore.value = false;
      }
      error.value = memoryError(err, t("requestFailed"));
    }
  } finally {
    if (listRequest.current(signal)) loading.value = false;
  }
}
async function openFile(item: MemoryFile) {
  if (!currentSession()) return;
  if (item.is_dir) return load(item.uri);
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
    await refresh();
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
    !canDeleteMemoryFile(props.tab, item.uri, props.userRoot)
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
    if (currentSession() && mutationRequest.current(signal)) await refresh();
  } catch (err) {
    if (currentSession() && mutationRequest.current(signal))
      error.value = memoryError(err, t("requestFailed"));
  } finally {
    if (currentSession() && mutationRequest.current(signal)) busy.value = false;
  }
}
function goToPath() {
  return load(memoryPathUri(path.value.trim(), roots.value));
}
function clearSearch() {
  listRequest.cancel();
  query.value = lastQuery.value = error.value = notice.value = "";
  items.value = [];
  loading.value = hasMore.value = false;
}
function search() {
  lastQuery.value = query.value.trim();
  if (!lastQuery.value) return clearSearch();
  return refresh();
}
function refresh() {
  return load(uri.value, searching.value);
}
function openTab() {
  listRequest.cancel();
  items.value = [];
  hasMore.value = enteringPath.value = loading.value = false;
  error.value = notice.value = "";
  uri.value = root.value;
  path.value = show(uri.value);
  if (searching.value) query.value = lastQuery.value;
  return refresh();
}
defineExpose({ newFile, refresh, busy });

onBeforeRouteLeave(
  async () =>
    !dirty.value || (await askForConfirmation(t("files.discard"), confirm)),
);
onMounted(openTab);
watch(() => props.tab, (tab) => {
  // A successful path jump already loaded the target directory before changing tabs.
  if (tab !== directoryTab(uri.value, props.userRoot)) void openTab();
});
// Another signed-in account never sees the previous account's listing.
watch(
  () => props.userRoot,
  () => {
    reset();
    void openTab();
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
    <div class="dashboard-card memory-files">
      <form v-if="searching" class="file-toolbar pa-5" @submit.prevent="search">
        <v-text-field
          :model-value="query"
          :placeholder="t('files.search')"
          :aria-label="t('files.search')"
          variant="outlined"
          density="compact"
          hide-details
          clearable
          autofocus
          @update:model-value="query = $event ?? ''"
          @click:clear="clearSearch"
        >
          <template #prepend-inner><Search :size="18" /></template>
        </v-text-field>
        <v-btn type="submit" color="primary" variant="flat" height="40"
          :disabled="!query.trim() || busy" :loading="loading">
          <Search :size="17" class="mr-2" />{{ t("files.searchButton") }}
        </v-btn>
      </form>
      <form v-else-if="enteringPath" class="file-toolbar" @submit.prevent="goToPath"
        @keydown.esc.prevent="enteringPath = false">
        <FolderOpen :size="18" aria-hidden="true" />
        <v-text-field
          v-model="path"
          :aria-label="t('files.path')"
          variant="outlined"
          density="compact"
          hide-details
          autofocus
        />
        <v-btn type="submit" variant="flat" color="primary"
          :disabled="!path.trim() || busy" :loading="loading">
          <ArrowRight :size="16" class="mr-1" />{{ t("files.go") }}
        </v-btn>
        <v-btn variant="tonal" @click="enteringPath = false">{{ t("cancel") }}</v-btn>
      </form>
      <nav v-else class="file-toolbar" :aria-label="t('files.path')">
        <v-btn v-if="parent" variant="tonal" :disabled="busy" @click="load(parent)">
          <ArrowUp :size="15" class="mr-1" />{{ t("files.up") }}
        </v-btn>
        <div class="file-crumbs">
          <component v-if="!parent && tab !== 'search'" :is="locationIcons[tab]"
            :size="18" class="text-primary" aria-hidden="true" />
          <template v-for="(crumb, index) in crumbs" :key="crumb.target">
            <ChevronRight v-if="index" :size="15" aria-hidden="true" />
            <button v-if="index < crumbs.length - 1" type="button"
              :disabled="busy" @click="load(crumb.target)">{{ crumb.label }}</button>
            <strong v-else aria-current="page">{{ crumb.label }}</strong>
          </template>
        </div>
        <v-btn variant="text" :disabled="busy" @click="path = show(uri); enteringPath = true">
          <PencilLine :size="15" class="mr-1" />{{ t("files.enterPath") }}
        </v-btn>
      </nav>
      <v-progress-linear v-if="loading" indeterminate color="primary" :aria-label="t('loading')" />
      <div v-if="!loading && !items.length && !error" class="dashboard-empty pa-8 text-center">
        {{ !searching ? t("files.empty") : lastQuery ? t("files.noResults") : t("files.searchHint") }}
      </div>
      <v-table v-if="items.length" class="file-table" :class="{ 'file-table--search': searching }">
        <thead>
          <tr>
            <th scope="col">
              {{ t(searching ? "files.fileName" : "files.name") }}
              <span v-if="searching" class="ml-2 dashboard-card-note" role="status">
                {{ t("files.resultCount", { count: items.length }) }}
              </span>
            </th>
            <th v-if="searching" scope="col">{{ t("files.location") }}</th>
            <template v-else>
              <th scope="col">{{ t("files.type") }}</th>
              <th scope="col">{{ t("files.size") }}</th>
            </template>
            <th scope="col" class="text-center">{{ t("files.actions") }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in items" :key="item.uri" @click="!busy && openFile(item)">
            <td>
              <span class="file-label">
                <Folder v-if="item.is_dir" :size="25" fill="currentColor" aria-hidden="true" />
                <FileText v-else :size="24" aria-hidden="true" />
                {{ roots.some(([root]) => root === item.uri) ? show(item.uri) : item.name }}
              </span>
            </td>
            <td v-if="searching">
              <span class="file-location">
                <component :is="locationIcons[directoryTab(item.uri, userRoot) ?? 'resources']"
                  :size="16" aria-hidden="true" />
                {{ show(item.uri.slice(0, item.uri.lastIndexOf("/"))).split("/").join(" / ") }}
              </span>
            </td>
            <template v-else>
              <td>{{ t(item.is_dir ? "files.folder" : /\.md$/i.test(item.name) ? "files.markdown" : "files.file") }}</td>
              <td>{{ fileSize(item) }}</td>
            </template>
            <td>
              <div class="dashboard-tools justify-center flex-nowrap">
                <v-btn size="small" color="primary" variant="tonal" :disabled="busy"
                  @click.stop="openFile(item)">
                  <FolderOpen v-if="item.is_dir" :size="15" class="mr-1" />
                  <FileText v-else :size="15" class="mr-1" />
                  {{ t("files.go") }}
                </v-btn>
                <v-btn
                  v-if="canDeleteMemoryFile(tab, item.uri, userRoot)"
                  :aria-label="t('files.delete', { name: item.name })"
                  size="small"
                  color="error"
                  variant="tonal"
                  :disabled="busy"
                  @click.stop="remove(item)"
                >
                  <Trash2 :size="15" class="mr-1" />{{ t("files.remove") }}
                </v-btn>
              </div>
            </td>
          </tr>
        </tbody>
      </v-table>
      <div v-if="hasMore && !searching" class="text-center pa-4">
        <v-btn variant="tonal" :loading="loading" :disabled="busy" @click="load(uri, false, true)">
          {{ t("loadMore") }}
        </v-btn>
      </div>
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
.memory-files {
  overflow: hidden;
}

.file-toolbar, .file-crumbs, .file-label, .file-location {
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--haulbot-sub);
  font-size: 14px;
  overflow-wrap: anywhere;
}

.file-toolbar {
  padding: 14px 20px;
}

.file-toolbar :deep(.v-input) {
  min-width: 0;
}

.file-crumbs {
  flex: 1;
  flex-wrap: wrap;
  gap: 8px;
}

.v-btn + .file-crumbs {
  border-inline-start: 1px solid var(--haulbot-line);
  padding-inline-start: 18px;
}

.file-crumbs button, .file-location {
  color: var(--haulbot-link);
}

.file-crumbs button:hover {
  text-decoration: underline;
}

.file-label, .file-crumbs strong {
  color: var(--haulbot-ink);
  font-weight: 600;
}

.file-label svg, .file-location svg {
  color: var(--haulbot-link);
  flex: none;
}

.file-table {
  --v-table-header-height: 40px;
  --v-table-row-height: 62px;
}

.file-table--search {
  --v-table-row-height: 70px;
}

.file-table :deep(table) {
  min-width: 640px;
}

.file-table--search :deep(table) { min-width: 480px; }
.file-table th:first-child { width: 45%; }
.file-table--search th:first-child { width: 35%; }
.file-table tr > :last-child {
  width: 1%;
  white-space: nowrap;
  padding-inline: 20px;
}

.file-table tr > :first-child {
  padding-inline-start: 24px;
}

.file-table tbody tr {
  cursor: pointer;
  color: var(--haulbot-sub);
}

.file-table tbody tr:hover {
  background: var(--haulbot-subtle);
}

@media (max-width: 700px) {
  .file-toolbar {
    padding: 12px;
    gap: 6px;
    flex-wrap: wrap;
  }
  .v-btn + .file-crumbs {
    order: 1;
    flex-basis: 100%;
    border: 0;
    padding: 4px;
  }
  .file-toolbar .v-btn:last-child { margin-inline-start: auto; }
}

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
</style>
