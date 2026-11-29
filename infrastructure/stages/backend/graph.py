"""Canonical reusable backend capabilities; derived effects, callers and frontend handoff."""

from copy import deepcopy
from pathlib import PurePosixPath
import json

from infrastructure.utils.files import save_json
from infrastructure.stages.backend.transport import CLIENT, SERVER, sync_transport


def empty_graph():
    return {'version': 1, 'apis': {}, 'modules': {}, 'requirements': {}, 'requirement_modules': {}}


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


def refresh_graph(graph, schema):
    """Resolve actual symbols/edges and derive inclusive effects for obligation checks."""
    if set(graph['apis']) & set(graph['modules']):
        raise ValueError('API and module IDs must be distinct')
    records = {**graph['apis'], **graph['modules']}
    symbols = {name + '.' + key for name, entity in schema['entities'].items() for key in entity['fields']}
    routes = {}
    for key, record in records.items():
        session_reads = sorted(set(schema.get('request_session_read', []))) if (
            key in graph['apis'] and record.get('uses_request_session')) else []
        if set(session_reads) - symbols:
            raise ValueError(f'{key}: shared session plan refers to unknown database fields')
        record['request_session_read'] = session_reads
        record['callees'] = list(dict.fromkeys(record.get('callees', [])))
        missing = set(record.get('callees', [])) - graph['modules'].keys()
        if missing:
            raise ValueError(f'{key}: define missing module callees {sorted(missing)} before implementation')
        record['callers'] = []
        for mode in ('read', 'write'):
            direct = sorted(set(record.get('direct_' + mode, [])))
            if set(direct) - symbols:
                raise ValueError(f'{key}: unknown {mode} symbols {sorted(set(direct)-symbols)}; use the completed schema')
            record['direct_' + mode] = direct
            record[mode] = sorted(set(direct) | set(session_reads)) if mode == 'read' else list(direct)
        path = PurePosixPath(record['implementation'])
        if path.is_absolute() or '..' in path.parts or path.parts[:2] != ('backend', 'src') or path.suffix != '.ts':
            raise ValueError(f'{key}: implementation must identify an actual backend/src/*.ts file')
        if key in graph['apis']:
            signature = record['signature']
            method, route = signature['method'], signature['path']
            if method not in {'GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'} or not route.startswith('/api/') or any(c in route for c in '?# \n'):
                raise ValueError(f'{key}: use a data API method/path under /api/')
            if (method, route) in routes:
                raise ValueError(f'{key}: {method} {route} already belongs to {routes[(method,route)]}; reuse/update that API')
            routes[(method, route)] = key
    for key, record in records.items():
        for callee in record.get('callees', []):
            graph['modules'][callee]['callers'].append(key)
    for record in records.values():
        record['callers'] = sorted(set(record['callers']))
    # Monotone union reaches a fixed point even for a source-required recursive helper.
    changed = True
    while changed:
        changed = False
        for record in records.values():
            for mode in ('read','write'):
                values = sorted(set(record[mode]) | {field for child in record.get('callees', []) for field in graph['modules'][child][mode]})
                if values != record[mode]:
                    record[mode], changed = values, True
    for section, kind in (('requirements','apis'), ('requirement_modules','modules')):
        for rid, identities in graph[section].items():
            missing = set(identities) - graph[kind].keys()
            if missing:
                raise ValueError(f'{rid}: undefined {kind} association {sorted(missing)}')
    return graph


def coverage(graph, rid, required):
    records = closure(graph, roots(graph, rid)).values()
    differences = {}
    for mode in ('read', 'write'):
        expected = set(required[mode])
        actual = {field for record in records for field in record.get('direct_' + mode, [])}
        if mode == 'read':
            actual.update(field for record in records for field in record.get('request_session_read', []))
        differences[mode] = {'missing': sorted(expected - actual), 'extra': sorted(actual - expected)}
    return differences


def obligation_mismatches(graph, obligations):
    mismatches = {}
    for rid, required in obligations.items():
        effects = coverage(graph, rid, required)
        if any(delta['missing'] or delta['extra'] for delta in effects.values()):
            mismatches[rid] = effects
    return mismatches


def publish_graph(arc_dir, graph):
    """Only accepted code is discoverable; HTTP and internal operations stay distinct."""
    sync_transport(arc_dir.parent, graph, publish=True)
    save_json(arc_dir / 'backend_graph.json', graph)
    save_json(arc_dir / 'backend_apis.json', graph)
    endpoints = {key: {**deepcopy(record), 'transport': {'id': key, 'server': SERVER, 'client': CLIENT},
        'usage': json.dumps({'input': record['input'], 'output': record['output'],
        'errors': record.get('errors', [])}, ensure_ascii=False)} for key, record in graph['apis'].items()}
    action_capabilities = {}
    for rid, actions in graph.get('action_capabilities', {}).items():
        allowed = set(graph['requirements'].get(rid, [])) & endpoints.keys()
        accepted = {action: linked for action, ids in actions.items()
            if (linked := [identity for identity in ids if identity in allowed])}
        if accepted:
            action_capabilities[rid] = accepted
    save_json(arc_dir / 'backend_endpoints.json', {'apis': endpoints, 'requirements': graph['requirements'],
        'action_capabilities': action_capabilities})
    save_json(arc_dir / 'backend_capabilities.json', {'modules': graph['modules'], 'requirements': graph['requirement_modules']})
    inventory = {'apis': endpoints, 'modules': graph['modules'], 'requirements': graph['requirements'],
        'module_requirements': graph['requirement_modules']}
    save_json(arc_dir.parent / 'backend/src/api/endpoints.json', inventory)
    for kind, filename in (('apis','backend_implementation_files.json'), ('modules','backend_module_implementation_files.json')):
        save_json(arc_dir / filename, {key: record['implementation'] for key, record in graph[kind].items()})
