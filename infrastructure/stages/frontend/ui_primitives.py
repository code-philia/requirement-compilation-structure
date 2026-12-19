"""UI Primitive definition and schema for frontend design.

UI primitives consist of two types:
1. UI Element Primitive: Static structure and data bindings
2. Trigger Primitive: Dynamic interaction behaviors (implemented separately)

This module defines UI Element Primitives with their data obligations.
"""

import re

APP_SHELL_ROOT = "UI-APP-SHELL"


def layout_elements(framework):
    """Return elements of the shared layout, independently of page ownership."""
    shell = framework.get("app_shell")
    if not shell:
        return {}
    elements = framework["elements"]
    children = {}
    for eid, element in elements.items():
        children.setdefault(element.get("parent"), []).append(eid)
    pending = [shell["root"]]
    result = {}
    while pending:
        eid = pending.pop()
        if eid in elements and eid not in result:
            result[eid] = elements[eid]
            pending.extend(reversed(children.get(eid, [])))
    return result


def page_candidates(pages, source, dependencies=(), limit=24):
    """Rank canonical page IDs without sending the entire route inventory."""
    text = str(source).casefold()
    dependencies = set(dependencies)

    def rank(item):
        pid, page = item
        route, name = page["route"].casefold(), page["name"].casefold()
        mentioned = pid.casefold() in text or (route != "/" and route in text)
        return (not mentioned, not (name and name in text),
                not bool(dependencies.intersection(page.get("requirements", []))), pid)

    return dict(sorted(pages.items(), key=rank)[:limit])


def parse_api_binding(mapping: str) -> tuple[str, str, str]:
    """Return API, direction and path. Empty path binds the whole root array."""
    match = re.fullmatch(r"(.+?)\.(input|output)(\[\])?(?:\.(.+))?", mapping)
    if not match:
        return "", "", ""
    aid, direction, array, field = match.groups()
    if array:
        return aid, direction, "[]" + (f".{field}" if field else "")
    return aid, direction, field or ""


# UI Element Primitive Schema
UI_ELEMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {
            "type": "string",
            "description": "Unique UI element identifier, format: UI-<FEATURE>-<TYPE>, e.g., UI-LOGIN-USERNAME-INPUT"
        },
        "type": {
            "type": "string",
            "description": "UI element type: page, container, form, input, button, select, checkbox, radio, table, list, text, heading, link, image, alert, dialog, tabs, card"
        },
        "parent": {
            "type": ["string", "null"],
            "description": "Parent element ID. null for page or shared layout roots"
        },
        "slot": {"type": "string", "description": "Unique region key on a direct child of the shared layout"},
        "mode": {
            "type": "array",
            "items": {"type": "string", "enum": ["user_read", "user_write"]},
            "description": "User interaction mode: [] for structural elements, ['user_read'] for display-only, ['user_write'] for input, ['user_read', 'user_write'] for editable display"
        },
        "component": {
            "type": "object",
            "properties": {
                "library": {"type": "string", "description": "Component library: arco, html, custom"},
                "name": {"type": "string", "description": "Component name from the library"}
            },
            "description": "Frontend component specification"
        },
        "prop": {
            "type": "object",
            "description": "Static properties: label, placeholder, options, style, etc. These are FIXED values, not dynamic data"
        },
        "data": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "var": {"type": "string", "description": "Frontend variable name, e.g., 'username', 'searchResults'"},
                    "dtype": {"type": "string", "enum": ["string", "integer", "number", "boolean", "array", "object", "null"]},
                    "constraints": {"type": "array", "items": {"type": "string"}, "description": "Data constraints: non-empty, length, format, etc."}
                },
                "required": ["var", "dtype"]
            },
            "description": "Dynamic data bindings. Filled in Phase 2 (Obligation Propagation)"
        },
        "created_by": {
            "type": "string",
            "description": "Requirement ID that created this element"
        }
    },
    "required": ["id", "type", "parent", "mode"],
    "additionalProperties": False
}

# Page Schema
PAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {
            "type": "string",
            "description": "Unique page identifier, format: PAGE-<NAME>, e.g., PAGE-LOGIN, PAGE-CUSTOMER-LIST"
        },
        "name": {
            "type": "string",
            "description": "Human-readable page name"
        },
        "route": {
            "type": "string",
            "description": "URL route path, e.g., /login, /customers, /orders/:id"
        },
        "root": {
            "type": "string",
            "description": "Root element ID of this page"
        },
        "requirements": {
            "type": "array",
            "items": {"type": "string"},
            "description": "List of requirement IDs associated with this page"
        },
        "layout": {"type": "string", "description": "Optional shared layout root ID"}
    },
    "required": ["id", "name", "route", "root"],
    "additionalProperties": False
}


