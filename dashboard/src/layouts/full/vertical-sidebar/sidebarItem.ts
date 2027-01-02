import { markRaw, type Component } from 'vue';
import type { CustomWorkbenchApp } from '@/composables/useCustomWorkbenchApps';
import {
  Bell,
  BookSearch,
  Brain,
  Bot,
  Clock3,
  Database,
  House,
  Inbox,
  LayoutDashboard,
  MessageCircle,
  Heart,
  Puzzle,
  Settings,
  SlidersHorizontal,
} from '@lucide/vue';

export interface menu {
  header?: string;
  value?: string;
  title?: string;
  icon?: string | Component;
  workbenchApp?: CustomWorkbenchApp;
  iconUrl?: string;
  logoUrl?: string | null;
  to?: string;
  divider?: boolean;
  chip?: string;
  chipColor?: string;
  chipVariant?: string;
  chipIcon?: string;
  children?: menu[];
  disabled?: boolean;
  type?: string;
  subCaption?: string;
  isRawTitle?: boolean;
  collapsible?: boolean;
  pluginInfo?: {
    id: string;
    displayName?: string;
    author?: string | null;
    version?: string;
  };
  groupToggle?: boolean;
  /** Active only on this exact path, not on its child paths. */
  exact?: boolean;
}

export const CUSTOM_WORKBENCH_TITLE = 'core.navigation.customWorkbench';

/** The custom workbench entry: a group with one child per saved app. */
function customWorkbenchItem(apps: CustomWorkbenchApp[]): menu {
  const base = { title: CUSTOM_WORKBENCH_TITLE, icon: markRaw(LayoutDashboard) };
  if (!apps.length) return { ...base, to: '/custom-workbench' };
  return {
    ...base,
    value: 'custom-workbench',
    children: [
      { title: 'core.navigation.customWorkbenchAll', icon: 'mdi-apps', to: '/custom-workbench', exact: true },
      ...apps.map((app) => ({
        title: app.name,
        workbenchApp: app,
        isRawTitle: true,
        to: `/custom-workbench/${app.id}`,
      })),
    ],
  };
}

export const EXTENSION_GROUP_KEY = 'core.navigation.groups.extension';

export function buildSidebarMenu(apps: CustomWorkbenchApp[], pluginViews: menu[]): menu[] {
  return [
    { header: 'core.navigation.groups.dailyWork' },
    { title: 'core.navigation.welcome', icon: markRaw(House), to: '/welcome' },
    customWorkbenchItem(apps),
    { title: 'core.navigation.chat', icon: markRaw(MessageCircle), to: '/chat' },
    { title: 'core.navigation.inbox', icon: markRaw(Inbox), to: '/inbox' },
    { title: 'core.navigation.reminders', icon: markRaw(Bell), to: '/today-reminders' },
    { header: 'core.navigation.groups.aiAssistants' },
    { title: 'core.navigation.platforms', icon: markRaw(Bot), to: '/platforms' },
    { title: 'core.navigation.persona', icon: markRaw(Heart), to: '/persona' },
    { title: 'core.navigation.config', icon: markRaw(SlidersHorizontal), to: '/config' },
    { header: 'core.navigation.groups.companyAssets' },
    { title: 'core.navigation.knowledgeBase', icon: markRaw(BookSearch), to: '/knowledge-base' },
    { title: 'core.navigation.memory', icon: markRaw(Brain), to: '/memory' },
    { header: EXTENSION_GROUP_KEY, collapsible: true, groupToggle: true },
    { title: 'core.navigation.cron', icon: markRaw(Clock3), to: '/cron' },
    { title: 'core.navigation.extension', icon: markRaw(Puzzle), to: '/extension' },
    ...pluginViews,
    { header: 'core.navigation.groups.systemFunctions' },
    { title: 'core.navigation.data', icon: markRaw(Database), to: '/data' },
    { title: 'core.navigation.settings', icon: markRaw(Settings), to: '/settings' },
  ];
}
