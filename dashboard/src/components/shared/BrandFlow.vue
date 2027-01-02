<script setup lang="ts">
import { onBeforeUnmount, ref } from "vue";
import loginMotion from "@/assets/brand-flow/login.mp4";
import loginFrame from "@/assets/brand-flow/login.webp";
import workspaceMotion from "@/assets/brand-flow/workspace.mp4";
import workspaceFrame from "@/assets/brand-flow/workspace.webp";

defineProps<{ login?: boolean }>();

const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
const animate = ref(false);

function updateMotion() {
  animate.value = !reducedMotion.matches && !document.hidden;
}

updateMotion();
reducedMotion.addEventListener("change", updateMotion);
document.addEventListener("visibilitychange", updateMotion);
onBeforeUnmount(() => {
  reducedMotion.removeEventListener("change", updateMotion);
  document.removeEventListener("visibilitychange", updateMotion);
});
</script>

<template>
  <div class="brand-flow" aria-hidden="true">
    <video
      v-if="animate"
      :src="login ? loginMotion : workspaceMotion"
      :poster="login ? loginFrame : workspaceFrame"
      autoplay muted loop playsinline disablepictureinpicture
    />
    <img v-else :src="login ? loginFrame : workspaceFrame" alt="" />
  </div>
</template>

<style scoped>
.brand-flow {
  position: absolute;
  inset: 0 0 0 var(--v-layout-left, 0px);
  z-index: -1;
  pointer-events: none;
}

.brand-flow > * {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: fill;
}
</style>
