<script setup>
import ExtensionCard from "@/components/shared/ExtensionCard.vue";
import { normalizeTextInput } from "@/utils/inputValue";
import {
  readPinnedExtensions,
  writePinnedExtensions,
} from "./extensionPreferenceStorage.mjs";
import { computed, ref, watch } from "vue";

const props = defineProps({
  state: {
    type: Object,
    required: true,
  },
});
const showPluginMarket = import.meta.env.VITE_HAULBOT_SHOW_PLUGIN_MARKET === "1";

const {
  commonStore,
  t,
  tm,
  router,
  route,
  getSelectedGitHubProxy,
  conflictDialog,
  checkAndPromptConflicts,
  handleConflictConfirm,
  fileInput,
  activeTab,
  validTabs,
  isValidTab,
  getLocationHash,
  extractTabFromHash,
  syncTabFromHash,
  snack_message,
  snack_show,
  snack_success,
  configDialog,
  extension_config,
  pluginMarketData,
  curr_namespace,
  updatingAll,
  readmeDialog,
  updateAllConfirmDialog,
  changelogDialog,
  pluginSearch,
  currentPage,
  dangerConfirmDialog,
  selectedDangerPlugin,
  selectedMarketInstallPlugin,
  showUninstallDialog,
  uninstallTarget,
  showSourceDialog,
  showSourceManagerDialog,
  sourceName,
  sourceUrl,
  customSources,
  selectedSource,
  showRemoveSourceDialog,
  sourceToRemove,
  editingSource,
  originalSourceUrl,
  sourceBindingDialog,
  selectedSourceBindingCandidate,
  extension_url,
  dialog,
  upload_file,
  uploadTab,
  showPluginFullName,
  marketSearch,
  debouncedMarketSearch,
  refreshingMarket,
  sortBy,
  sortOrder,
  randomPluginNames,
  normalizeStr,
  toPinyinText,
  toInitials,
  filteredExtensions,
  filteredPlugins,
  filteredMarketPlugins,
  sortedPlugins,
  RANDOM_PLUGINS_COUNT,
  randomPlugins,
  shufflePlugins,
  refreshRandomPlugins,
  displayItemsPerPage,
  totalPages,
  paginatedPlugins,
  updatableExtensions,
  toast,
  getExtensions,
  reloadFailedPlugin,
  checkUpdate,
  uninstallExtension,
  handleUninstallConfirm,
  updateExtension,
  showUpdateAllConfirm,
  pluginOn,
  pluginOff,
  openExtensionConfig,
  updateConfig,
  showPluginInfo,
  reloadPlugin,
  viewReadme,
  viewChangelog,
  openInstallDialog,
  handleInstallPlugin,
  confirmDangerInstall,
  cancelDangerInstall,
  loadCustomSources,
  saveCustomSources,
  addCustomSource,
  openSourceManagerDialog,
  selectPluginSource,
  editCustomSource,
  removeCustomSource,
  confirmRemoveSource,
  saveCustomSource,
  openPluginSourceBindingDialog,
  closePluginSourceBindingDialog,
  confirmPluginSourceBinding,
  trimExtensionName,
  checkAlreadyInstalled,
  newExtension,
  normalizePlatformList,
  getPlatformDisplayList,
  resolveSelectedInstallPlugin,
  selectedInstallPlugin,
  refreshPluginMarket,
  handleLocaleChange,
  searchDebounceTimer,
} = props.state;

const openPluginDetail = (extension) => {
  if (!extension?.name || extension.failed) return;
  router.push({
    name: "ExtensionDetails",
    params: { pluginId: extension.name },
  });
};

const openPluginView = (extension) => {
  const pages = extension?.pages;
  if (!Array.isArray(pages) || pages.length === 0 || !extension?.name) return;
  router.push({
    name: "PluginView",
    params: {
      pluginName: extension.name,
      pageName: pages[0],
    },
  });
};

const pinnedExtensionNames = ref(readPinnedExtensions());
const failedPlugins = computed(() =>
  filteredExtensions.value.filter((extension) => extension.failed),
);

const pinnedExtensionOrder = computed(() => {
  const order = new Map();
  pinnedExtensionNames.value.forEach((name, index) => {
    order.set(name, index);
  });
  return order;
});

const sortedInstalledPlugins = computed(() => {
  const order = pinnedExtensionOrder.value;

  // Plugins with an available update lead the grid, then the user's pins.
  return [...filteredPlugins.value].sort((a, b) => {
    const updateDiff = Number(!a?.has_update) - Number(!b?.has_update);
    if (updateDiff !== 0) {
      return updateDiff;
    }

    const aIndex = order.has(a?.name)
      ? order.get(a.name)
      : Number.POSITIVE_INFINITY;
    const bIndex = order.has(b?.name)
      ? order.get(b.name)
      : Number.POSITIVE_INFINITY;

    return aIndex === bIndex ? 0 : aIndex - bIndex;
  });
});

