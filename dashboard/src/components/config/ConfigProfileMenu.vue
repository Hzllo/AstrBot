<template>
  <v-menu
    v-model="menuOpen"
    :close-on-content-click="false"
    location="bottom start"
    :offset="10"
    transition="none"
  >
    <template #activator="{ props: menuProps }">
      <v-btn
        v-bind="menuProps"
        type="button"
        variant="tonal"
        append-icon="mdi-chevron-down"
        :disabled="disabled"
        :aria-label="tm('configSelection.selectConfig')"
      >
        <span class="config-profile-trigger__title">{{ selectedName }}</span>
      </v-btn>
    </template>

    <v-card class="config-profile-menu" elevation="0">
      <div class="pa-2">
        <v-text-field
          v-if="items.length > 5"
          v-model="searchQuery"
          :placeholder="tm('configSelection.search')"
          hide-details
          variant="outlined"
          density="compact"
          prepend-inner-icon="mdi-magnify"
          class="mb-2"
          clearable
        />

        <v-list density="compact" nav class="config-profile-menu__list">
          <v-list-item
            v-for="item in filteredItems"
            :key="item.id"
            :active="modelValue === item.id"
            rounded="control"
            color="primary"
            @click="selectProfile(item.id)"
          >
            <v-list-item-title class="text-body-1 font-weight-medium">
              {{ displayName(item) }}
            </v-list-item-title>
            <template #append>
              <v-icon
                v-if="modelValue === item.id"
                color="primary"
                size="18"
              >
                mdi-check
              </v-icon>
            </template>
          </v-list-item>
        </v-list>

        <div v-if="filteredItems.length === 0" class="config-profile-menu__empty">
          {{ tm('configSelection.noResults') }}
        </div>

        <v-divider class="my-2" />
        <v-btn block variant="text" prepend-icon="mdi-cog-outline" @click="openManager">
          {{ tm('configManagement.manageConfigs') }}
        </v-btn>
      </div>
    </v-card>
  </v-menu>
</template>

<script setup>
import { computed, ref, watch } from 'vue';
import { useModuleI18n } from '@/i18n/composables';

const props = defineProps({
  modelValue: {
    type: String,
    default: ''
  },
  items: {
    type: Array,
    default: () => []
  },
  disabled: {
    type: Boolean,
    default: false
  }
});

const emit = defineEmits(['select', 'manage']);
const { tm } = useModuleI18n('features/config');
const menuOpen = ref(false);
const searchQuery = ref('');

function displayName(item) {
  if (item?.id === 'default') {
    return tm('configSelection.defaultConfig');
  }
  return item?.name || item?.id || tm('configSelection.selectConfig');
}

const selectedName = computed(() => {
  const selected = props.items.find((item) => item.id === props.modelValue);
  if (selected) {
    return displayName(selected);
  }
  if (props.modelValue === 'default') {
    return tm('configSelection.defaultConfig');
  }
  return props.modelValue || tm('configSelection.selectConfig');
});

const filteredItems = computed(() => {
  const query = searchQuery.value.trim().toLowerCase();
  if (!query) {
    return props.items;
  }
  return props.items.filter((item) => (
    displayName(item).toLowerCase().includes(query)
    || String(item.id || '').toLowerCase().includes(query)
  ));
});

watch(menuOpen, (isOpen) => {
  if (!isOpen) {
    searchQuery.value = '';
  }
});

function selectProfile(id) {
  emit('select', id);
  menuOpen.value = false;
}

function openManager() {
  emit('manage');
  menuOpen.value = false;
}
</script>

<style scoped>
.config-profile-trigger__title {
  max-width: min(220px, 38vw);
  overflow: hidden;
  text-overflow: ellipsis;
}

.config-profile-menu {
  width: min(360px, calc(100vw - 24px));
  overflow: hidden;
}

.config-profile-menu__list {
  max-height: min(320px, 52vh);
  overflow-y: auto;
  padding: 0;
}

.config-profile-menu__empty {
  padding: 16px;
  color: var(--haulbot-sub);
  font-size: 13px;
  text-align: center;
}
</style>
