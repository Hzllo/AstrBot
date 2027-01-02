<script setup lang="ts">
import { RouterView, useRoute } from "vue-router";
import { ref, onMounted, onBeforeUnmount, computed, defineAsyncComponent, provide, watch } from "vue";
import BrandFlow from "@/components/shared/BrandFlow.vue";
import VerticalSidebarVue from "./vertical-sidebar/VerticalSidebar.vue";
import VerticalHeaderVue from "./vertical-header/VerticalHeader.vue";
import { useCustomizerStore } from "@/stores/customizer";
import { useRouterLoadingStore } from "@/stores/routerLoading";
import { useCommonStore } from "@/stores/common";
import { useMobileDrawerStore } from "@/stores/mobileDrawer";
import { statsApi } from "@/api/v1";
import {
  ensurePlatformLogosLoaded,
  PLATFORM_LOGO_CHECK_INTERVAL_MS,
  refreshPlatformLogosOnError,
} from "@/utils/platformUtils";
import { useDisplay } from "vuetify";
import { useI18n } from "@/i18n/composables";
import { workbenchBrowserKey, type BrowserNavigation } from "@/utils/chatViews";

const Chat = defineAsyncComponent(() => import("@/components/chat/Chat.vue"));
const PluginViewFrame = defineAsyncComponent(() => import("@/components/plugins/PluginViewFrame.vue"));
const ReadmeDialog = defineAsyncComponent(() => import("@/components/shared/ReadmeDialog.vue"));

const FIRST_NOTICE_SEEN_KEY = "astrbot:first_notice_seen:v1";

const customizer = useCustomizerStore();
const commonStore = useCommonStore();
const mobileDrawer = useMobileDrawerStore();
const { locale, t } = useI18n();
const route = useRoute();
const routerLoadingStore = useRouterLoadingStore();
const isCurrentChatRoute = computed(() => Boolean(route.meta.chatWorkspace));
const isOnboardingRoute = computed(() => route.meta.chatWorkspace === "onboarding");
const isPluginViewRoute = computed(
  () => route.path.startsWith("/plugin-view/") || route.path.startsWith("/plugin-page/"),
);
const isProviderPageRoute = computed(() => route.name === "Providers");
const isPlatformPageRoute = computed(() => route.path === "/platforms");
const isWelcomePageRoute = computed(() => route.name === "Welcome");
const isViewportLockedRoute = computed(
  () =>
    isCurrentChatRoute.value ||
    isProviderPageRoute.value ||
    isPlatformPageRoute.value ||
    route.path === "/config" ||
    route.path === "/settings",
);
const isFullScreenRoute = computed(
  () => isCurrentChatRoute.value || isPluginViewRoute.value || isPlatformPageRoute.value || isWelcomePageRoute.value,
);
const shouldMountChat = ref(isCurrentChatRoute.value);

const { smAndDown, width } = useDisplay();
const showSidebar = computed(
  () =>
    !isCurrentChatRoute.value ||
    (!isOnboardingRoute.value && customizer.chatNavigationInSidebar && !smAndDown.value),
);

const hasFirstNotice = ref(false);
const showFirstNoticeDialog = ref(false);
let platformLogoTimer: number | undefined;

// Chat provides its own resident tab. Standalone workbenches have no tab strip.
const browserOpen = ref(false);
const browserNavigation = ref<BrowserNavigation>();
provide(workbenchBrowserKey, navigation => {
  browserNavigation.value = navigation;
  browserOpen.value = true;
});

watch(isCurrentChatRoute, (isChatRoute) => {
  if (isChatRoute) {
    shouldMountChat.value = true;
  }
});

// Temporary mobile drawers must never survive a route transition. Chat stays
// mounted with v-show, so resetting the shared store here also covers Chat/Bot
// switches and navigation initiated from inside ChatUI.
watch(
  () => route.fullPath,
  () => {
    mobileDrawer.SET(false);
    browserOpen.value = false;
    browserNavigation.value = undefined;
  },
  { immediate: true },
);

const maybeShowFirstNotice = async () => {
  if (isOnboardingRoute.value || localStorage.getItem(FIRST_NOTICE_SEEN_KEY) === "1") {
    return;
  }

  try {
    const response = await statsApi.firstNotice(locale.value);
    if (response.data.status !== "ok") {
      return;
    }

    const content = response.data?.data?.content;
    if (typeof content === "string" && content.trim().length > 0) {
      hasFirstNotice.value = true;
      showFirstNoticeDialog.value = true;
      return;
    }

    localStorage.setItem(FIRST_NOTICE_SEEN_KEY, "1");
  } catch (error) {
    console.error("Failed to load first notice:", error);
  }
};

