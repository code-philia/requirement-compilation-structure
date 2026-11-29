"""Shared, evidence-backed assignment of pages and actions to existing leaves."""

import hashlib
import json

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.utils.files import read_artifact


ARTIFACT = 'ui_work.json'


def build_inventory(raw, evidence):
    tree = RequirementTree(raw)
    entries = {}
    linked = {}
    for link in evidence.get('links', []):
        state = evidence['states'][evidence['capture_states'][link['capture_id']]]
        linked.setdefault(state['page'], set()).add(link['node_id'])

    def candidates(requirements):
        return [leaf for leaf in tree.leaves if leaf in requirements]

    def add_menu(items, parents=()):
        for item in items:
            label = item.get('label', '')
            trail = (*parents, label)
            page_id = item.get('page')
            if page_id or (item.get('kind') == 'page' and not item.get('children')):
                digest = hashlib.sha256(json.dumps([trail, page_id], ensure_ascii=False).encode()).hexdigest()[:16]
                identity = str(item.get('id') or digest)
                if 'menu:' + identity in entries:
                    identity += ':' + digest
                page = evidence.get('pages', {}).get(page_id, {})
                refs = sorted(linked.get(page_id, ()))
                owners = candidates(refs)
                entries['menu:' + identity] = {'kind':'menu', 'label':label, 'menu_path':list(trail),
                    'source_page':page_id, 'observed_route':page.get('route'), 'owner':owners[0] if len(owners)==1 else None,
                    'candidates':owners, 'requirements':refs, 'source_refs':['reference/ui/pages.json', *refs]}
            add_menu(item.get('children') or [], trail)

    add_menu(evidence.get('menu', []))
    menu_pages = {entry['source_page'] for entry in entries.values()}
    for page_id, page in evidence.get('pages', {}).items():
        if page_id in menu_pages or not (refs := sorted(linked.get(page_id, ()))):
            continue
        owners = candidates(refs)
        entries['page:' + page_id] = {'kind':'page', 'label':page.get('title'), 'source_page':page_id,
            'observed_route':page.get('route'), 'owner':owners[0] if len(owners)==1 else None,
            'candidates':owners, 'requirements':refs, 'source_refs':['reference/ui/pages.json', *refs]}
    return {'leaves':tree.leaves, 'entries':entries}


def apply_assignments(inventory, assignments):
    entries = inventory['entries']
    warnings = []
    for assignment in assignments:
        if not isinstance(assignment, dict):
            warnings.append({'issue':'Expected an assignment object.'})
            continue
        identity, owner = assignment.get('id'), assignment.get('owner')
        if not isinstance(identity, str) or not isinstance(owner, str):
            warnings.append({'issue':'Expected string entry and owner IDs.'})
            continue
        identity, owner = identity.strip(), owner.strip()
        if (not identity or owner not in inventory['leaves'] or assignment.get('kind') not in {'menu','page','action'}
                or any(not isinstance(assignment.get(field), list) or any(not isinstance(value, str) or not value.strip()
                    for value in assignment[field]) for field in ('source_refs','actions','server_actions'))
                or not assignment['source_refs']):
            warnings.append({'id':identity, 'issue':'Supply an existing leaf ID and concrete source refs.'})
            continue
        earlier = entries.get(identity)
        if earlier is None and not identity.startswith('source:'):
            warnings.append({'id':identity, 'issue':'Use an existing entry ID, or source:<stable-id> for prose-only work.'})
            continue
        if earlier is not None and earlier['kind'] != assignment['kind']:
            warnings.append({'id':identity, 'issue':'Preserve the evidence entry kind.'})
            continue
        server_owners = assignment.get('server_owners', {})
        if not isinstance(server_owners, dict) or any(action not in assignment['server_actions']
                or not isinstance(server_owner, str) or server_owner not in inventory['leaves']
                for action, server_owner in server_owners.items()):
            warnings.append({'id':identity, 'issue':'Map only listed server actions to existing leaf IDs.'})
            continue
        entries[identity] = {**(earlier or {}), **assignment, 'id':identity, 'owner':owner}
        if earlier and 'menu_path' in earlier:
            entries[identity]['menu_path'] = earlier['menu_path']
    if warnings:
        inventory.setdefault('assignment_diagnostics', []).extend(warnings)
    return warnings


def frontend_order(tree, inventory):
    preferred = {entry['owner'] for entry in inventory.get('entries', {}).values()
        if entry.get('shared_shell') and entry.get('owner') in tree.leaves}
    if not preferred:
        return list(tree.leaves)
    first = set(preferred)
    for rid in reversed(tree.leaves):
        if rid in first:
            first.update(tree.leaf_dependencies[rid])
    return sorted(tree.leaves, key=lambda rid: rid not in first)


def work_for(inventory, rid):
    return [{'id':identity, **entry} for identity, entry in inventory.get('entries', {}).items()
        if entry.get('owner') == rid]


def server_work_for(inventory, rid):
    result = []
    for identity, entry in inventory.get('entries', {}).items():
        owners = entry.get('server_owners', {})
        actions = [action for action in entry.get('server_actions', []) if owners.get(action, entry.get('owner')) == rid]
        if actions:
            result.append({'id':identity, 'label':entry.get('label'), 'source_refs':entry.get('source_refs', []),
                'ui_owner':entry.get('owner'), 'server_actions':actions})
    return result


def load_work(arc_dir):
    return read_artifact(arc_dir, ARTIFACT) if (arc_dir/ARTIFACT).is_file() else {'entries':{}}
