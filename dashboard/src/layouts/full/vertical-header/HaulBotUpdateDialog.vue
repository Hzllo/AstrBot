<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from "vue";
import DOMPurify from "dompurify";
import MarkdownIt from "markdown-it-ts";
import { checkBrowserRelease, type HaulBotRelease } from "@/api/haulbotReleases";
import { useI18n, useModuleI18n } from "@/i18n/composables";
import { useCommonStore } from "@/stores/common";

const props = defineProps<{ modelValue: boolean; desktop: boolean }>();
const emit = defineEmits<{ "update:modelValue": [open: boolean] }>();
const { t } = useI18n();
const { tm } = useModuleI18n("core/header/updateDialog");
const common = useCommonStore();
const result = ref<HaulBotRelease>();
const current = computed(() => result.value?.currentVersion || common.astrbotVersion);
const checking = ref(false);
const downloading = ref(false);
const progress = ref(0);
const savedPath = ref("");
const error = ref("");
const markdown = new MarkdownIt({ html: false }).disable("image");
const notes = computed(() => {
  const text = result.value?.notes?.trim();
  if (!text) return "";
  return DOMPurify.sanitize(markdown.render(text), {
    ALLOWED_TAGS: ["h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "ul", "ol", "li", "strong", "em", "code", "pre", "blockquote"],
    ALLOWED_ATTR: [],
  });
});

let controller: AbortController | undefined;
onUnmounted(() => controller?.abort());

async function check() {
  if (checking.value || downloading.value) return;
  checking.value = true;
  result.value = undefined;
  error.value = "";
  controller = new AbortController();
  const timeout = setTimeout(() => controller?.abort(), 15000);
  try {
    const update = props.desktop
      ? await window.astrbotAppUpdater?.checkForAppUpdate()
      : await checkBrowserRelease(await common.fetchAstrBotVersion(), controller.signal);
    if (update?.ok) result.value = update;
    else if (update?.reason === "testBuild" || update?.reason === "rateLimited") error.value = update.reason;
    else error.value = "checkFailed";
  } catch {
    error.value = "checkFailed";
  } finally {
    clearTimeout(timeout);
    controller = undefined;
    checking.value = false;
  }
}

watch(() => props.modelValue, (open) => {
  if (!open) {
    savedPath.value = "";
    error.value = "";
  } else if (!savedPath.value && !error.value) {
    void check();
  }
});

async function download() {
  const version = result.value?.latestVersion;
  if (!version || !result.value?.installerName || downloading.value || !props.desktop) return;
  downloading.value = true;
  progress.value = 0;
  error.value = "";
  try {
    const saved = await window.astrbotAppUpdater?.downloadAppUpdate(version, (percent) => {
      progress.value = percent;
    });
    if (saved?.ok && saved.path) savedPath.value = saved.path;
    else if (saved?.reason && ["checksum", "exists", "saveFailed", "rateLimited"].includes(saved.reason)) {
      error.value = saved.reason;
    } else error.value = "downloadFailed";
  } catch {
    error.value = "downloadFailed";
  } finally {
    downloading.value = false;
  }
}
</script>

<template>
  <v-dialog
    :model-value="modelValue"
    :aria-label="tm('title')"
    max-width="560"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <v-card>
      <v-card-title class="text-h3 pa-4 pb-0 pl-6">{{ tm("title") }}</v-card-title>
      <v-card-text class="pt-4 pb-2">
        <div class="d-flex align-center flex-wrap ga-2 mb-3">
          <span v-if="current" class="text-body-2 text-medium-emphasis">
            {{ tm("current", { version: current }) }}
          </span>
          <v-chip v-if="result?.latestVersion" color="primary" size="small">
            {{ tm("latest", { version: result.latestVersion }) }}
          </v-chip>
        </div>
        <div aria-live="polite">
          <div v-if="checking" class="d-flex align-center ga-2">
            <v-progress-circular indeterminate size="18" width="2" color="primary" />
            {{ tm("checking") }}
          </div>
          <v-alert v-else-if="error" :type="error === 'testBuild' ? 'info' : 'warning'" variant="tonal">
            <span class="text-high-emphasis">{{ tm(error) }}</span>
          </v-alert>
          <v-alert v-else-if="savedPath" type="success" variant="tonal">
            <div class="text-high-emphasis">
              {{ tm("verified") }}
              <div class="text-body-2 text-break my-2">{{ savedPath }}</div>
              {{ tm("install") }}
            </div>
          </v-alert>
          <div v-else-if="downloading">
            {{ tm("downloading") }} {{ progress }}%
            <v-progress-linear
              class="my-2" color="primary" rounded
              :aria-label="tm('downloading')" :model-value="progress" :indeterminate="!progress"
            />
          </div>
          <p v-else-if="!result?.latestVersion">{{ tm("unpublished") }}</p>
          <p v-else-if="!result.hasUpdate">{{ tm("upToDate") }}</p>
          <p v-else-if="!desktop && result.downloads?.length">{{ tm("browser") }}</p>
          <p v-else-if="!result.installerName">{{ tm("noInstaller") }}</p>
          <template v-else>
            <p>{{ tm("available") }}</p>
            <p class="text-body-2 text-medium-emphasis text-break mt-1">{{ result.installerName }}</p>
          </template>
        </div>
        <section v-if="notes && !savedPath" class="release-notes mt-4" tabindex="0" :aria-label="tm('notes')">
          <div v-html="notes" />
        </section>
      </v-card-text>
      <v-card-actions class="px-6 py-4 flex-wrap ga-2">
        <v-spacer />
        <v-btn variant="text" @click="emit('update:modelValue', false)">
          {{ t("core.common.close") }}
        </v-btn>
        <v-btn v-if="error && error !== 'testBuild'" variant="tonal" color="primary" @click="check">
          {{ tm("retry") }}
        </v-btn>
        <v-btn
          v-else-if="desktop && result?.installerName && !savedPath && !downloading"
          variant="tonal" color="primary" @click="download"
        >
          {{ tm("download") }}
        </v-btn>
        <template v-else-if="!desktop">
          <v-btn
            v-for="file in result?.downloads" :key="file.platform"
            :href="file.url" download rel="noreferrer" variant="tonal" color="primary" class="text-none"
            prepend-icon="mdi-download" :aria-label="tm('download') + ' ' + file.platform"
          >
            {{ file.platform }}
          </v-btn>
        </template>
      </v-card-actions>
    </v-card>
  </v-dialog>
</template>

<style scoped>
.release-notes {
  max-height: min(38dvh, 22rem);
  overflow: auto;
  overflow-wrap: anywhere;
  overscroll-behavior: contain;
  padding: 1rem;
  border-radius: 12px;
  background: rgba(var(--v-theme-on-surface), 0.04);
}
.release-notes :deep(:is(h1, h2, h3, h4, h5, h6)) {
  margin-block: 0.75rem 0.35rem;
  font-size: 1rem;
}
.release-notes :deep(:first-child) { margin-top: 0; }
.release-notes :deep(:is(ul, ol)) { padding-inline-start: 1.25rem; }
.release-notes :deep(li + li) { margin-top: 0.4rem; }
.release-notes :deep(pre) { white-space: pre-wrap; }
</style>