ROOT_TYPES = ("page", "layout")
ROOT_RULE = ("Only page and layout roots have parent=null. For nested containers preserve parent, "
             "use type=container and put rendering details in component. Check all siblings too.")


def validate_ui_element(element: dict) -> None:
    """Validate a single UI element against the schema."""
    required_fields = ["id", "type", "parent", "mode"]
    for field in required_fields:
        if field not in element:
            raise ValueError(f"UI element missing required field: {field}")

    # Validate mode
    valid_modes = ("user_read", "user_write")
    modes = element["mode"]
    if not isinstance(modes, list) or any(mode not in valid_modes for mode in modes):
        raise ValueError(f"Element {element['id']} mode must list user_read or user_write")
    for field in ("prop", "component"):
        if field in element and not isinstance(element[field], dict):
            raise ValueError(f"Element {element['id']} {field} must be an object")
    if element["parent"] is not None and (
        not isinstance(element["parent"], str) or not element["parent"].strip()
    ):
        raise ValueError(f"Element {element['id']} parent must be an element ID or null")

    # Validate parent reference
    root_type = element["type"] in ROOT_TYPES
    if not root_type and element["parent"] is None:
        raise ValueError(f"Non-page element {element['id']} must have a parent")

    if root_type and element["parent"] is not None:
        raise ValueError(f"{element['id']}.type: {ROOT_RULE}")
    if "slot" in element and (not isinstance(element["slot"], str) or not element["slot"].strip()):
        raise ValueError(f"Element {element['id']} slot must be a nonempty shared region key")


def validate_page(page: dict) -> None:
    """Validate a single page against the schema."""
    required_fields = ["id", "name", "route", "root"]
    for field in required_fields:
        if field not in page:
            raise ValueError(f"Page missing required field: {field}")

    # Validate route format
    if not isinstance(page["route"], str) or not page["route"].startswith("/"):
        raise ValueError(f"Page route must start with '/': {page['route']}")


def _menu_labels(element):
    """Recognize a repeated literal navigation menu without conflating page-local controls."""
    props = element.get("prop", {})
    if element.get("type") not in ("menu", "nav", "navigation") or not isinstance(props, dict):
        return ()
    items = props.get("items", [])
    if not isinstance(items, list):
        return ()
    names = [item.get("label") if isinstance(item, dict) else item for item in items]
    labels = {name.strip() for name in names if isinstance(name, str) and name.strip()}
    return tuple(sorted(labels)) if len(labels) >= 3 else ()


