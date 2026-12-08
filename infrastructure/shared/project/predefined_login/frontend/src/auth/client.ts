export interface Principal { id: string; username: string; displayName: string; roles: string[]; bindings: unknown[] }
export interface Session { user: Principal; csrfToken: string }
let csrfToken: string | undefined;
export function setSession(session: Session | null) { csrfToken = session?.csrfToken; }
export class HttpError extends Error {
  constructor(public status: number, public body: unknown) { super(`HTTP ${status}`); }
}
/** Shared transport: cookies authenticate; CSRF authorizes unsafe requests. Never persist bearer tokens. */
export async function apiRequest<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has('Content-Type') && !(options.body instanceof FormData)) headers.set('Content-Type','application/json');
  if (!['GET','HEAD','OPTIONS'].includes((options.method ?? 'GET').toUpperCase()) && csrfToken) headers.set('X-CSRF-Token',csrfToken);
  const response = await fetch(path,{...options,headers,credentials:'same-origin'});
  const body: unknown = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    // A failed login is not an expired application session. Business 403 never logs the user out.
    if (response.status === 401 && path !== '/api/auth/login' && path !== '/api/auth/me') window.dispatchEvent(new Event('app:session-expired'));
    throw new HttpError(response.status,body);
  }
  return body as T;
}
