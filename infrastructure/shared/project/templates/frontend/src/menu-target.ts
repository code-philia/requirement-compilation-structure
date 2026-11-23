import { generatePath, matchPath } from 'react-router-dom';

export interface MenuRouteTarget {
  routeId: string;
  mode?: string;
  params?: Record<string, string>;
  search?: string;
}

interface RegisteredRoute {
  id: string;
  path: string;
  frameModes?: readonly string[];
}

export function resolveMenuTarget(
  menuId: string,
  bindings: Readonly<Record<string, MenuRouteTarget>>,
  routes: readonly RegisteredRoute[],
): (MenuRouteTarget & { href: string }) | undefined {
  if (!Object.hasOwn(bindings, menuId)) return undefined;
  const target = bindings[menuId];
  const route = routes.find(record => record.id === target.routeId);
  if (!route || (target.mode !== undefined && !route.frameModes?.includes(target.mode))) return undefined;
  try {
    const params = Object.fromEntries(Object.entries(target.params ?? {}).map(([key, value]) => [
      key, key === '*' ? value.split('/').map(encodeURIComponent).join('/') : encodeURIComponent(value),
    ]));
    const path = generatePath(route.path, params);
    if (!path.startsWith('/') || path.startsWith('//') || /[\\?#\u0000-\u0020]/.test(path) ||
        path.split('/').some(segment => /^(?:\.|%2e){1,2}$/i.test(segment)) || !matchPath(route.path, path)) return undefined;
    const query = new URLSearchParams(target.search).toString();
    return { ...target, params, href: query ? `${path}?${query}` : path };
  } catch {
    return undefined;
  }
}

export function resolveMenuPage(
  menuId: string,
  pagePath: string,
  bindings: Readonly<Record<string, MenuRouteTarget>>,
  routes: readonly RegisteredRoute[],
) {
  const concrete = routes.filter(route => route.path !== '*' && route.path !== '/*');
  if (Object.hasOwn(bindings, menuId)) return resolveMenuTarget(menuId, bindings, concrete);
  const route = concrete.find(candidate => candidate.path === pagePath && !/[:*?]/.test(candidate.path));
  return route ? resolveMenuTarget(menuId, { [menuId]: { routeId: route.id } }, concrete) : undefined;
}
