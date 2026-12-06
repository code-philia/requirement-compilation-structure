"""Trigger Primitive definition and schema for frontend behavioral design.

Trigger primitives model the dynamic interaction behavior of the frontend,
describing how UI events trigger actions (API calls or local UI updates).
"""

import json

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


def validate_trigger(trigger: dict, ui_elements: dict, backend_apis: dict) -> None:
    """Validate a single trigger against UI elements and backend APIs."""

    required_fields = ["id", "source", "event", "read", "action", "write"]
    for field in required_fields:
        if field not in trigger:
            raise ValueError(f"Trigger missing required field: {field}")

    # Validate source element exists
    source_id = trigger["source"]
    if source_id not in ui_elements:
        raise ValueError(f"Trigger {trigger['id']} references non-existent UI element: {source_id}")

    # Validate actions
    for idx, action in enumerate(trigger.get("action", [])):
        if "kind" not in action:
            raise ValueError(f"Trigger {trigger['id']} action {idx} missing 'kind'")

        kind = action["kind"]
        if kind == "api":
            api_id = action.get("api")
            if not api_id:
                raise ValueError(f"Trigger {trigger['id']} API action {idx} missing 'api' field")
            if api_id not in backend_apis:
                raise ValueError(f"Trigger {trigger['id']} references non-existent API: {api_id}")

        elif kind == "ui":
            ui_id = action.get("ui")
            if not ui_id:
                raise ValueError(f"Trigger {trigger['id']} UI action {idx} missing 'ui' field")
            if ui_id not in ui_elements:
                raise ValueError(f"Trigger {trigger['id']} references non-existent UI element: {ui_id}")

        elif kind == "navigation":
            if "page" not in action and "ui" not in action:
                raise ValueError(f"Trigger {trigger['id']} navigation action {idx} needs 'page' or 'ui'")


def validate_trigger_framework(framework: dict, ui_primitives: dict, backend: dict) -> dict:
    """Validate the entire trigger framework structure.

    Returns:
        Validation report with errors and warnings
    """
    errors = []
    warnings = []

    ui_elements = ui_primitives.get("elements", {})
    backend_apis = backend.get("apis", {})

    # Check all triggers
    for trigger_id, trigger in framework.get("triggers", {}).items():
        try:
            validate_trigger(trigger, ui_elements, backend_apis)
        except ValueError as e:
            errors.append({"type": "trigger_validation", "trigger_id": trigger_id, "error": str(e)})

    # Check requirement associations
    for req_id, trigger_list in framework.get("requirements", {}).items():
        for trigger_id in trigger_list:
            if trigger_id not in framework.get("triggers", {}):
                errors.append({"type": "missing_trigger", "requirement_id": req_id, "trigger_id": trigger_id})

    # Check control-flow obligation coverage
    for req_id, trigger_list in framework.get("requirements", {}).items():
        required_apis = set()
        for trigger_id in trigger_list:
            trigger = framework.get("triggers", {}).get(trigger_id)
            if trigger:
                for action in trigger.get("action", []):
                    if action.get("kind") == "api":
                        required_apis.add(action["api"])

        # Compare with backend API requirements
        backend_apis_for_req = set(backend.get("requirements", {}).get(req_id, []))
        missing_apis = backend_apis_for_req - required_apis
        if missing_apis:
            warnings.append({
                "type": "missing_api_calls",
                "requirement_id": req_id,
                "missing_apis": list(missing_apis)
            })

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "triggers": len(framework.get("triggers", {})),
            "requirements": len(framework.get("requirements", {})),
            "api_actions": sum(1 for t in framework.get("triggers", {}).values()
                              for a in t.get("action", []) if a.get("kind") == "api"),
            "ui_actions": sum(1 for t in framework.get("triggers", {}).values()
                             for a in t.get("action", []) if a.get("kind") == "ui")
        }
    }


def extract_control_flow_obligations(trigger: dict) -> list[str]:
    """Extract API IDs that this trigger must call (control-flow obligations)."""
    api_ids = []
    for action in trigger.get("action", []):
        if action.get("kind") == "api" and action.get("api"):
            api_ids.append(action["api"])
    return api_ids


def verify_obligation_conservation(
    trigger_framework: dict,
    ui_primitives: dict,
    backend: dict,
    requirements: dict
) -> dict:
    """Verify that triggers satisfy both data-flow and control-flow obligations.

    Returns:
        Verification report
    """
    issues = []

    for req_id, trigger_ids in trigger_framework.get("requirements", {}).items():
        # Get requirement's control-flow obligations (required APIs)
        required_apis = set(backend.get("requirements", {}).get(req_id, []))

        # Get actual API calls from triggers
        actual_apis = set()
        for trigger_id in trigger_ids:
            trigger = trigger_framework.get("triggers", {}).get(trigger_id)
            if trigger:
                actual_apis.update(extract_control_flow_obligations(trigger))

        # Check control-flow obligation conservation
        missing_apis = required_apis - actual_apis
        extra_apis = actual_apis - required_apis

        if missing_apis:
            issues.append({
                "requirement": req_id,
                "type": "missing_control_flow",
                "missing_apis": list(missing_apis)
            })

        # Extra APIs are acceptable (supporting/optional calls)
        # but we can warn about them
        if extra_apis:
            issues.append({
                "requirement": req_id,
                "type": "extra_control_flow",
                "extra_apis": list(extra_apis),
                "severity": "warning"
            })

    return {
        "all_satisfied": not any(i for i in issues if i.get("severity") != "warning"),
        "issues": issues,
        "satisfied_count": sum(1 for req_id in trigger_framework.get("requirements", {})
                              if not any(i["requirement"] == req_id and i.get("severity") != "warning"
                                        for i in issues)),
        "total_count": len(trigger_framework.get("requirements", {}))
    }
