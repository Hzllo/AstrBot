import { computed, provide, reactive, ref, watch, type Ref } from "vue";
import {
  workbenchKey,
  workbenchBrowserKey,
  type BrowserNavigation,
  type WorkbenchView,
  type WorkbenchTab,
} from "@/utils/chatViews";

import { chatPreferences, type WorkbenchLayout } from "@/utils/chatPreferences";
import { getStoredDashboardUsername } from "@/utils/chatConfigBinding";
import { fetchWithAuth } from "@/api/http";
import { notifyWorkbenchSaved } from "@/composables/useCustomWorkbenchApps";

// Only the authenticated snapshot identifies which plugin owns a chat view.
async function getLauncherResult(
  id: string, name: string,
): Promise<"browser" | WorkbenchTab["workbenchChange"]> {
  try {
    const response = await fetchWithAuth(`/api/v1/chat/views/${encodeURIComponent(id)}`);
    if (!response.ok) return;
    const { data: view } = await response.json();
    if (view?.id !== id || view.name !== name || view.target !== "chat_workbench_with_launcher") return;
    if (name === "browser" && view.context?.pluginName === "haulbot_browser") return "browser";
    if (name === "app" && view.context?.pluginName === "haulbot_workbench" &&
        typeof view.data?.app_id === "string" && view.data.app_id.trim() &&
        typeof view.data.change_id === "string" && view.data.change_id)
      return view.data;
  } catch {
    // Fall back to the ordinary card and its existing error display.
  }
}

function workbenchPageId(
  page: Pick<WorkbenchView, "plugin_name" | "name" | "instance">,
) {
  return `page:${page.plugin_name}:${page.name}${page.instance ? `:${page.instance}` : ""}`;
}

