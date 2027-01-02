<script setup>
import { computed } from "vue";
import { useModuleI18n } from "@/i18n/composables";
import PluginPlatformChip from "@/components/shared/PluginPlatformChip.vue";
import { usePluginI18n } from "@/utils/pluginI18n";

const { tm } = useModuleI18n("features/extension");
const { pluginShortDesc } = usePluginI18n();

const props = defineProps({
  plugin: {
    type: Object,
    required: true,
  },
  defaultPluginIcon: {
    type: String,
    required: true,
  },
  showPluginFullName: {
    type: Boolean,
    default: false,
  },
});

const emit = defineEmits(["install", "open"]);

const normalizePlatformList = (platforms) => {
  if (!Array.isArray(platforms)) return [];
  return platforms.filter((item) => typeof item === "string");
};

const platformDisplayList = computed(() =>
  normalizePlatformList(props.plugin?.support_platforms),
);

const cardDescription = computed(() =>
  pluginShortDesc(
    props.plugin,
    props.plugin?.short_desc || props.plugin?.desc || "",
  ),
);

const canInstallPlugin = computed(
  () => Boolean(props.plugin?.market_plugin_id) &&
    props.plugin?.astrbot_version_supported !== false,
);

const hasDownloadCount = computed(() => {
  return (
    props.plugin?.download_count !== undefined &&
    props.plugin?.download_count !== null
  );
});

const handleInstall = (plugin) => {
  if (!canInstallPlugin.value) return;
  emit("install", plugin);
};

const handleOpen = () => {
  emit("open", props.plugin);
};
</script>

<template>
  <v-card
    class="d-flex flex-column"
    variant="outlined"
    :ripple="false"
    @click="handleOpen"
  >
    <v-card-text class="plugin-card-content">
      <div class="plugin-cover">
        <img
          :src="plugin?.logo || defaultPluginIcon"
          :alt="plugin.name"
          class="plugin-cover__image"
          width="76"
          height="76"
        />
      </div>

      <div class="plugin-info">
        <div class="d-flex align-center plugin-title-row">
          <div class="dashboard-section-title text-truncate">
            {{
              plugin.display_name?.length
                ? plugin.display_name
                : showPluginFullName
                ? plugin.name
                : plugin.trimmedName
            }}
          </div>
          <v-chip
            v-if="plugin?.pinned"
            color="warning"
            size="x-small"
            label
            class="market-recommended-chip"
          >
            {{ tm("market.recommended") }}
          </v-chip>
          <v-chip
            v-if="plugin?.astrbot_version_supported === false"
            color="error"
            size="x-small"
            label
            class="market-unsupported-chip"
          >
            {{ tm("status.unsupported") }}
          </v-chip>
        </div>

        <div class="d-flex align-center plugin-meta">
          <v-icon
            icon="mdi-account"
            size="x-small"
            class="text-medium-emphasis"
          ></v-icon>
          <a
            v-if="plugin?.social_link"
            :href="plugin.social_link"
            target="_blank"
            @click.stop
            class="text-subtitle-2 text-truncate text-primary text-decoration-none"
          >
            {{ plugin.author }}
          </a>
          <span
            v-else
            class="text-subtitle-2 text-truncate text-primary text-decoration-none"
          >
            {{ plugin.author }}
          </span>
          <div
            v-if="plugin.stars !== undefined"
            class="d-flex align-center text-subtitle-2 ml-2 market-stat"
          >
            <v-icon
              icon="mdi-star"
              size="x-small"
              style="margin-right: 2px"
            ></v-icon>
            <span>{{ plugin.stars }}</span>
          </div>
          <div
            v-if="hasDownloadCount"
            class="d-flex align-center text-subtitle-2 ml-2 market-stat"
          >
            <v-icon
              icon="mdi-download"
              size="x-small"
              style="margin-right: 2px"
            ></v-icon>
            <span>{{ plugin.download_count }}</span>
          </div>
        </div>

        <div class="text-caption plugin-description">
          {{ cardDescription }}
        </div>
      </div>
    </v-card-text>

    <v-card-actions
      class="dashboard-tools px-3 pb-3 pt-0"
      @click.stop
    >
      <div v-if="platformDisplayList.length" class="plugin-badges">
        <PluginPlatformChip
          :platforms="plugin.support_platforms"
          size="x-small"
          :chip-style="{ height: '20px' }"
        />
      </div>
      <v-spacer></v-spacer>
      <v-btn
        v-if="plugin?.repo"
        color="secondary"
        size="small"
        variant="tonal"
        :href="plugin.repo"
        target="_blank"
      >
        <v-icon icon="mdi-github" start size="small"></v-icon>
        {{ tm("buttons.viewRepo") }}
      </v-btn>
      <v-tooltip
        v-if="!plugin?.installed"
        location="top"
        :disabled="canInstallPlugin"
        :text="plugin.astrbot_version_supported === false
          ? plugin.astrbot_support_message || tm('messages.incompatibleAstrbotVersion')
          : tm('messages.missingMarketPluginId')"
      >
        <template v-slot:activator="{ props: tooltipProps }">
          <div v-bind="tooltipProps">
            <v-btn
              color="primary"
              size="small"
              @click="handleInstall(plugin)"
              variant="flat"
              :disabled="!canInstallPlugin"
            >
              {{ tm("buttons.install") }}
            </v-btn>
          </div>
        </template>
      </v-tooltip>
      <v-btn
        v-else
        color="success"
        size="small"
        variant="flat"
        disabled
      >
        ✓ {{ tm("status.installed") }}
      </v-btn>
    </v-card-actions>
  </v-card>
</template>

<style scoped>
.plugin-card-content {
  padding: 12px;
  padding-bottom: 8px;
  display: flex;
  flex-direction: row;
  gap: 12px;
  width: 100%;
  flex: 1;
  overflow: hidden;
  min-height: 0;
}

.plugin-cover {
  flex-shrink: 0;
  width: 76px;
  height: 76px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: var(--astrbot-radius-control);
  background: transparent;
}

.plugin-cover__image {
  width: 76px;
  height: 76px;
  border-radius: var(--astrbot-radius-control);
  object-fit: contain;
}

.plugin-info {
  display: flex;
  flex-direction: column;
  flex: 1;
  overflow: hidden;
}

.plugin-title-row {
  margin-bottom: 4px;
  gap: 8px;
}

.market-recommended-chip,
.market-unsupported-chip {
  flex-shrink: 0;
  font-weight: 700;
  height: 20px;
}

.plugin-meta {
  gap: 4px;
  margin-bottom: 6px;
  flex-wrap: nowrap;
}

.market-stat {
  color: var(--haulbot-sub);
  flex-shrink: 0;
}

.plugin-description {
  color: var(--haulbot-sub);
  line-height: 1.3;
  margin-bottom: 6px;
  flex: 1;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  min-height: calc(1.3em * 2);
  max-height: calc(1.3em * 2);
}

.plugin-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 4px;
  margin-bottom: 4px;
}
</style>
