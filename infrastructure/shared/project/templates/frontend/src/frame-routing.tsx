import type { ComponentPropsWithoutRef } from 'react';
import { useRoutes } from 'react-router-dom';
import { appRoutes, frameModes, routePath } from './navigation';

export function frameRequest(search: string, ownedFrame?: string): { mode: string | null } | null {
  const params = new URLSearchParams(search);
  const markers = Object.entries(frameModes);
  if (!markers.some(([, marker]) => params.has(marker.queryKey)) && ownedFrame === undefined) return null;
  const selected = markers.filter(([, marker]) => {
    const values = params.getAll(marker.queryKey);
    return values.length === 1 && values[0] === marker.queryValue;
  });
  const [match] = selected;
  if (selected.length !== 1 || !match) return { mode: null };
  const [mode, marker] = match;
  if ((ownedFrame !== undefined && ownedFrame !== mode) ||
      markers.some(([, other]) => other.queryKey !== marker.queryKey && params.has(other.queryKey))) return { mode: null };
  return { mode };
}

export function currentOwnedFrame(): string | undefined {
  if (typeof window === 'undefined') return undefined;
  return window.frameElement?.getAttribute('data-app-frame') ?? undefined;
}

export function framePath(routeId: string, mode: string, params?: Record<string, string | null>, search = ''): string {
  const marker = Object.hasOwn(frameModes, mode) ? frameModes[mode] : undefined;
  const route = appRoutes.find(entry => entry.id === routeId);
  if (!marker || !route?.frameModes?.includes(mode)) throw new Error(`Unknown frame route: ${mode}/${routeId}`);
  const path = routePath(routeId, params);
  if (!path.startsWith('/') || path.startsWith('//') || /[\\?#]/.test(path)) {
    throw new Error(`Frame route must be a local pathname: ${routeId}`);
  }
  const query = new URLSearchParams(search);
  for (const configured of Object.values(frameModes)) query.delete(configured.queryKey);
  query.set(marker.queryKey, marker.queryValue);
  return `${path}?${query.toString()}`;
}

type FrameProps = Omit<ComponentPropsWithoutRef<'iframe'>, 'src' | 'srcDoc' | 'title' | 'data-app-frame'> & {
  routeId: string;
  mode: string;
  params?: Record<string, string | null>;
  search?: string;
  title: string;
};

export function EmbeddedPageFrame({ routeId, mode, params, search, title, ...props }: FrameProps) {
  return <iframe {...props} data-app-frame={mode} title={title} srcDoc={undefined}
    src={framePath(routeId, mode, params, search)} />;
}

export function EmbeddedDocument({ mode }: { mode: string | null }) {
  const routes = mode === null ? [] : appRoutes
    .filter(route => route.frameModes?.includes(mode))
    .map(({ path, component: Page }) => ({ path, element: <Page /> }));
  const page = useRoutes([...routes, { path: '*', element: <main role="alert">找不到内嵌页面。</main> }]);
  return <div data-app-embedded-document={mode ?? 'invalid'}>{page}</div>;
}