/** Keep tabs and dismissed views isolated to the conversation that owns them. */
export function useChatWorkbench(
  sessionId: Ref<string>,
  width: Ref<number | null> = ref(null),
) {
  const sessions = reactive<
    Record<
      string,
      {
        tabs: WorkbenchTab[];
        activeId: string;
        open: boolean;
        seen: Set<string>;
      }
    >
  >(Object.create(null));
  const owner = getStoredDashboardUsername();
  const saved = chatPreferences();
  const globalLayout = saved.global.workbench;
  width.value =
    typeof globalLayout?.width === "number" &&
    Number.isFinite(globalLayout.width)
      ? Math.max(320, Math.min(2000, globalLayout.width))
      : null;
  const layouts: Array<[string, WorkbenchLayout | undefined]> = [
    ["", globalLayout],
    ...Object.entries(saved.sessions).map(
      ([id, value]) =>
        [id, value?.workbench] as [string, WorkbenchLayout | undefined],
    ),
  ];
  for (const [id, layout] of layouts) {
    if (!layout || !Array.isArray(layout.tabs)) continue;
    const tabs: WorkbenchTab[] = [];
    for (const tab of layout.tabs) {
      if (
        !tab ||
        typeof tab.id !== "string" ||
        !tab.id ||
        tabs.some((item) => item.part.id === tab.id)
      )
        continue;
      const title = typeof tab.title === "string" ? tab.title : "";
      const name = typeof tab.name === "string" ? tab.name : "";
      const instance = typeof tab.instance === "string" ? tab.instance : "";
      if (tab.launcher && tab.id === "workbench:new") {
        tabs.push({ part: { type: "view", id: tab.id }, launcher: true });
      } else if (
        typeof tab.plugin_name === "string" &&
        tab.plugin_name &&
        name &&
        tab.id === workbenchPageId({ plugin_name: tab.plugin_name, name, instance })
      ) {
        tabs.push({
          part: { type: "view", id: tab.id, title },
          page: {
            plugin_name: tab.plugin_name,
            name,
            title,
            display_name: "",
            description: "",
            ...(instance ? { instance } : {}),
          },
        });
      } else if (!tab.launcher && !tab.plugin_name) {
        tabs.push({
          part: {
            type: "view",
            target: "chat_workbench",
            id: tab.id,
            name,
            title,
          },
        });
      }
    }
    const activeId = tabs.some((tab) => tab.part.id === layout.activeId)
      ? layout.activeId
      : String(tabs[0]?.part.id || "");
    // The empty session owns the new-chat workspace, including legacy global tabs.
    sessions[id] = {
      tabs,
      activeId,
      open: layout.open === true,
      seen: new Set([
        ...tabs.map((tab) => String(tab.part.id)),
        ...(Array.isArray(layout.seen)
          ? layout.seen.filter((value) => typeof value === "string")
          : []),
      ]),
    };
  }
  sessions[""] ||= { tabs: [], activeId: "", open: false, seen: new Set() };

  const previousLayouts = new Map(
    layouts.map(([id, layout]) => [id, JSON.stringify(layout)]),
  );
  watch(
    [sessions, width],
    () => {
      if (getStoredDashboardUsername() !== owner) return;
      chatPreferences((preferences) => {
        for (const [id, current] of Object.entries(sessions)) {
          const layout: WorkbenchLayout = {
            tabs: current.tabs.map((tab) => ({
              id: String(tab.part.id),
              name: tab.page?.name || String(tab.part.name || ""),
              title: String(tab.part.title || ""),
              ...(tab.page ? { plugin_name: tab.page.plugin_name } : {}),
              ...(tab.page?.instance ? { instance: tab.page.instance } : {}),
              ...(tab.launcher ? { launcher: true } : {}),
            })),
            activeId: current.activeId,
            open: current.open,
            seen: [...current.seen],
            ...(id === "" ? { width: width.value } : {}),
          };
          const serialized = JSON.stringify(layout);
          if (serialized !== previousLayouts.get(id)) {
            if (id === "") preferences.global.workbench = layout;
            else (preferences.sessions[id] ||= {}).workbench = layout;
            previousLayouts.set(id, serialized);
          }
        }
      });
    },
    { deep: true },
  );
  const state = computed(() => sessions[sessionId.value]);
  const activeContext = computed(() => {
    const current = state.value;
    if (!current?.open) return;
    const page = current.tabs.find(tab => tab.part.id === current.activeId)?.page;
    if (page?.plugin_name !== "haulbot_workbench" || page.name !== "app" ||
        !page.instance || !/^[a-f0-9]{32}$/.test(page.instance)) return;
    return { plugin_name: page.plugin_name, view_name: page.name, instance: page.instance };
  });

  function currentSession() {
    sessions[sessionId.value] ||= {
      tabs: [],
      activeId: "",
      open: false,
      seen: new Set(),
    };
    return sessions[sessionId.value];
  }

  function openPage(page?: WorkbenchView, workbenchChange?: WorkbenchTab["workbenchChange"]) {
    const current = currentSession();
    const id = page ? workbenchPageId(page) : "workbench:new";
    let tab = current.tabs.find((item) => String(item.part.id) === id);
    if (!tab) {
      tab = {
        part: { type: "view", id, title: page?.title || "" },
        page,
        workbenchChange,
        launcher: !page,
      };
      const launcherIndex = current.tabs.findIndex((tab) => tab.launcher);
      if (page && launcherIndex >= 0)
        current.tabs.splice(launcherIndex, 1, tab);
      else current.tabs.push(tab);
    }
    current.activeId = id;
    current.open = true;
    return tab;
  }

  function openBrowser(navigation?: BrowserNavigation) {
    const tab = openPage({
      plugin_name: "haulbot_browser", name: "browser", title: "", display_name: "", description: "",
    });
    if (navigation) tab.browserNavigation = navigation;
  }

  provide(workbenchBrowserKey, openBrowser);
  const lastChanges = new Map<string, { id: string; pending: boolean }>();
  provide(workbenchKey, {
    async open(part, action, automatic) {
      if (!sessionId.value) return;
      const current = currentSession();
      const id = String(part.id);
      if (part.target === "chat_workbench_with_launcher" && (
        (part.name === "app" && (automatic !== "history" || part.workbenchLive || current.tabs.some(tab => tab.part.id === id))) ||
        (part.name === "browser" && automatic !== "history" && (!automatic || !current.seen.has(id)))
      )) {
        const active = current.activeId;
        const wasOpen = current.open;
        const change = await getLauncherResult(id, part.name);
        if (current !== state.value || owner !== getStoredDashboardUsername()) return;
        if (change === "browser") {
          if (automatic && current.seen.has(id)) return;
          current.seen.add(id);
          openBrowser();
          return;
        }
        if (change) {
          const page = {
            plugin_name: "haulbot_workbench", name: "app", instance: change.app_id,
            title: String(part.title || ""), display_name: "", description: "",
          };
          const pageId = workbenchPageId(page);
          let tab = current.tabs.find(item => item.part.id === pageId);
          // Older layouts stored the raw card id instead of the launcher id.
          const card = current.tabs.find(item => item.part.id === id && !item.page);
          if (card) {
            if (tab) current.tabs.splice(current.tabs.indexOf(card), 1);
            else {
              card.part = { type: "view", id: pageId, title: page.title };
              card.page = page;
              tab = card;
            }
            if (current.activeId === id) current.activeId = pageId;
          }
          const seen = current.seen.has(id) || current.seen.has(pageId);
          current.seen.add(id);
          const live = automatic === "live" || (automatic === "history" && part.workbenchLive === true);
          const key = JSON.stringify([sessionId.value, id, change.app_id]);
          const previous = lastChanges.get(key);
          const fresh = live && previous?.id !== change.change_id;
          const canOpen = automatic !== "history" && !(automatic && (seen || tab)) &&
            (card || active === current.activeId) && wasOpen === current.open;
          // A card snapshot can advance without a live message. Remember manual reads too.
          const clicked = !automatic && canOpen;
          const resume = clicked && change.current === true && previous &&
            (previous.pending || previous.id !== change.change_id);
          if (fresh || clicked) {
            lastChanges.set(key, {
              id: change.change_id,
              pending: !tab && !canOpen && change.current === true,
            });
            if (fresh && change.saved) notifyWorkbenchSaved(change.app_id);
            if (tab?.page && (fresh || resume)) {
              tab.workbenchChange = change;
              tab.part.title = tab.page.title = page.title;
            }
          }
          if (canOpen) openPage(page, fresh || resume ? change : undefined);
          return;
        }
      }
      const existing = current.tabs.find((tab) => String(tab.part.id) === id);
      if (existing) {
        existing.part = part;
        existing.action = action;
      }
      if (
        automatic === "history" ||
        (automatic === "live" && current.seen.has(id))
      ) {
        current.seen.add(id);
        return;
      }
      current.seen.add(id);
      if (!existing) current.tabs.push({ part, action });
      current.activeId = id;
      current.open = true;
    },
  });

  function closeTab(id: string) {
    const current = sessions[sessionId.value];
    if (!current) return;
    const index = current.tabs.findIndex((tab) => String(tab.part.id) === id);
    if (index < 0) return;
    const page = current.tabs[index].page;
    if (page?.plugin_name === "haulbot_workbench" && page.name === "app" && page.instance)
      current.seen.add(id);
    current.tabs.splice(index, 1);
    if (current.activeId === id) {
      current.activeId = String(
        current.tabs[Math.min(index, current.tabs.length - 1)]?.part.id || "",
      );
    }
    if (!current.tabs.length) current.open = false;
  }

  return { state, activeContext, closeTab, openPage };
}
