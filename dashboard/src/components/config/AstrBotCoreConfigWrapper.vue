<template>
  <div class="config-workspace">
    <nav class="config-workspace__nav dashboard-nav-list" :aria-label="tm('title')">
      <button
        v-for="section in visibleSections"
        :key="section.key"
        type="button"
        :aria-pressed="tab === section.key"
        @click="tab = section.key"
      >
        <v-icon :icon="getSectionIcon(section.key)" size="16" />
        <span>{{ tm(section.value.name) }}</span>
      </button>
    </nav>

    <main
      class="config-workspace__main config-form"
      :class="{ 'config-workspace__main--readonly': readonly }"
    >
      <template v-for="section in visibleSections" :key="section.key">
        <AiConfigPanel
          v-if="section.key === 'ai_group' && tab === section.key"
          :metadata="section.value.metadata"
          :config-data="config_data"
          :search-keyword="searchKeyword"
        />

        <section
          v-else-if="section.key === 'plugin_group' && tab === section.key"
          class="config-plugin-section"
        >
          <header class="mb-4">
            <h2 class="dashboard-title">
              {{ sharedTm('pluginSetSelector.title') }}
            </h2>
            <p class="dashboard-subtitle">
              {{ sharedTm('pluginSetSelector.subtitle') }}
            </p>
          </header>

          <PluginSetSelector
            v-model="config_data.plugin_set"
            :search-keyword="searchKeyword"
            inline
          />
          <div v-if="config_data.disabled_plugins?.length" class="mt-8">
            <h3 class="text-subtitle-1 mb-2">{{ tm('overrides.fields.disabledPlugins') }}</h3>
            <p class="text-body-2 text-medium-emphasis mb-4">{{ tm('overrides.disabledPluginsHint') }}</p>
            <PluginSetSelector v-model="config_data.disabled_plugins" selection-only />
          </div>
        </section>

        <section
          v-else-if="tab === section.key"
          class="config-standard-section"
        >
          <header class="mb-4">
            <h2 class="dashboard-title">
              {{ tm(section.value.name) }}
            </h2>
          </header>

          <div>
            <AstrBotConfigV4
              v-for="(sectionMetadata, metadataKey) in section.value.metadata"
              :key="metadataKey"
              :metadata="{ [metadataKey]: sectionMetadata }"
              :iterable="config_data"
              :metadata-key="metadataKey"
              :search-keyword="searchKeyword"
            />
          </div>
        </section>
      </template>

      <div v-if="visibleSections.length === 0" class="config-workspace__empty">
        <v-icon size="34">mdi-magnify-close</v-icon>
        <span>{{ tm('search.noResult') }}</span>
      </div>

    </main>
  </div>
</template>

<script>
import AiConfigPanel from '@/components/config/AiConfigPanel.vue';
import AstrBotConfigV4 from '@/components/shared/AstrBotConfigV4.vue';
import PluginSetSelector from '@/components/shared/PluginSetSelector.vue';
import { useModuleI18n } from '@/i18n/composables';

const SECTION_ORDER = ['ai_group', 'platform_group', 'access_group', 'plugin_group', 'ext_group'];
const SECTION_ICONS = {
  ai_group: 'mdi-auto-fix',
  access_group: 'mdi-account-lock-outline',
  plugin_group: 'mdi-puzzle-outline',
  platform_group: 'mdi-robot-outline',
  ext_group: 'mdi-tune-variant'
};

