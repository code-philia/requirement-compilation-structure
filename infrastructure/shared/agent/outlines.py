"""Small implementation outlines; source evidence remains the behavioral authority."""




def backend_kind(item, identity=''):
    """Kinds are guidance, not an enum gate; older HTTP outlines keep working."""
    explicit = item.get('kind')
    if not explicit and isinstance(item.get('type'), str) and item.get('type') in {'api', 'http', 'endpoint', 'http_api', 'service', 'repository', 'policy', 'workflow', 'validator', 'utility', 'integration', 'module'}:
        explicit = item['type']
    if isinstance(explicit, str) and explicit.strip():
        value = explicit.strip().lower()
        return 'api' if value in {'http', 'endpoint', 'http_api', 'api'} else value
    signature = item.get('signature') or {}
    if item.get('method') or isinstance(signature, dict) and signature.get('method') or identity.lower().startswith(('api-', 'platform-')):
        return 'api'
    return 'capability' if item.get('needs_implementation_refinement') else 'module'


def backend_items(plan, rid):
    """Include shared dependencies once; cycles/unknown hints never reject design."""
    items, selected, pending = plan.get('items', {}), {}, list(plan.get('requirements', {}).get(rid, []))
    while pending:
        identity = pending.pop(0)
        if identity in selected:
            continue
        item = dict(items.get(identity) or {'purpose': identity, 'unresolved_outline_reference': True})
        item['kind'] = backend_kind(item, identity)
        deps = item.get('depends_on', [])
        deps = [deps] if isinstance(deps, str) else list(deps) if isinstance(deps, dict) else deps if isinstance(deps, list) else []
        item['depends_on'] = list(dict.fromkeys(dep for dep in deps if isinstance(dep, str)))
        selected[identity] = item
        pending.extend(dep for dep in item['depends_on'] if dep not in selected)
    return selected
