import type { Express, NextFunction, Request, Response } from 'express';
import type { createProtectedApi, HttpMethod, SessionContext, AuthorizedContext } from './protected.js';
import type { AuthorizationPolicy } from '../auth/authorization.js';
import { endpoints } from './transport.generated.js';
import type { ApiId, Responses, SuccessStatuses } from './transport.generated.js';

type ProtectedApi = ReturnType<typeof createProtectedApi>;
type Sender<Id extends ApiId> = (status: SuccessStatuses[Id], body: Responses[Id]) => void;
type Handler<Id extends ApiId, Context> =
  (request: Request, response: Response, context: Context, send: Sender<Id>) => unknown;

function sender<Id extends ApiId>(response: Response): Sender<Id> {
  return (status: number, body: unknown) => {
    if (status === 204) response.status(status).end();
    else response.status(status).json(body);
  };
}

function destination(id: ApiId): { method: string; path: string } {
  const endpoint: { method: string; path: string } = endpoints[id];
  return { method: endpoint.method.toLowerCase(), path: endpoint.path };
}

function businessDestination(id: ApiId): { method: HttpMethod; path: string } {
  const { method, path } = destination(id);
  if (method === 'get' || method === 'post' || method === 'put' || method === 'patch' || method === 'delete') {
    return { method, path };
  }
  throw new Error(`Unsupported method for JSON business endpoint: ${id} ${method}`);
}

export function registerEndpoint<Id extends ApiId>(
  api: ProtectedApi, id: Id, handler: Handler<NoInfer<Id>, SessionContext>,
): void {
  const { method, path } = businessDestination(id);
  api[method](path, (request, response, context) => handler(request, response, context, sender<Id>(response)));
}

export function registerAuthorizedEndpoint<Id extends ApiId, Scope>(
  api: ProtectedApi, id: Id, policy: AuthorizationPolicy<Scope>,
  handler: Handler<NoInfer<Id>, AuthorizedContext<NoInfer<Scope>>>,
): void {
  const { method, path } = businessDestination(id);
  api.authorized(method, path, policy,
    (request, response, context) => handler(request, response, context, sender<Id>(response)));
}

export function registerPublicEndpoint<Id extends ApiId>(
  app: Express, id: Id, handler: Handler<NoInfer<Id>, undefined>,
): void {
  const { method, path } = businessDestination(id);
  app[method](path, (request: Request, response: Response, next: NextFunction) => {
    Promise.resolve().then(() => handler(request, response, undefined, sender<Id>(response))).catch(next);
  });
}
