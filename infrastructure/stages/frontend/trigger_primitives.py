"""Trigger Primitive definition and schema for frontend behavioral design.

Trigger primitives model the dynamic interaction behavior of the frontend,
describing how UI events trigger actions (API calls or local UI updates).
"""


API_ACTION, UI_ACTION, NAVIGATION_ACTION = "api", "ui", "navigation"
ACTION_KINDS = (API_ACTION, UI_ACTION, NAVIGATION_ACTION)
ACTION_RULE = ("Allowed action kinds: " + ", ".join(ACTION_KINDS) +
               ". Validation uses guard or a ui action with a real ui target. "
               "Show errors, stay on the page and skip requests on invalid input.")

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
                    "kind": {"type": "string", "enum": list(ACTION_KINDS)},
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

    invalid = [f"triggers.{trigger['id']}.action[{idx}].kind" for idx, action in enumerate(trigger["action"])
               if not isinstance(action, dict) or action.get("kind") not in ACTION_KINDS]
    if invalid:
        raise ValueError(f"{', '.join(invalid)}: {ACTION_RULE}")
    for idx, action in enumerate(trigger["action"]):
        label = f"triggers.{trigger['id']}.action[{idx}]"
        kind = action["kind"]
        targets = {"api": backend_apis} if kind == API_ACTION else {"ui": ui_elements}
        if kind == NAVIGATION_ACTION:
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


def shared_coverage(framework, backend, rid, tid):
    """A published event can cover local calls without assigning its owner's other reads."""
    trigger = framework["triggers"].get(tid, {})
    owner = trigger.get("created_by")
    if not owner or owner == rid or tid not in framework["requirements"].get(owner, ()):
        return []
    calls = set(extract_control_flow_obligations(trigger))
    covered = calls.intersection(backend["requirements"].get(rid, ()))
    if not covered or not calls.issubset(backend["requirements"].get(owner, ())):
        return []
    # Never hide an unrelated mutation or an unknown effect behind a reuse link.
    if any(backend["apis"].get(aid, {}).get("data_obligation", {}).get("write") != []
           for aid in calls - covered):
        return []
    return sorted(covered)


def scoped_triggers(framework, backend, rid):
    """Project linked events for implementation and review, leaving published actions intact."""
    result = {}
    for tid in framework["requirements"].get(rid, []):
        trigger = framework["triggers"].get(tid)
        if not trigger:
            continue
        covered = shared_coverage(framework, backend, rid, tid)
        if covered and set(covered) != set(extract_control_flow_obligations(trigger)):
            actions = [a for a in trigger["action"] if a["kind"] == API_ACTION and a["api"] in covered]
            trigger = {**trigger, "mode": "reuse_only", "action": actions,
                       "control_flow_obligations": [a["api"] for a in actions]}
        result[tid] = trigger
    return result


def verify_obligation_conservation(framework, backend, tree, owners=None):
    """Check linked actions against declared API obligations, never against their own summary."""
    issues = []
    definitions = framework.get("triggers", {})
    selected = tree.leaves if owners is None else sorted(owners)
    for rid in selected:
        linked = framework.get("requirements", {}).get(rid)
        required = backend.get("requirements", {}).get(rid)
        if required is None or linked is None:
            issues.append({"type": "missing_trigger_context", "requirement": rid,
                           "missing": "backend declaration" if required is None else "trigger associations"})
            continue
        calls = set()
        for tid in linked:
            trigger = definitions.get(tid, {})
            actual = extract_control_flow_obligations(trigger)
            if not trigger or actual != trigger.get("control_flow_obligations"):
                issues.append({"type": "invalid_trigger_obligations", "requirement": rid, "trigger": tid})
            calls.update(shared_coverage(framework, backend, rid, tid) or actual)
        if unexpected := calls - set(required):
            issues.append({"type": "unassigned_api_actions", "requirement": rid, "apis": sorted(unexpected)})
        if missing := set(required) - calls:
            issues.append({"type": "missing_api_actions", "requirement": rid, "apis": sorted(missing),
                           "instruction": "Link existing triggers or supply missing actions on the correct event."})
        for sid in tree.own_steps[rid]:
            ids = framework.get("steps", {}).get(sid)
            if not is_id_list(ids) or set(ids) - set(linked):
                issues.append({"type": "invalid_step_triggers", "requirement": rid, "step": sid})
                continue
            # A view can use already loaded data. A persistent mutation needs an
            # action reachable from this step, even if another step calls its API.
            step = backend.get("step_obligations", {}).get(rid, {}).get(sid)
            if step and step.get("write"):
                apis = {aid for tid in ids for aid in extract_control_flow_obligations(definitions.get(tid, {}))}
                writes = {field for aid in apis.intersection(required) for field in
                          backend["apis"].get(aid, {}).get("data_obligation", {}).get("write", [])}
                if missing := set(step["write"]) - writes:
                    issues.append({"type": "missing_step_writes", "requirement": rid, "step": sid,
                                   "fields": sorted(missing), "linked_apis": sorted(apis),
                                   "instruction": "Link the mutation event to this step. Do not invent API effects."})
    passed = len(selected) - len({issue["requirement"] for issue in issues})
    return {"status": "PARTIAL" if issues else "GREEN", "scope": "design_propagation",
            "all_satisfied": not issues, "issues": issues, "satisfied_count": passed,
            "total_count": len(selected)}