export default {
  name: 'AstrBotCoreConfigWrapper',
  components: {
    AiConfigPanel,
    AstrBotConfigV4,
    PluginSetSelector
  },
  props: {
    metadata: {
      type: Object,
      required: true,
      default: () => ({})
    },
    config_data: {
      type: Object,
      required: true,
      default: () => ({})
    },
    readonly: {
      type: Boolean,
      default: false
    },
    searchKeyword: {
      type: String,
      default: ''
    }
  },
  setup() {
    const { tm: tmConfig } = useModuleI18n('features/config');
    const { tm: tmMetadata } = useModuleI18n('features/config-metadata');
    const { tm: sharedTm } = useModuleI18n('core/shared');

    const tm = (key) => {
      const metadataResult = tmMetadata(key);
      if (!metadataResult.startsWith('[MISSING:') && !metadataResult.startsWith('[INVALID:')) {
        return metadataResult;
      }
      return tmConfig(key);
    };

    return { tm, sharedTm };
  },
  data() {
    return {
      tab: null
    };
  },
  computed: {
    normalizedSearchKeyword() {
      return String(this.searchKeyword || '').trim().toLowerCase();
    },
    visibleSections() {
      if (!this.metadata || typeof this.metadata !== 'object') {
        return [];
      }
      const allSections = Object.entries(this.metadata)
        .map(([key, value]) => ({ key, value }))
        .sort((left, right) => {
          const leftIndex = SECTION_ORDER.indexOf(left.key);
          const rightIndex = SECTION_ORDER.indexOf(right.key);
          return (leftIndex === -1 ? SECTION_ORDER.length : leftIndex)
            - (rightIndex === -1 ? SECTION_ORDER.length : rightIndex);
        });
      if (!this.normalizedSearchKeyword) {
        return allSections;
      }
      return allSections.filter((section) => (
        (section.key === 'plugin_group' && this.tab === 'plugin_group')
        || this.sectionHasSearchMatch(section.value)
      ));
    }
  },
  watch: {
    visibleSections(newSections) {
      const sectionKeys = newSections.map((section) => section.key);
      if (!sectionKeys.includes(this.tab)) {
        this.tab = sectionKeys[0] ?? null;
      }
    }
  },
  mounted() {
    this.tab = this.visibleSections[0]?.key ?? null;
  },
  methods: {
    getSectionIcon(sectionKey) {
      return SECTION_ICONS[sectionKey] || 'mdi-cog-outline';
    },
    sectionHasSearchMatch(section) {
      const keyword = this.normalizedSearchKeyword;
      if (!keyword) {
        return true;
      }
      const sectionMetadata = section?.metadata || {};
      return Object.values(sectionMetadata).some((metaItem) => (
        this.metaObjectHasSearchMatch(metaItem, keyword)
      ));
    },
    metaObjectHasSearchMatch(metaObject, keyword) {
      if (!metaObject || typeof metaObject !== 'object') {
        return false;
      }
      const directText = [
        this.tm(metaObject.description || ''),
        this.tm(metaObject.hint || '')
      ].join(' ').toLowerCase();
      if (directText.includes(keyword)) {
        return true;
      }
      return Object.entries(metaObject.items || {}).some(([itemKey, itemMeta]) => (
        itemKey.toLowerCase().includes(keyword)
        || this.metaObjectHasSearchMatch(itemMeta, keyword)
      ));
    }
  }
};
</script>

<style scoped>
.config-workspace {
  display: grid;
  grid-template-columns: 126px minmax(0, 1fr);
  gap: 34px;
  align-items: start;
  min-width: 0;
}

.config-workspace__nav {
  position: sticky;
  top: calc(var(--v-layout-top, 64px) + 52px);
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding-top: 2px;
}

.config-workspace__main {
  width: 100%;
  max-width: 680px;
  min-width: 0;
  padding-inline: 4px 10px;
}

.config-workspace__main--readonly {
  pointer-events: none;
  opacity: 0.6;
}

.config-workspace__empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  padding: 64px 24px;
  color: var(--haulbot-sub);
  font-size: 0.84rem;
}

@media (max-width: 720px) {
  .config-workspace {
    grid-template-columns: 1fr;
    gap: 22px;
  }

  .config-workspace__nav {
    position: static;
    flex-direction: row;
    gap: 6px;
    overflow-x: auto;
    padding-bottom: 2px;
  }

  .config-workspace__main {
    max-width: none;
  }

  .config-workspace__nav > button {
    flex: 0 0 auto;
    width: auto;
  }
}
</style>

<style scoped src="@/styles/config-form.css"></style>
