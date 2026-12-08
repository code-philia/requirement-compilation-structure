"""Canonical reusable backend capabilities; derived effects, callers and frontend handoff."""




def roots(graph, rid):
    return list(dict.fromkeys([*graph['requirements'].get(rid, []), *graph['requirement_modules'].get(rid, [])]))


def closure(graph, identities):
    records = {**graph['apis'], **graph['modules']}
    selected, pending = {}, list(identities)
    while pending:
        key = pending.pop()
        if key in selected or key not in records:
            continue
        selected[key] = records[key]
        pending.extend(records[key].get('callees', []))
    return selected
