"""UI Primitive definition and schema for frontend design.

UI primitives consist of two types:
1. UI Element Primitive: Static structure and data bindings
2. Trigger Primitive: Dynamic interaction behaviors (implemented separately)

This module defines UI Element Primitives with their data obligations.
"""

import re


def parse_api_binding(mapping: str) -> tuple[str, str, str]:
    """Split the binding while preserving dots in the primitive ID."""
    match = re.fullmatch(r"(.+?)\.(input|output)\.(.+)", mapping)
    return match.groups() if match else ("", "", "")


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
            "description": "Parent element ID. null for page roots, otherwise must reference an existing element ID"
        },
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
        }
    },
    "required": ["id", "name", "route", "root"],
    "additionalProperties": False
}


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
    if element["type"] != "page" and element["parent"] is None:
        raise ValueError(f"Non-page element {element['id']} must have a parent")

    if element["type"] == "page" and element["parent"] is not None:
        raise ValueError(f"Page element {element['id']} must have parent=null")


def validate_page(page: dict) -> None:
    """Validate a single page against the schema."""
    required_fields = ["id", "name", "route", "root"]
    for field in required_fields:
        if field not in page:
            raise ValueError(f"Page missing required field: {field}")

    # Validate route format
    if not isinstance(page["route"], str) or not page["route"].startswith("/"):
        raise ValueError(f"Page route must start with '/': {page['route']}")


def validate_ui_framework(framework: dict, requirements: dict) -> dict:
    """Validate the entire UI framework structure.

    Returns:
        Validation report with errors and warnings
    """
    errors = []
    warnings = []

    elements = framework.get("elements", {})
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

    # Check all elements
    element_ids = elements.keys()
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


def build_element_tree(framework: dict, root_id: str) -> dict:
    """Build a tree structure starting from a root element.

    Returns:
        Nested dict representing the element hierarchy
    """
    elements = framework.get("elements", {})

    if root_id not in elements:
        return {}

    root = dict(elements[root_id])
    root["children"] = []

    # Find all children
    for elem_id, elem in elements.items():
        if elem.get("parent") == root_id:
            child_tree = build_element_tree(framework, elem_id)
            root["children"].append(child_tree)

    return root
