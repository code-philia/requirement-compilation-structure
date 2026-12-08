import type { AuthorizationPolicy } from './authorization.js';
import { authorizationData } from './authorization-data.generated.js';

type Scope = 'all' | 'own' | 'unit' | 'unit_tree' | 'assigned';
type Rule = { readonly scope: Scope; readonly effect: 'allow' | 'deny' };
type PolicyRow = Rule & { readonly role: string; readonly resource: string; readonly action: string };
type Membership = { role: string; unit?: string };
type StaticMembership = { readonly subject: string; readonly role: string; readonly unit: string };

export interface RecordAuthorizationFacts {
  owner?: string | number | null;
  unit?: string | null;
  assignee?: string | number | null;
}

export interface MatrixScope {
  readonly unrestricted: boolean;
  /** Pass trusted persisted record facts, or validated proposed facts on create. */
  allows(record: RecordAuthorizationFacts): boolean;
}

export type MatrixPrincipal = {
  id: string | number;
  roles?: readonly string[];
  bindings?: readonly unknown[];
};

const roles = new Set<string>(authorizationData.roles);
const resources = new Set<string>(authorizationData.resources);
const actions = new Set<string>(authorizationData.actions);
const units = new Set<string>(authorizationData.units);
const globalRoles = new Set<string>(authorizationData.globalRoles);
const parents = new Map<string, string>(authorizationData.hierarchy);
const policies = new Map<string, PolicyRow[]>();
for (const row of authorizationData.policies as readonly PolicyRow[]) {
  const key = JSON.stringify([row.resource, row.action]);
  const rules = policies.get(key);
  if (rules) rules.push(row);
  else policies.set(key, [row]);
}

function memberships(principal: MatrixPrincipal): Membership[] {
  const bindings: Membership[] = [];
  for (const binding of principal.bindings ?? []) {
    if (typeof binding === 'string' && roles.has(binding)) bindings.push({ role: binding });
    if (binding && typeof binding === 'object' && 'role' in binding
        && typeof binding.role === 'string' && roles.has(binding.role)) {
      const unit = 'unit' in binding && typeof binding.unit === 'string' && units.has(binding.unit)
        ? binding.unit : undefined;
      bindings.push({ role: binding.role, unit });
    }
  }
  for (const role of principal.roles ?? []) {
    if (roles.has(role) && !bindings.some(binding => binding.role === role)) bindings.push({ role });
  }
  for (const binding of authorizationData.memberships as readonly StaticMembership[]) {
    if (binding.subject === String(principal.id)) bindings.push({ role: binding.role, unit: binding.unit });
  }
  return bindings;
}

function withinUnit(recordUnit: string, ancestor: string): boolean {
  if (!units.has(recordUnit)) return false;
  for (let current: string | undefined = recordUnit; current !== undefined; current = parents.get(current)) {
    if (current === ancestor) return true;
  }
  return false;
}

function matches(scope: Scope, subject: string, unit: string | undefined, record: RecordAuthorizationFacts): boolean {
  switch (scope) {
    case 'all': return true;
    case 'own': return record.owner != null && String(record.owner) === subject;
    case 'assigned': return record.assignee != null && String(record.assignee) === subject;
    case 'unit': return unit !== undefined && record.unit === unit;
    case 'unit_tree': return unit !== undefined && record.unit != null && withinUnit(record.unit, unit);
  }
}

function missingFacts(scope: Scope, record: RecordAuthorizationFacts): boolean {
  switch (scope) {
    case 'all': return false;
    case 'own': return record.owner === undefined;
    case 'assigned': return record.assignee === undefined;
    case 'unit':
    case 'unit_tree': return record.unit === undefined;
  }
}

/** Resolve a resource/action once, then apply its scope to the actual records. */
export function resolveMatrixScope(principal: MatrixPrincipal, resource: string, action: string): MatrixScope | null {
  if (!resources.has(resource) || !actions.has(action)) return null;
  const bindings = memberships(principal);
  const rules = (policies.get(JSON.stringify([resource, action])) ?? []).flatMap(row =>
    bindings.filter(binding => binding.role === row.role &&
      (binding.unit !== undefined || (row.scope !== 'unit' && row.scope !== 'unit_tree')))
      .map(binding => ({ scope: row.scope, effect: row.effect, unit: binding.unit })),
  );
  if (bindings.some(binding => globalRoles.has(binding.role))) {
    rules.push({ scope: 'all', effect: 'allow', unit: undefined });
  }
  const allow = rules.filter(rule => rule.effect === 'allow');
  const deny = rules.filter(rule => rule.effect === 'deny');
  if (!allow.length || deny.some(rule => rule.scope === 'all')) return null;
  const subject = String(principal.id);
  return {
    unrestricted: allow.some(rule => rule.scope === 'all') && !deny.length,
    allows: record => allow.some(rule => matches(rule.scope, subject, rule.unit, record))
      && !deny.some(rule => missingFacts(rule.scope, record) || matches(rule.scope, subject, rule.unit, record)),
  };
}

/**
 * Use with createProtectedApi(...).authorized. Set scoped:true only when the
 * handler actually enforces scope.allows on every returned or mutated record.
 */
export function matrixPolicy(resource: string, action: string, options: { scoped?: boolean } = {}): AuthorizationPolicy<MatrixScope> {
  return {
    resource,
    action,
    resolve: ({ principal }) => {
      const scope = resolveMatrixScope(principal, resource, action);
      if (!scope || (!scope.unrestricted && !options.scoped)) {
        return { allowed: false, reason: 'NO_AUTHORIZED_SCOPE' };
      }
      return { allowed: true, scope };
    },
  };
}
