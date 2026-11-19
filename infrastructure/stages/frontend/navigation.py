"""Keep observed menu, routable pages and page interactions as separate inputs."""


def navigation_plan(evidence):
    routes = {key: {field: page.get(field) for field in ('title', 'route')}
        for key, page in evidence['pages'].items() if page.get('route')}
    menu_pages = set()

    def menu_tree(items):
        entries = []
        for item in items:
            children = menu_tree(item.get('children', []))
            page = item.get('page')
            entry = {key: item[key] for key in ('id', 'label', 'kind') if key in item}
            if page in routes:
                menu_pages.add(page)
                entry['route_id'] = page
            elif page:
                entry['source_page'] = page
            if children:
                entry['children'] = children
            if entry:
                entries.append(entry)
        return entries

    menu = menu_tree(evidence['menu'])
    for key, route in routes.items():
        route['observed_menu_target'] = key in menu_pages
    states = {key: {field: state.get(field) for field in ('page', 'parent', 'kind', 'item')}
        for key, state in evidence['states'].items() if state.get('parent') or state.get('kind') != 'page'}
    return {'menu': menu, 'routes': routes, 'page_states': states,
        'policy': 'Only explicit menu evidence or requirement prose defines menu entries. '
        'Routes opt into menus separately; page states and actions are owned by the page or workflow.'}


def navigation_context(plan, ui):
    pages = ui.get('pages', {})
    return {'menu': plan['menu'], 'full_reference': 'references/navigation/plan.json',
        'routes': {key: route for key, route in plan['routes'].items() if key in pages},
        'page_states': {key: state for key, state in plan['page_states'].items()
            if key in ui.get('states', {})}, 'policy': plan['policy']}
