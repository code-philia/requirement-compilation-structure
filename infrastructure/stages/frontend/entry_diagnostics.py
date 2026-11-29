"""Report missing wiring without treating static observations as browser acceptance."""

from pathlib import Path
import json
import re
import subprocess
from urllib.parse import urlsplit


PARAMETER = re.compile(r':([A-Za-z_][\w]*)(\?)?')


def inspect_routes(output):
    try:
        completed = subprocess.run(['node', str(Path(__file__).with_name('inspect_routes.cjs')), str(output)],
            capture_output=True, text=True, timeout=5, check=True)
        return json.loads(completed.stdout), None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, 'Static route inspection unavailable; inspect the real route owner or use browser evidence.'


def matches(path, target):
    pattern = []
    for segment in path.strip('/').split('/'):
        parameter = PARAMETER.fullmatch(segment)
        if segment == '*':
            pattern.append(r'(?:/.*)?')
        elif parameter:
            pattern.append(r'(?:/[^/]+)?' if parameter[2] else r'/[^/]+')
        else:
            pattern.append('/' + re.escape(segment))
    return bool(re.fullmatch(''.join(pattern) + '/?', target, re.IGNORECASE))


def diagnose_entries(output, work, plan, backend):
    if not work:
        return {'entries':{}}
    bindings = plan.get('entry_bindings', {})
    has_routes = any(bindings.get(entry.get('owner'), {}).get(entry['id'], {}).get('kind') == 'route'
        for entry in work)
    scan, unavailable = inspect_routes(output) if has_routes else ({}, None)
    routes = scan.get('routes', []) if scan is not None else None
    menu = {item['id']:item for item in (scan or {}).get('menu', [])}
    entries = {}
    for entry in work:
        identity, owner = entry['id'], entry.get('owner')
        result = entries[identity] = {'owner':owner, 'label':entry.get('label'),
            'source_refs':entry.get('source_refs', []), 'issues':[], 'status':'implemented'}
        if entry.get('menu_path'):
            result['menu_path'] = entry['menu_path']
        if entry.get('observed_route'):
            result['observed_route'] = entry['observed_route']
        issues = result['issues']
        if not owner:
            issues.append({'code':'ownership_unresolved'})
            result['status'] = 'unverified'
            continue
        binding = bindings.get(owner, {}).get(identity)
        if not binding:
            issues.append({'code':'frontend_unbound'})
            result['status'] = 'unverified'
            continue
        result['binding'] = {key:binding[key] for key in
            ('kind', 'ui_id', 'target', 'menu_id', 'parameter_sources', 'view_parameters',
                'action_apis', 'page_content', 'behavior_evidence')
            if key in binding}
        if binding.get('disposition') in ('frontend_unimplemented', 'missing_backend', 'insufficient_evidence'):
            issues.append({'code':binding['disposition'], 'evidence':binding.get('evidence', []),
                'source':'agent_report'})
            result['status'] = ('confirmed_missing' if binding['disposition'] != 'insufficient_evidence'
                and binding.get('evidence') else 'unverified')
            continue
        item = plan.get('items', {}).get(binding.get('ui_id'), {})
        if entry['kind'] in {'menu', 'page'} and not binding.get('page_content', '').strip():
            issues.append({'code':'business_page_content_unverified'})
        relative = item.get('implementation_hint')
        if not relative or not (output / relative).resolve().is_relative_to(output / 'frontend/src') or not (output/relative).is_file():
            issues.append({'code':'missing_implementation', 'ui_id':binding.get('ui_id')})
        kind = binding.get('kind')
        if kind == 'route':
            target = binding.get('target', '')
            try:
                pathname = target if routes and any(route['path'] == target for route in routes) else urlsplit(target).path
            except ValueError:
                pathname = ''
            if not pathname.startswith('/') or target.startswith('//'):
                issues.append({'code':'invalid_route_target', 'target':target})
            elif routes is None:
                issues.append({'code':'route_unverified', 'target':target})
                result['status'] = 'unverified'
            else:
                candidates = [route for route in routes if route['path'] == pathname or matches(route['path'], pathname)]
                if not candidates:
                    issues.append({'code':'no_static_route_match', 'target':target})
                    result['status'] = 'unverified'
                else:
                    route = next((route for route in candidates if route['path'] == pathname), candidates[0])
                    keys = {key for key, _ in PARAMETER.findall(route['path'])}
                    if entry['kind'] == 'menu' and (menu_id := binding.get('menu_id')):
                        actual = menu.get(menu_id)
                        if not actual:
                            issues.append({'code':'menu_target_unverified', 'menu_id':menu_id})
                            result['status'] = 'unverified'
                        elif actual['route_id'] != route['id']:
                            issues.append({'code':'menu_route_mismatch', 'menu_id':menu_id,
                                'declared_route_id':route['id'], 'registered_route_id':actual['route_id']})
                            result['status'] = 'confirmed_missing'
                        elif actual.get('mode') and actual['mode'] not in route.get('frame_modes', []):
                            issues.append({'code':'menu_frame_mode_unregistered', 'menu_id':menu_id,
                                'route_id':route['id'], 'mode':actual['mode']})
                            result['status'] = 'confirmed_missing'
                        elif missing := {key for key, optional in PARAMETER.findall(route['path']) if not optional} - set(actual['params']):
                            issues.append({'code':'menu_route_parameters_unbound', 'menu_id':menu_id, 'params':sorted(missing)})
                    elif entry['kind'] == 'menu':
                        issues.append({'code':'menu_target_unverified', 'evidence':binding.get('evidence', [])})
                        result['status'] = 'unverified'
                    if missing := set(route['required_params']) - keys:
                        issues.append({'code':'component_params_missing_from_route', 'route':route['path'], 'params':sorted(missing)})
                    if pathname == route['path'] and (missing := {key for key, optional in PARAMETER.findall(pathname) if not optional}
                            - binding.get('parameter_sources', {}).keys()):
                        issues.append({'code':'unbound_route_parameters', 'params':sorted(missing)})
        elif kind != 'page_action' or not binding.get('target', '').strip():
            issues.append({'code':'frontend_unbound'})
            result['status'] = 'unverified'
        action_apis = binding.get('action_apis', {})
        for action in entry.get('server_actions', []):
            if not action_apis.get(action):
                issues.append({'code':'server_action_unmapped', 'action':action})
            server_owner = entry.get('server_owners', {}).get(action, owner)
            expected = backend.get('action_capabilities', {}).get(server_owner, {}).get(action, [])
            if expected and action_apis.get(action) and set(expected) - set(action_apis[action]):
                issues.append({'code':'published_action_binding_differs', 'action':action,
                    'backend_owner':server_owner, 'published_api_ids':expected})
            if not binding.get('behavior_evidence', {}).get(action):
                issues.append({'code':'action_source_trace_unverified', 'action':action})
        for action, api_ids in action_apis.items():
            for api_id in api_ids:
                api = backend.get('apis', {}).get(api_id)
                implementation = api.get('implementation') if api else None
                if (not implementation or not (output/implementation).resolve().is_relative_to(output/'backend/src')
                        or not (output/implementation).is_file()):
                    issues.append({'code':'api_not_published_or_missing_source', 'action':action, 'api_id':api_id})
        if issues and result['status'] == 'implemented':
            result['status'] = 'unverified'
    return {'entries':entries, 'entries_with_findings':sum(bool(result['issues']) for result in entries.values()),
        'route_inspection_note':unavailable,
        'policy':'Advisory. An implemented status reflects recorded source wiring. Runtime coverage comes from supplied acceptance results.'}