const onFirstNoticeDialogUpdate = (visible: boolean) => {
  showFirstNoticeDialog.value = visible;
  if (!visible) {
    localStorage.setItem(FIRST_NOTICE_SEEN_KEY, "1");
  }
};

const refreshVisiblePlatformLogos = () => {
  if (!document.hidden) {
    void ensurePlatformLogosLoaded();
  }
};

onMounted(() => {
  document.addEventListener("error", refreshPlatformLogosOnError, true);
  document.addEventListener("visibilitychange", refreshVisiblePlatformLogos);
  refreshVisiblePlatformLogos();
  platformLogoTimer = window.setInterval(
    refreshVisiblePlatformLogos,
    PLATFORM_LOGO_CHECK_INTERVAL_MS,
  );
  setTimeout(async () => {
    try {
      const response = await statsApi.version();
      if (response.data.status === "ok") {
        commonStore.setAstrBotVersion(
          response.data.data?.version,
          response.data.data?.dashboard_version,
        );
      }
    } catch (error) {
      console.error("Failed to load version info:", error);
    }
    await maybeShowFirstNotice();
  }, 1000);
});

onBeforeUnmount(() => {
  window.clearInterval(platformLogoTimer);
  document.removeEventListener("error", refreshPlatformLogosOnError, true);
  document.removeEventListener("visibilitychange", refreshVisiblePlatformLogos);
});
</script>

<template>
  <v-locale-provider>
    <v-app
      class="haulbot-shell"
      :theme="useCustomizerStore().uiTheme"
      :class="[
        customizer.fontTheme,
        { 'sidebar-navigation-shell': customizer.chatNavigationInSidebar },
        customizer.mini_sidebar ? 'mini-sidebar' : '',
        customizer.inputBg ? 'inputWithbg' : '',
      ]"
    >
      <v-progress-linear
        v-if="routerLoadingStore.isLoading"
        :model-value="routerLoadingStore.progress"
        color="primary"
        height="2"
        fixed
        top
        style="z-index: 9999; position: absolute; opacity: 0.3"
      />
      <VerticalSidebarVue v-if="showSidebar" />
      <VerticalHeaderVue />
      <v-main :class="{ 'chat-main': isCurrentChatRoute }">
        <BrandFlow v-if="!customizer.isDark" />
        <v-container
          fluid
          class="page-wrapper"
          :class="{
            'chat-mode-container': isCurrentChatRoute,
            'onboarding-mode-container': isOnboardingRoute,
            'viewport-locked-container':
              isProviderPageRoute || isPlatformPageRoute,
            'fullscreen-container': isFullScreenRoute,
            'border-0': isWelcomePageRoute,
          }"
        >
          <div
            class="page-content"
            :class="{
              'page-content--locked': isViewportLockedRoute || isPluginViewRoute,
            }"
            :style="{
              padding: isFullScreenRoute ? '0' : undefined,
              position: isPluginViewRoute ? 'relative' : undefined,
            }"
          >
            <Transition name="chat-page">
              <div
                v-if="shouldMountChat"
                v-show="isCurrentChatRoute"
                style="height: 100%; width: 100%; overflow: hidden"
              >
                <Chat :active="isCurrentChatRoute" />
              </div>
            </Transition>
            <RouterView v-if="!isCurrentChatRoute" />
          </div>
        </v-container>
      </v-main>

      <v-navigation-drawer
        v-if="browserOpen"
        v-model="browserOpen"
        location="right"
        temporary
        :width="Math.min(width, 900)"
      >
        <template #prepend>
          <v-btn icon="mdi-close" variant="text" :aria-label="t('core.common.close')" @click="browserOpen = false" />
        </template>
        <PluginViewFrame
          plugin-id="haulbot_browser"
          view-name="browser"
          target="chat_workbench_with_launcher"
          :browser-navigation="browserNavigation"
          @browser-navigation-sent="browserNavigation = undefined"
        />
      </v-navigation-drawer>

      <ReadmeDialog
        v-if="hasFirstNotice"
        :show="showFirstNoticeDialog"
        mode="first-notice"
        @update:show="onFirstNoticeDialogUpdate"
      />
    </v-app>
  </v-locale-provider>
</template>

<style scoped>
.chat-main {
  padding-top: 0 !important;
}

.chat-page-enter-active,
.chat-page-leave-active {
  transition: opacity 260ms ease;
}