watch(
  pinnedExtensionNames,
  (names) => {
    writePinnedExtensions(names);
  },
  { deep: true },
);

const isPinnedExtension = (extension) => {
  const name = extension?.name;
  return !!name && pinnedExtensionOrder.value.has(name);
};

const togglePinnedExtension = (extension) => {
  const name = extension?.name;
  if (!name) return;

  const next = pinnedExtensionNames.value.filter((item) => item !== name);
  if (next.length === pinnedExtensionNames.value.length) {
    next.unshift(name);
  }
  pinnedExtensionNames.value = next;
};
</script>

<template>
  <v-tab-item v-show="activeTab === 'installed'">
    <div class="dashboard-tools mb-4">
      <v-tabs model-value="installed">
        <v-tab
          value="installed"
          :to="{ name: 'Extensions' }"
          :ripple="false"
        >
          {{ tm("titles.installedAstrBotPlugins") }}
        </v-tab>
        <v-tab
          v-if="showPluginMarket"
          value="market"
          :to="{ name: 'ExtensionMarketplace' }"
          :ripple="false"
        >
          {{ tm("tabs.market") }}
        </v-tab>
      </v-tabs>
      <v-text-field
        :model-value="pluginSearch"
        @update:model-value="pluginSearch = normalizeTextInput($event)"
        density="compact"
        :label="tm('search.placeholder')"
        prepend-inner-icon="mdi-magnify"
        clearable
        variant="outlined"
        hide-details
        single-line
        class="dashboard-search ml-auto"
      />
      <v-btn
        prepend-icon="mdi-update"
        variant="tonal"
        :loading="updatingAll"
        @click="showUpdateAllConfirm"
      >
        {{ tm("buttons.updateAll") }}
      </v-btn>
      <v-btn color="primary" prepend-icon="mdi-plus" variant="flat" @click="openInstallDialog">
        {{ tm("market.installPlugin") }}
      </v-btn>
    </div>

    <v-card
      v-if="failedPlugins.length > 0"
      class="mb-4"
      variant="tonal"
      color="warning"
    >
      <v-card-title class="d-flex align-center">
        <v-icon color="warning" class="mr-2">mdi-alert-circle</v-icon>
        {{ tm("failedPlugins.title", { count: failedPlugins.length }) }}
      </v-card-title>
      <v-card-text class="pt-0">
        <div class="text-body-2 mb-3">
          {{ tm("failedPlugins.hint") }}
        </div>
        <v-table density="compact">
          <thead>
            <tr>
              <th>{{ tm("failedPlugins.columns.plugin") }}</th>
              <th>{{ tm("failedPlugins.columns.error") }}</th>
              <th class="text-right">{{ tm("buttons.actions") }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="plugin in failedPlugins" :key="plugin.root_dir_name">
              <td>
                <div class="font-weight-medium">
                  {{ plugin.display_name || plugin.name }}
                </div>
                <div class="text-caption text-medium-emphasis">
                  {{ plugin.root_dir_name }}
                </div>
              </td>
              <td style="max-width: 520px">
                <div
                  class="text-caption text-medium-emphasis"
                  style="
                    display: -webkit-box;
                    -webkit-line-clamp: 2;
                    line-clamp: 2;
                    -webkit-box-orient: vertical;
                    overflow: hidden;
                  "
                >
                  {{ plugin.error || tm("status.unknown") }}
                </div>
              </td>
              <td class="text-right">
                <v-btn
                  v-if="plugin.has_update"
                  size="small"
                  variant="tonal"
                  color="primary"
                  class="mr-2"
                  prepend-icon="mdi-update"
                  @click="updateExtension(plugin.name, { failedDirName: plugin.root_dir_name })"
                >
                  {{ tm("buttons.update") }}
                </v-btn>
                <v-btn
                  size="small"
                  variant="tonal"
                  color="primary"
                  class="mr-2"
                  prepend-icon="mdi-refresh"
                  @click="reloadFailedPlugin(plugin.root_dir_name)"
                >
                  {{ tm("buttons.reload") }}
                </v-btn>
                <v-btn
                  size="small"
                  variant="tonal"
                  color="error"
                  prepend-icon="mdi-delete"
                  :disabled="plugin.reserved"
                  @click="uninstallExtension(plugin.name, false, plugin.root_dir_name)"
                >
                  {{ tm("buttons.uninstall") }}
                </v-btn>
              </td>
            </tr>
          </tbody>
        </v-table>
      </v-card-text>
    </v-card>

    <v-fade-transition hide-on-leave>
      <div>
        <v-row v-if="sortedInstalledPlugins.length === 0" class="text-center">
          <v-col cols="12" class="pa-2">
            <v-icon size="64" color="info" class="mb-4"
              >mdi-puzzle-outline</v-icon
            >
            <div class="text-h5 mb-2">{{ tm("empty.noPlugins") }}</div>
            <div class="text-body-1 mb-4">
              {{ tm("empty.noPluginsDesc") }}
            </div>
          </v-col>
        </v-row>

        <v-row>
          <v-col
            cols="12"
            md="6"
            lg="4"
            v-for="extension in sortedInstalledPlugins"
            :key="extension.failed ? `failed:${extension.root_dir_name}` : extension.name"
            class="pb-2"
          >
            <ExtensionCard
              :extension="extension"
              :is-pinned="isPinnedExtension(extension)"
              @click="openPluginDetail(extension)"
              @toggle-pin="togglePinnedExtension(extension)"
              @configure="openExtensionConfig(extension.name)"
              @uninstall="
                (ext, options) => uninstallExtension(ext.name, options, ext.failed ? ext.root_dir_name : null)
              "
              @update="
                updateExtension(extension.name, {
                  failedDirName: extension.failed ? extension.root_dir_name : null,
                })
              "
              @reload="
                extension.failed
                  ? reloadFailedPlugin(extension.root_dir_name)
                  : reloadPlugin(extension.name)
              "
              @toggle-activation="
                extension.activated ? pluginOff(extension) : pluginOn(extension)
              "
              @view-handlers="showPluginInfo(extension)"
              @view-readme="viewReadme(extension)"
              @view-changelog="viewChangelog(extension)"
              @open-view="openPluginView(extension)"
              @change-source="openPluginSourceBindingDialog(extension)"
            >
            </ExtensionCard>
          </v-col>
        </v-row>
      </div>
    </v-fade-transition>

    <v-dialog v-model="sourceBindingDialog.show" max-width="680">
      <v-card>
        <v-card-title class="text-h3 pa-4 pb-0 pl-6 d-flex align-center">
          {{
            sourceBindingDialog.pendingUpdate
              ? tm("dialogs.sourceBinding.selectTitle")
              : tm("dialogs.sourceBinding.title")
          }}
        </v-card-title>
        <v-card-text>
          <div
            v-if="sourceBindingDialog.extension"
            class="text-body-2 text-medium-emphasis mb-3"
          >
            {{
              sourceBindingDialog.extension.display_name ||
              sourceBindingDialog.extension.name
            }}
          </div>

          <v-progress-linear
            v-if="sourceBindingDialog.loading"
            color="primary"
            indeterminate
          />

          <v-alert
            v-else-if="sourceBindingDialog.candidates.length === 0"
            type="info"
            variant="tonal"
            density="comfortable"
          >
            {{ tm("dialogs.sourceBinding.noCandidates") }}
          </v-alert>

          <v-radio-group
            v-else
            v-model="sourceBindingDialog.selectedKey"
            hide-details
          >
            <v-radio
              v-for="candidate in sourceBindingDialog.candidates"
              :key="candidate.key"
              :value="candidate.key"
              color="primary"
            >
              <template #label>
                <div class="py-2">
                  <div class="font-weight-medium">
                    {{ candidate.registry_name }}
                  </div>
                </div>
              </template>
            </v-radio>
          </v-radio-group>
          <div
            v-if="selectedSourceBindingCandidate"
            class="text-caption text-medium-emphasis mt-2"
          >
            <div>
              {{ tm("dialogs.sourceBinding.installDestination") }}:
              {{
                selectedSourceBindingCandidate.download_url ||
                selectedSourceBindingCandidate.repo
              }}
            </div>
            <div class="d-flex align-center" style="gap: 4px">
              <span>{{ tm("table.headers.version") }}:</span>
              <span
                v-if="
                  selectedSourceBindingCandidate.validation_status === 'loading'
                "
                class="d-inline-flex align-center"
                style="height: 16px"
              >
                <v-progress-circular
                  indeterminate
                  size="14"
                  width="1"
                  color="primary"
                />
              </span>
              <span v-else>
                {{
                  selectedSourceBindingCandidate.version ||
                  tm("status.unknown")
                }}
              </span>
            </div>
          </div>
          <v-alert
            v-if="
              selectedSourceBindingCandidate?.validation_status === 'error'
            "
            type="error"
            variant="tonal"
            density="compact"
            class="mt-3"
          >
            {{ selectedSourceBindingCandidate.validation_message }}
          </v-alert>
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="closePluginSourceBindingDialog">
            {{ tm("buttons.cancel") }}
          </v-btn>
          <v-btn
            color="primary"
            variant="tonal"
            :loading="sourceBindingDialog.saving"
            :disabled="
              sourceBindingDialog.loading ||
              sourceBindingDialog.candidates.length === 0 ||
              !sourceBindingDialog.selectedKey ||
              (selectedSourceBindingCandidate?.install_method === 'repository' &&
                selectedSourceBindingCandidate?.validation_status !== 'valid')
            "
            @click="confirmPluginSourceBinding"
          >
            {{
              sourceBindingDialog.pendingUpdate
                ? tm("dialogs.sourceBinding.confirmAndContinue")
                : tm("dialogs.sourceBinding.confirm")
            }}
          </v-btn>
        </v-card-actions>
      </v-card>
    </v-dialog>
  </v-tab-item>
</template>