def validate_ui_framework(framework: dict, requirements: dict) -> dict:
    """Validate the entire UI framework structure.

    Returns:
        Validation report with errors and warnings
    """
    errors = []
    warnings = []

    elements = framework.get("elements", {})
    shell = framework.get("app_shell") or {}
    shell_root = shell.get("root")
    if shell and (shell_root != APP_SHELL_ROOT or elements.get(shell_root, {}).get("type") != "layout"):
        errors.append({"type": "invalid_app_shell", "expected_root": APP_SHELL_ROOT})
    route_layouts = {}
    # Check all pages
    for page_id, page in framework.get("pages", {}).items():
        try:
            validate_page(page)
        except ValueError as e:
            errors.append({"type": "page_validation", "page_id": page_id, "error": str(e)})

        # Check root element exists
        root_id = page.get("root")
        if not isinstance(root_id, str) or root_id not in elements:
            errors.append({"type": "missing_root", "page_id": page_id, "root_id": root_id})
        elif elements[root_id]["type"] != "page":
            errors.append({"type": "invalid_page_root", "page_id": page_id, "root_id": root_id})
        if "layout" in page and (not shell_root or page["layout"] != shell_root):
            errors.append({"type": "invalid_page_layout", "page_id": page_id, "accepted_root": shell_root})
        if shell_root and isinstance(page.get("route"), str):
            route = page["route"].split("?", 1)[0]
            previous = route_layouts.setdefault(route, (page_id, page.get("layout")))
            if previous[1] != page.get("layout"):
                errors.append({"type": "conflicting_route_layout", "route": route,
                               "page_id": page_id, "existing_page_id": previous[0]})

    # Check all elements
    element_ids = elements.keys()
    slots = {}
    for elem_id, elem in elements.items():
        try:
            validate_ui_element(elem)
        except ValueError as e:
            errors.append({"type": "element_validation", "element_id": elem_id, "error": str(e)})
            continue

        # Check parent reference
        parent = elem.get("parent")
        if parent is not None and parent not in element_ids:
            errors.append({"type": "missing_parent", "element_id": elem_id, "parent_id": parent})
        if elem["type"] == "layout" and elem_id != shell_root:
            errors.append({"type": "unregistered_layout", "element_id": elem_id, "accepted_root": shell_root})
        if shell_root and parent == shell_root and not elem.get("slot"):
            errors.append({"type": "missing_layout_slot", "element_id": elem_id,
                           "instruction": "Set slot on the element itself, alongside id and parent."})
        if slot := elem.get("slot"):
            if not shell_root or parent != shell_root:
                errors.append({"type": "invalid_layout_slot", "element_id": elem_id, "accepted_root": shell_root})
            elif slot in slots:
                errors.append({"type": "duplicate_layout_slot", "slot": slot, "element_id": elem_id,
                               "reuse_element_id": slots[slot]})
            else:
                slots[slot] = elem_id
    if shell and not slots:
        errors.append({"type": "empty_app_shell", "root": shell_root})

    known_routes = {page["route"] for page in framework.get("pages", {}).values()
                    if isinstance(page.get("route"), str)}
    shared = layout_elements(framework)
    shared_menus = {labels: eid for eid, elem in shared.items() if (labels := _menu_labels(elem))}
    if shared_menus:
        shared_pages = {page["root"] for page in framework.get("pages", {}).values()
                        if page.get("layout") == shell_root and isinstance(page.get("root"), str)}
        for eid, element in elements.items():
            if eid in shared or not (reuse := shared_menus.get(_menu_labels(element))):
                continue
            ancestors = set()
            current = eid
            while isinstance(current, str) and current in elements and current not in ancestors:
                ancestors.add(current)
                current = elements[current].get("parent")
            if ancestors & shared_pages:
                errors.append({"type": "duplicate_shared_navigation", "element_id": eid, "reuse_element_id": reuse})
    for elem_id, elem in shared.items():
        props = elem.get("prop", {})
        if not isinstance(props, dict) or "target_route" not in props:
            continue
        route = props["target_route"]
        if not isinstance(route, str) or not route.startswith("/") or route.startswith("//"):
            errors.append({"type": "invalid_menu_target", "element_id": elem_id, "route": route})
        elif route not in known_routes:
            warnings.append({"type": "pending_menu_target", "element_id": elem_id, "route": route,
                             "requirement_id": elem.get("created_by")})

    visited = set()
    for elem_id in elements:
        chain = {}
        current = elem_id
        while isinstance(current, str) and current in elements and current not in visited:
            if current in chain:
                cycle = list(chain)[chain[current]:]
                errors.append({"type": "parent_cycle", "element_id": current, "cycle": cycle})
                break
            chain[current] = len(chain)
            current = elements[current].get("parent")
        visited.update(chain)

    # The reserved homepage leaf must own an accepted page, not merely reuse elements
    # on someone else's page.
    homepage = "REQ-L-HOME-01"
    if homepage in requirements and not any(
        homepage in page.get("requirements", [])
        for page in framework.get("pages", {}).values()
    ):
        errors.append(
            {
                "type": "homepage_missing_page",
                "requirement_id": homepage,
                "instruction": "Give the homepage leaf accepted ownership of a page.",
            }
        )

    # Check requirement associations
    for req_id, elem_list in framework.get("requirements", {}).items():
        if req_id not in requirements:
            warnings.append({"type": "unknown_requirement", "requirement_id": req_id})

        for elem_id in elem_list:
            if elem_id not in element_ids:
                errors.append({"type": "missing_element", "requirement_id": req_id, "element_id": elem_id})

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "pages": len(framework.get("pages", {})),
            "elements": len(framework.get("elements", {})),
            "requirements": len(framework.get("requirements", {}))
        }
    }


def build_element_tree(framework: dict, root_id: str, limit=32) -> dict:
    """Build a bounded outline of an existing page, keeping parent IDs intact."""
    elements = framework.get("elements", {})
    if root_id not in elements:
        return {}
    children = {}
    for eid, element in elements.items():
        children.setdefault(element.get("parent"), []).append(eid)
    outline = {root_id: dict(elements[root_id], children=[])}
    pending = [root_id]
    for parent in pending:
        for eid in children.get(parent, []):
            if len(outline) >= limit:
                return outline[root_id]
            outline[eid] = dict(elements[eid], children=[])
            outline[parent]["children"].append(outline[eid])
            pending.append(eid)
    return outline[root_id]