.chat-page-enter-from,
.chat-page-leave-to {
  opacity: 0;
}

@media (prefers-reduced-motion: reduce) {
  .chat-page-enter-active,
  .chat-page-leave-active {
    transition: none;
  }
}

/* Keep the content offset and both drawers on the same motion curve. */
:global(.sidebar-navigation-shell .v-main),
:global(.sidebar-navigation-shell .v-navigation-drawer),
:global(.sidebar-navigation-shell .brand-flow),
:global(.sidebar-navigation-shell .app-header-context) {
  transition: width 360ms cubic-bezier(0.22, 1, 0.36, 1),
    left 360ms cubic-bezier(0.22, 1, 0.36, 1),
    padding-left 360ms cubic-bezier(0.22, 1, 0.36, 1),
    margin-left 360ms cubic-bezier(0.22, 1, 0.36, 1),
    transform 360ms cubic-bezier(0.22, 1, 0.36, 1);
}
@media (prefers-reduced-motion: reduce) {
  :global(.sidebar-navigation-shell .v-main),
  :global(.sidebar-navigation-shell .v-navigation-drawer),
  :global(.sidebar-navigation-shell .brand-flow),
  :global(.sidebar-navigation-shell .app-header-context) { transition: none; }
}

/* The header takes its own row in the flow, so the content area owns the remaining
   height and scrolls on its own instead of sliding under the header. */
:global(html),
:global(body) {
  height: 100%;
  overflow: hidden;
}

/* The shell is sized with dynamic viewport units: the mobile browsers' URL/toolbar
   area is excluded, so the bottom of the shell is never painted underneath it. */
:global(.v-application),
:global(.v-application__wrap) {
  height: 100dvh;
  min-height: 0;
  overflow: hidden;
}

:global(.haulbot-shell > .v-application__wrap) {
  isolation: isolate;
}

:global(.v-main) {
  height: calc(100dvh - var(--astrbot-toolbar-height, 42px)) !important;
  padding-top: 0 !important;
  overflow: hidden !important;
  /* The document no longer scrolls; the content area does. Sticky offsets that were
     written for the document layout must be measured from the content area's own top. */
  --v-layout-top: 0px !important;
}

/* Keep the card frame fixed while its content scrolls inside the rounded edges. */
:global(.page-wrapper) {
  --astrbot-content-gap: 12px;
  position: relative;
  height: calc(100dvh - var(--astrbot-toolbar-height, 42px) - 2 * var(--astrbot-content-gap)) !important;
  width: calc(100% - 2 * var(--astrbot-content-gap));
  min-height: 0;
  margin: var(--astrbot-content-gap);
  padding: 0 !important;
  overflow: hidden;
  border: 1px solid var(--haulbot-panel-border);
  border-radius: 22px;
  background: transparent;
  box-shadow: var(--haulbot-panel-shadow);
}

/* Blur only the background; filtering the panel would re-anchor fixed drawers. */
:global(.page-wrapper::before) {
  content: "";
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: var(--haulbot-glass-panel);
  backdrop-filter: blur(28px) saturate(135%);
  pointer-events: none;
}

:global(.page-wrapper.onboarding-mode-container) {
  width: calc(100% - 2 * var(--astrbot-content-gap));
  margin: 0 auto;
}

/* Retain a small visible border around the panel on narrow screens. */
@media (max-width: 959.98px) {
  :global(.page-wrapper) {
    --astrbot-content-gap: 6px;
    border-radius: 20px;
  }
}

.page-content {
  position: relative;
  height: 100%;
  width: 100%;
  padding: 8px;
  overflow-x: hidden;
  overflow-y: auto;
  scrollbar-width: none;
}

.page-content::-webkit-scrollbar {
  width: 0;
  background: transparent;
}

/* Chat, workspace and plugin pages manage their own internal scrolling. */
.page-content--locked {
  overflow: hidden;
}

/* Window chrome lets the shared shell gradient show through in both themes. */
:global(html) {
  /* Shared chrome background for the top toolbar and the sidebars, so the
     header and sidebar always read as one surface in both themes. */
  --astrbot-chrome-bg: transparent;
}

:global(html[data-astrbot-desktop-platform='macos']),
:global(html[data-astrbot-desktop-platform='macos'] body),
:global(html[data-astrbot-desktop-platform='macos'] .v-application__wrap) {
  background: transparent !important;
}

/* Navigation lists inherit the shared shell background. */
:global(.leftSidebar .v-list),
:global(.chat-sidebar .v-list) {
  background: transparent !important;
}
</style>
