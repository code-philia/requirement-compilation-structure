"""Trigger Primitive definition and schema for frontend behavioral design.

Trigger primitives model the dynamic interaction behavior of the frontend,
describing how UI events trigger actions (API calls or local UI updates).
"""


# Trigger Primitive Schema
TRIGGER_PRIMITIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {
            "type": "string",
            "description": "Unique trigger identifier, format: TR-<FEATURE>-<ACTION>, e.g., TR-LOGIN-SUBMIT, TR-CUSTOMER-DELETE"
        },
        "source": {
            "type": "string",
            "description": "UI element ID that emits the event (must exist in UI elements)"
        },
        "event": {
            "type": "string",
            "description": "Interaction event: mount, click, change, submit, focus, blur, etc."
        },
        "guard": {
            "type": ["string", "null"],
            "description": "Optional enabling condition in plain language, e.g., 'form is valid', 'user is logged in'"
        },
        "read": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Frontend variable names consumed by this trigger (from UI element data)"
        },
        "action": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["api", "ui", "navigation"]},
                    "api": {"type": "string", "description": "Backend API ID (for kind=api)"},
                    "ui": {"type": "string", "description": "UI element ID to update (for kind=ui)"},
                    "page": {"type": "string", "description": "Page ID to navigate to (for kind=navigation)"},
                    "description": {"type": "string", "description": "Plain language description of this action"}
                }
            },
            "description": "Ordered array of actions to execute (API calls, UI updates, or navigation)"
        },
        "write": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Frontend variable names updated/produced by this trigger"
        },
        "control_flow_obligations": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Backend API IDs this trigger must call (control-flow obligation)"
        },
        "created_by": {
            "type": "string",
            "description": "Requirement ID that created this trigger"
        }
    },
    "required": ["id", "source", "event", "read", "action", "write"],
    "additionalProperties": False
}


def is_id_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def validate_trigger(trigger: dict, ui_elements: dict, backend_apis: dict, pages: dict) -> None:
    """Validate a single trigger against UI elements and backend APIs."""

    if not isinstance(trigger, dict):
        raise ValueError("Trigger must be an object")
    for field in ("id", "source", "event"):
        value = trigger.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Trigger '{field}' must be a nonempty string")
    for field in ("read", "write"):
        if not is_id_list(trigger.get(field)):
            raise ValueError(f"Trigger '{field}' must be an array of variable names")
    if trigger.get("guard") is not None and not isinstance(trigger["guard"], str):
        raise ValueError("Trigger 'guard' must be text or null")
    if not isinstance(trigger.get("action"), list):
        raise ValueError("Trigger 'action' must be an array")

    # Validate source element exists
    source_id = trigger["source"]
    if source_id not in ui_elements:
        raise ValueError(f"Trigger {trigger['id']} references non-existent UI element: {source_id}")

    # Validate actions
    for idx, action in enumerate(trigger["action"]):
        label = f"Trigger {trigger['id']} action {idx}"
        if not isinstance(action, dict) or action.get("kind") not in ("api", "ui", "navigation"):
            raise ValueError(f"{label} must be an object of kind api, ui or navigation")
        kind = action["kind"]
        targets = {"api": backend_apis} if kind == "api" else {"ui": ui_elements}
        if kind == "navigation":
            targets = {key: records for key, records in (("page", pages), ("ui", ui_elements)) if key in action}
            if not targets:
                raise ValueError(f"{label} needs 'page' (page ID) or 'ui' (element ID); a route in description is insufficient")
        for field, records in targets.items():
            value = action.get(field)
            if not isinstance(value, str) or value not in records:
                raise ValueError(f"{label} has unknown or missing '{field}' target {value!r}")


def validate_trigger_framework(framework: dict, ui_primitives: dict, backend: dict) -> dict:
    """Validate the entire trigger framework structure.

    Returns:
        Validation report with errors and warnings
    """
    errors = []

    ui_elements = ui_primitives.get("elements", {})
    backend_apis = backend.get("apis", {})
    valid_triggers = {}

    # Check all triggers
    for trigger_id, trigger in framework.get("triggers", {}).items():
        try:
            validate_trigger(trigger, ui_elements, backend_apis, ui_primitives.get("pages", {}))
            if trigger["id"] != trigger_id:
                raise ValueError(f"Trigger id {trigger['id']!r} does not match map key {trigger_id!r}")
        except ValueError as e:
            errors.append({"type": "trigger_validation", "trigger_id": trigger_id, "error": str(e)})
        else:
            valid_triggers[trigger_id] = trigger

    # Check requirement associations
    for req_id, trigger_list in framework.get("requirements", {}).items():
        for trigger_id in trigger_list:
            if trigger_id not in framework.get("triggers", {}):
                errors.append({"type": "missing_trigger", "requirement_id": req_id, "trigger_id": trigger_id})

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": [],
        "stats": {
            "triggers": len(framework.get("triggers", {})),
            "requirements": len(framework.get("requirements", {})),
            "api_actions": sum(1 for t in valid_triggers.values()
                              for a in t.get("action", []) if a.get("kind") == "api"),
            "ui_actions": sum(1 for t in valid_triggers.values()
                             for a in t.get("action", []) if a.get("kind") == "ui")
        }
    }


def extract_control_flow_obligations(trigger: dict) -> list[str]:
    """Extract API IDs that this trigger must call (control-flow obligations)."""
    api_ids = []
    actions = trigger.get("action", [])
    if not isinstance(actions, list):
        return api_ids
    for action in actions:
        if isinstance(action, dict) and action.get("kind") == "api" and isinstance(action.get("api"), str):
            api_ids.append(action["api"])
    return api_ids


def verify_obligation_conservation(trigger_framework: dict) -> dict:
    # TODO: Verify frontend control-flow obligations against the backend design.
    return {"status": "TODO", "all_satisfied": True, "issues": [],
            "satisfied_count": 0, "total_count": len(trigger_framework.get("requirements", {}))}
