<template>
  <img :src="inverse ? '/haulbot-mark-inverse.png' : '/haulbot-mark.png'" alt="" aria-hidden="true" class="haulbot-mark" />
</template>

<script setup lang="ts">
defineProps<{ inverse?: boolean }>();
</script>

<style scoped>
.haulbot-mark {
  object-fit: contain;
}
</style>
