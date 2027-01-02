<template>
  <v-menu v-bind="$attrs" :close-on-content-click="closeOnContentClick">
    <template v-slot:activator="{ props: activatorProps }">
      <slot name="activator" :props="activatorProps"></slot>
    </template>

    <v-card
      class="styled-menu-card"
      :class="{ 'styled-menu-card-borderless': noBorder }"
      elevation="0"
    >
      <v-list density="compact" class="styled-menu-list pa-1">
        <slot></slot>
      </v-list>
    </v-card>
  </v-menu>
</template>

<script setup lang="ts">
defineOptions({
  inheritAttrs: false
})

withDefaults(defineProps<{
  closeOnContentClick?: boolean
  noBorder?: boolean
}>(), {
  closeOnContentClick: true,
  noBorder: false
})
</script>

<style>
.styled-menu-card {
  min-width: 100px;
  width: fit-content;
}

.styled-menu-list {
  background: transparent !important;
}

.styled-menu-item .v-list-item-title {
  font-size: 14px;
  line-height: 20px;
}

.styled-menu-item .v-list-item__prepend > .v-icon {
  font-size: 18px;
  width: 18px;
  height: 18px;
  opacity: 1;
}

.styled-menu-item .v-list-item__prepend > .v-icon ~ .v-list-item__spacer {
  width: 14px;
}
</style>
