import type { Express, NextFunction, Request, Response } from 'express';
import { endpoints } from './transport.generated.js';
import type { ApiId, Responses, SuccessStatuses } from './transport.generated.js';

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

export function registerPublicEndpoint<Id extends ApiId>(
  app: Express, id: Id, handler: Handler<NoInfer<Id>, undefined>,
): void {
  const endpoint = destination(id);
  const { path } = endpoint;
  const method = endpoint.method;
  if (method !== 'get' && method !== 'post' && method !== 'put' && method !== 'patch' && method !== 'delete') {
    throw new Error(`Unsupported method for JSON endpoint: ${id} ${method}`);
  }
  app[method](path, (request: Request, response: Response, next: NextFunction) => {
    Promise.resolve().then(() => handler(request, response, undefined, sender<Id>(response))).catch(next);
  });
}

export const registerEndpoint = registerPublicEndpoint;
