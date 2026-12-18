<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import { useTheme } from "vuetify";
import { memoryApi, type MemoryFile, type MemoryTeamEntry } from "@/api/v1";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { useAuthStore } from "@/stores/auth";
import { askForConfirmation, useConfirmDialog } from "@/utils/confirmDialog";
import {
  appendMemoryPage,
  canWithdrawTeamEntry,
  displayMemoryPath,
  memoryPathUri,
  memoryRoots,
  createMemoryRequest,
  isTeamMemory,
  memoryData,
  memoryAlertClass,
  memoryError,
  TEAM_MEMORY_ROOT,
  teamMemorySignIn,
  teamWithdrawFailure,
} from "./memoryState";

const { tm: t } = useModuleI18n("features/memory");
const { locale } = useI18n();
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
const teamSignIn = ref<"relogin" | "required">();
const canWithdraw = ref(false);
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
  teamSignIn.value = undefined;
  try {
    // The team root lists only compiler-published entries, read through data.
    const data =
      !search && target === TEAM_MEMORY_ROOT
        ? teamPage(
            memoryData(await memoryApi.teamEntries(signal, nextOffset)),
          )
        : memoryData(
            await (search
              ? memoryApi.search((query.value || "").trim(), signal)
              : memoryApi.files(target, signal, nextOffset)),
          );
    if (!listRequest.current(signal)) return;
    items.value = append
      ? appendMemoryPage(items.value, data.items)
      : data.items;
    canWithdraw.value = "can_withdraw" in data && data.can_withdraw === true;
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
      teamSignIn.value = teamMemorySignIn(err);
      if (teamSignIn.value) {
        // Stay on the team root so the sign-in prompt shows where it applies.
        uri.value = target;
        path.value = show(target);
      } else error.value = memoryError(err, t("requestFailed"));
    }
  } finally {
    if (listRequest.current(signal)) loading.value = false;
  }
}
function teamPage(page: {
  items: MemoryTeamEntry[];
  has_more: boolean;
  can_withdraw: boolean;
}): { items: MemoryFile[]; has_more: boolean; can_withdraw: boolean } {
  return {
    has_more: page.has_more,
    can_withdraw: page.can_withdraw === true,
    items: page.items.map((entry) => ({
      uri: entry.uri,
      name: entry.title,
      is_dir: false,
      source_person_count: entry.source_person_count,
      updated_at: entry.updated_at,
      entry_id: entry.entry_id,
      revision: entry.revision,
      state: entry.state,
    })),
  };
}
function subtitle(item: MemoryFile) {
  if (item.source_person_count === undefined) return show(item.uri);
  const date = item.updated_at ? new Date(item.updated_at) : undefined;
  return t("files.teamMeta", {
    count: item.source_person_count,
    date:
      date && !Number.isNaN(date.getTime())
        ? date.toLocaleString(locale.value, {
            year: "numeric",
            month: "2-digit",
            day: "2-digit",
            hour: "2-digit",
            minute: "2-digit",
          })
        : "-",
  });
}
async function openFile(item: MemoryFile) {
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
        uri: memoryPathUri(fileUri.value.trim(), roots.value),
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
async function withdraw(item: MemoryFile) {
  if (
    !canWithdrawTeamEntry(item, canWithdraw.value) ||
    !(await askForConfirmation(
      t("files.teamDeleteConfirm", { name: item.name }),
      confirm,
      {
        title: t("files.teamDeleteTitle"),
        confirmText: t("files.teamDeleteAction"),
        color: "error",
      },
    )) ||
    !active
  )
    return;
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    memoryData(
      await memoryApi.withdrawTeamEntry(item.entry_id!, item.revision!),
    );
    if (!active) return;
    items.value = items.value.filter((entry) => entry.uri !== item.uri);
    notice.value = t("files.teamDeleted");
  } catch (err) {
    if (!active) return;
    const signIn = teamMemorySignIn(err);
    const failure = teamWithdrawFailure(err);
    if (signIn) teamSignIn.value = signIn;
    else if (failure === "conflict") {
      // Reload so the administrator confirms against the current revision.
      await load();
      if (active) error.value = t("files.teamConflict");
    } else {
      if (failure === "gone")
        items.value = items.value.filter((entry) => entry.uri !== item.uri);
      error.value = memoryError(err, t("requestFailed"));
    }
  } finally {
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
// Another signed-in account never sees the previous account's listing.
watch(
  () => props.userRoot,
  () => void load("viking://"),
);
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
        :disabled="busy || isTeamMemory(uri)"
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
      v-if="teamSignIn"
      type="info"
      variant="tonal"
      :class="alertClass"
      role="status"
    >
      <div class="d-flex flex-wrap align-center ga-3">
        <span>{{
          teamSignIn === "relogin"
            ? t("files.teamRelogin")
            : t("files.teamTmsRequired")
        }}</span>
        <v-spacer />
        <v-btn
          v-if="teamSignIn === 'relogin'"
          variant="outlined"
          @click="useAuthStore().logout()"
          >{{ t("files.teamReloginAction") }}</v-btn
        >
      </div>
    </v-alert>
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
      v-if="!loading && !items.length && !error && !teamSignIn"
      variant="outlined"
      class="pa-8 text-center text-medium-emphasis"
    >
      {{ searching ? t("files.noResults") : t("files.empty") }}
    </v-card>
    <v-list v-else lines="two" class="memory-file-list" bg-color="transparent">
      <v-list-item
        v-for="item in items"
        :key="item.uri"
        :title="
          roots.some(([root]) => root === item.uri) ? show(item.uri) : item.name
        "
        :subtitle="subtitle(item)"
        :prepend-icon="
          item.is_dir ? 'mdi-folder-outline' : 'mdi-file-document-outline'
        "
        :disabled="busy"
        @click="openFile(item)"
      >
        <template
          v-if="
            !isTeamMemory(item.uri) || canWithdrawTeamEntry(item, canWithdraw)
          "
          #append
        >
          <v-btn
            :aria-label="t('files.delete', { name: item.name })"
            icon="mdi-delete-outline"
            variant="text"
            density="comfortable"
            :disabled="busy"
            @click.stop="isTeamMemory(item.uri) ? withdraw(item) : remove(item)"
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
            >{{
              isTeamMemory(memoryPathUri(fileUri, roots))
                ? t("files.teamReadOnly")
                : t("files.readOnly")
            }}</v-alert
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
  border-radius: 8px;
  margin-bottom: 8px;
}
.memory-file-list :deep(.v-list-item-subtitle) {
  overflow-wrap: anywhere;
  white-space: normal;
}
</style>
