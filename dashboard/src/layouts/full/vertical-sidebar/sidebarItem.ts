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
  Heart,
  Puzzle,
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
export function customWorkbenchItem(apps: CustomWorkbenchApp[]): menu {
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

export const SYSTEM_GROUP_KEY = 'core.navigation.groups.system';
export const EXTENSION_GROUP_KEY = 'core.navigation.groups.extension';
export const SYSTEM_FUNCTIONS_GROUP_KEY = 'core.navigation.groups.systemFunctions';

// 注意：这个文件现在包含i18n键值而不是直接的文本
// 在组件中使用时需要通过t()函数进行翻译
// 所有键名都使用 core.navigation.* 格式
const sidebarItem: menu[] = [
  {
    header: SYSTEM_GROUP_KEY,
  },
  {
    title: 'core.navigation.welcome',
    icon: markRaw(House),
    to: '/welcome',
  },
  {
    title: 'core.navigation.chat',
    icon: 'mdi-chat',
    to: '/chat',
  },
  {
    title: 'core.navigation.inbox',
    icon: markRaw(Inbox),
    to: '/inbox',
  },
  {
    title: 'core.navigation.reminders',
    icon: markRaw(Bell),
    to: '/today-reminders',
  },
  {
    title: 'core.navigation.platforms',
    icon: markRaw(Bot),
    to: '/platforms',
  },
  {
    header: EXTENSION_GROUP_KEY,
    collapsible: true,
    groupToggle: true,
  },
  {
    title: 'core.navigation.persona',
    icon: markRaw(Heart),
    to: '/persona'
  },
  {
    title: 'core.navigation.knowledgeBase',
    icon: markRaw(BookSearch),
    to: '/knowledge-base',
  },
  {
    title: 'core.navigation.cron',
    icon: markRaw(Clock3),
    to: '/cron'
  },
  {
    title: 'core.navigation.memory',
    icon: markRaw(Brain),
    to: '/memory',
  },
  {
    header: SYSTEM_FUNCTIONS_GROUP_KEY,
  },
  {
    title: 'core.navigation.config',
    icon: markRaw(SlidersHorizontal),
    to: '/config',
  },
  {
    title: 'core.navigation.extension',
    icon: markRaw(Puzzle),
    to: '/extension',
  },
  {
    title: 'core.navigation.data',
    icon: markRaw(Database),
    to: '/data'
  },
];

export default sidebarItem;
