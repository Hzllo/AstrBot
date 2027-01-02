import type { ThemeTypes } from '@/types/themeTypes/ThemeType';

const PurpleTheme: ThemeTypes = {
  name: 'PurpleTheme',
  dark: false,
  variables: {
    'border-color': '#728AA5',
    'medium-emphasis-opacity': 0.8,
    'carousel-control-size': 10
  },
  colors: {
    primary: '#075EC9',
    secondary: '#073F7C',
    info: '#0076A9',
    success: '#067959',
    accent: '#F6AD16',
    warning: '#B86B00',
    error: '#B53743',
    lightprimary: '#EAF4FF',
    lightsecondary: '#F1F6FD',
    lightsuccess: '#E4F8F0',
    lighterror: '#FEF0F2',
    lightwarning: '#FFF7E5',
    primaryText: '#102C51',
    secondaryText: '#455F7E',
    darkprimary: '#073F7C',
    darksecondary: '#0C325C',
    borderLight: '#C3D8EF',
    border: '#D9E5F2',
    inputBorder: '#728AA5',
    containerBg: '#F4F9FF',
    surface: '#FFFFFF',
    'on-surface': '#234362',
    'on-background': '#102C51',
    'on-surface-variant': '#fff',
    facebook: '#4267b2',
    twitter: '#1da1f2',
    linkedin: '#0e76a8',
    gray100: '#fafafacc',
    primary200: '#90caf9',
    secondary200: '#8cc4e1',
    background: '#F4F8FF',
    overlay: '#ffffffaa',
    codeBg: '#EAF1FA',
    preBg: '#F2F6FC',
    code: '#153452',
    chatMessageBubble: '#E1EEFF',
    mcpCardBg: '#F1F6FD',
  }
};

export { PurpleTheme };
