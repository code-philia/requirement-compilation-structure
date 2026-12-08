// Default business-route wiring: trusted session -> optional policy -> actual handler.
import type { Express, Request, Response, NextFunction, RequestHandler } from 'express';
import type Database from 'better-sqlite3';
import { authenticatedPrincipal, requireSession } from '../auth/runtime.js';
import type { Principal } from '../auth/runtime.js';
import type { AuthorizationPolicy } from '../auth/authorization.js';

export type HttpMethod = 'get' | 'post' | 'put' | 'patch' | 'delete';
export interface SessionContext { principal: Principal }
export interface AuthorizedContext<Scope> extends SessionContext { scope: Scope }
export type SessionHandler = (
  request: Request, response: Response, context: SessionContext,
) => unknown | Promise<unknown>;
export type AuthorizedHandler<Scope> = (
  request: Request, response: Response, context: AuthorizedContext<Scope>,
) => unknown | Promise<unknown>;

export function createProtectedApi(app: Express, connection: Database.Database) {
  const guard = requireSession(connection);
  // app.ts normally authenticated this request already. Standalone registrations still
  // receive the same guard, without querying the account/session twice in normal use.
  const session: RequestHandler = (request, response, next) => {
    if (response.locals.auth) { next(); return; }
    guard(request, response, next);
  };

  function register(method: HttpMethod, path: string, handler: SessionHandler): void {
    app[method](path, session, (request: Request, response: Response, next: NextFunction) => {
      Promise.resolve().then(() => handler(request, response, {
        principal: authenticatedPrincipal(response),
      })).catch(next);
    });
  }

  return {
    // These routes require login only. Use authorized for resource/action restrictions.
    get: (path: string, handler: SessionHandler) => register('get', path, handler),
    post: (path: string, handler: SessionHandler) => register('post', path, handler),
    put: (path: string, handler: SessionHandler) => register('put', path, handler),
    patch: (path: string, handler: SessionHandler) => register('patch', path, handler),
    delete: (path: string, handler: SessionHandler) => register('delete', path, handler),
    authorized<Scope>(method: HttpMethod, path: string, policy: AuthorizationPolicy<Scope>,
      handler: AuthorizedHandler<Scope>): void {
      register(method, path, async (request, response, context) => {
        const decision = await policy.resolve({
          principal: context.principal, resource: policy.resource, action: policy.action,
        });
        if (!decision.allowed) {
          response.status(403).json({ error: 'FORBIDDEN' });
          return;
        }
        // Apply this scope in business SQL/commands; an allowed decision alone does
        // not authorize accessing every row. Load/check record ownership server-side.
        return handler(request, response, { ...context, scope: decision.scope });
      });
    },
  };
}
