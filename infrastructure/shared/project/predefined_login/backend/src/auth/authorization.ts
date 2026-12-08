// Shared authorization protocol. Implement the resolver from this application's DB handoff.
// This file defines no business roles, organization fields, policy tables or default grants.
export interface AuthorizationRequest {
  principal: { id: string | number; roles?: readonly string[]; bindings?: readonly unknown[] };
  resource: string;
  action: string;
}

// Scope is mandatory for allowed decisions. Its application-defined value must be applied
// by the handler/repository, e.g. predicates for ownership or organization membership.
export type AuthorizationDecision<Scope> =
  | { allowed: true; scope: Scope }
  | { allowed: false; reason?: string };

export type AuthorizationResolver<Scope> = (
  request: AuthorizationRequest,
) => AuthorizationDecision<Scope> | Promise<AuthorizationDecision<Scope>>;

export interface AuthorizationPolicy<Scope> {
  resource: string;
  action: string;
  resolve: AuthorizationResolver<Scope>;
}
