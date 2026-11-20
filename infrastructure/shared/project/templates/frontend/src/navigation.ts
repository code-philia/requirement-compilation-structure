import type { ComponentType } from 'react';
import { generatePath } from 'react-router-dom';
import { HomePage } from './pages/HomePage';

export interface AppRoute {
  id: string;
  path: string;
  component: ComponentType;
  frameModes?: readonly string[];
}

export interface FrameMode {
  queryKey: string;
  queryValue: string;
}

export const frameModes: Readonly<Record<string, FrameMode>> = {};

export interface MenuEntry {
  id: string;
  label: string;
  routeId?: string;
  children?: readonly MenuEntry[];
}

export const appRoutes: readonly AppRoute[] = [
  { id: 'home', path: '/', component: HomePage },
];

export const appMenu: readonly MenuEntry[] = [
  { id: 'home-menu', label: '首页', routeId: 'home' },
];

export function routePath(id: string, params?: Record<string, string | null>): string {
  const route = appRoutes.find(entry => entry.id === id);
  if (!route) throw new Error(`Unknown application route: ${id}`);
  return generatePath(route.path, params);
}
