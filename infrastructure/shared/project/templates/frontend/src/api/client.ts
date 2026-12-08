import { endpoints } from './transport.generated';
import type { ApiId, Requests, Responses } from './transport.generated';

type CallArgs<Id extends ApiId> = {} extends Requests[Id] ? [request?: Requests[Id]] : [request: Requests[Id]];

export function callApi<Id extends ApiId>(id: Id, ...args: CallArgs<NoInfer<Id>>): Promise<Responses[Id]> {
  const endpoint: { method: string; path: string } = endpoints[id];
  const request = (args[0] ?? {}) as {
    params?: Record<string, unknown>;
    query?: Record<string, unknown>;
    body?: unknown;
    headers?: Record<string, string | undefined>;
  };
  const path = endpoint.path.replace(/:([A-Za-z_][A-Za-z_0-9]*)/g, (_, name: string) => {
    const value = request.params?.[name];
    if (typeof value !== 'string' && typeof value !== 'number') {
      throw new Error(`API ${id}: missing path parameter ${name}`);
    }
    return encodeURIComponent(String(value));
  });
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(request.query ?? {})) {
    for (const item of Array.isArray(value) ? value : [value]) {
      if (item != null) query.append(name, typeof item === 'object' ? JSON.stringify(item) : String(item));
    }
  }
  const headers = new Headers();
  for (const [name, value] of Object.entries(request.headers ?? {})) {
    if (value !== undefined) headers.set(name, value);
  }
  const suffix = query.toString();
  const acceptsBody = endpoint.method !== 'GET' && endpoint.method !== 'HEAD';
  return apiRequest<Responses[Id]>(suffix ? `${path}?${suffix}` : path, {
    method: endpoint.method, headers,
    body: acceptsBody && request.body !== undefined ? JSON.stringify(request.body) : undefined,
  });
}

export class HttpError extends Error {
  constructor(public status: number, public body: unknown) { super(`HTTP ${status}`); }
}

export async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has('Content-Type') && !(options.body instanceof FormData)) {
    headers.set('Content-Type', 'application/json');
  }
  const response = await fetch(path, { ...options, headers });
  const body: unknown = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) throw new HttpError(response.status, body);
  return body as T;
}
