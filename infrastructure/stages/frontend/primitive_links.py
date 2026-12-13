"""Consumer links and scoped edits over existing UI and trigger primitives."""

from copy import deepcopy

from infrastructure.shared.agent import AgentTool
from infrastructure.utils.files import save_json
from .trigger_primitives import validate_trigger, validate_trigger_framework, extract_control_flow_obligations
from .ui_primitives import layout_elements, parse_api_binding, validate_ui_element


def refresh_ui_flows(ui, backend):
    """Recompute requirement snapshots from the latest shared element definitions."""
    from .obligation_propagator import UIObligationPropagator

    for owner, analysis in ui.get("obligations", {}).items():
        elements = {eid: ui["elements"][eid] for eid in ui["requirements"].get(owner, []) if eid in ui["elements"]}
        # Implementation-time edits may supply only the API inventory. Retain
        # unbound calls (session guards etc.) when refreshing a binding snapshot.
        previous = analysis.get("requirement_data_flow", {})
        previous_calls = previous.get("api_calls", {})
        api_ids = set(backend.get("requirements", {}).get(owner, previous_calls))
        api_ids.update(parse_api_binding(mapping)[0] for element in elements.values()
                       for mapping in element.get("api_mapping", {}).values())
        apis = {aid: backend["apis"][aid] for aid in api_ids if aid in backend["apis"]}
        analysis["requirement_data_flow"] = UIObligationPropagator._summarize_flow(elements.values(), apis)
        inherited = backend.get("inherited_obligations", {}).get(owner, previous.get("inherited_obligations"))
        if inherited:
            analysis["requirement_data_flow"]["inherited_obligations"] = deepcopy(inherited)
        analysis["element_obligations"] = {
            eid: {key: deepcopy(element.get(key, {} if key.endswith("mapping") else []))
                  for key in ("data", "user_read", "user_write", "api_mapping", "db_mapping")}
            for eid, element in elements.items()}


def frontend_consumers(tree, ui, triggers, rid, extra_trigger_ids=()):
    """Recall a bounded set of direct consumers for model context."""
    elements = set(ui.get("requirements", {}).get(rid, []))
    trigger_ids = set(triggers.get("requirements", {}).get(rid, [])) | set(extra_trigger_ids)
    definitions = triggers.get("triggers", {})
    apis = {action["api"] for tid in trigger_ids for action in definitions.get(tid, {}).get("action", [])
            if action.get("kind") == "api" and action.get("api")}
    apis.update(parse_api_binding(mapping)[0] for eid in elements
                for mapping in ui.get("elements", {}).get(eid, {}).get("api_mapping", {}).values())
    direct_owners = {owner for owner, ids in ui.get("requirements", {}).items() if elements.intersection(ids)}
    owners = set(direct_owners)
    related_triggers = {}
    for owner, ids in triggers.get("requirements", {}).items():
        for tid in ids:
            trigger = definitions.get(tid, {})
            used = {action.get("api") for action in trigger.get("action", []) if action.get("kind") == "api"}
            if tid in trigger_ids or trigger.get("source") in elements:
                direct_owners.add(owner)
                owners.add(owner)
                related_triggers[tid] = trigger
            elif apis & used:
                owners.add(owner)
                related_triggers[tid] = trigger
    owners.discard(rid)
    selected = sorted(owners, key=lambda owner: (owner not in direct_owners, owner))[:6]
    requirements = {owner: {key: value if key in {"requirement_id", "requirement_name"} else str(value)[:1200]
                            for key, value in tree.design_source(owner).items()} for owner in selected}
    selected_triggers = sorted(related_triggers, key=lambda tid: (
        tid not in trigger_ids and related_triggers[tid].get("source") not in elements, tid))[:16]
    return {"requirements": requirements,
            "triggers": {tid: related_triggers[tid] for tid in selected_triggers},
            "instruction": "Preserve these consumers when changing shared UI, state, API clients or triggers. "
                           "Update affected call sites together using the supplied contracts."}


class FrontendLinks:
    """Update shared definitions in place and report every existing consumer to the host."""

    def __init__(self, tree, ui, triggers, apis, arc_dir):
        self.tree, self.ui, self.triggers = tree, ui, triggers
        self.apis, self.arc_dir = apis, arc_dir
        self.changes = []

    def tools(self, rid):
        def update(kind, primitive_id, changes, reason):
            collection = self.ui["elements"] if kind == "ui" else self.triggers["triggers"]
            if kind not in {"ui", "trigger"} or primitive_id not in collection:
                raise ValueError("Choose an existing UI or trigger primitive")
            allowed = ({"prop", "data", "user_read", "user_write", "api_mapping", "db_mapping"}
                       if kind == "ui" else {"guard", "read", "action", "write"})
            if not reason.strip() or not changes or changes.keys() - allowed:
                raise ValueError(f"Supply a reason and a partial update using {sorted(allowed)}")
            previous = collection[primitive_id]
            shell = self.ui.get("app_shell") or {}
            if shell:
                edited_id = previous.get("source") if kind == "trigger" else primitive_id
                if edited_id in layout_elements(self.ui) and rid not in shell.get("edits", {}):
                    raise ValueError("This requirement reuses the shared layout. Update it through a layout contributor.")
            candidate = {**previous, **deepcopy(changes)}
            if kind == "trigger":
                validate_trigger(candidate, self.ui["elements"], self.apis, self.ui.get("pages", {}))
                candidate["control_flow_obligations"] = extract_control_flow_obligations(candidate)
            else:
                validate_ui_element(candidate)
                for key in ("prop", "api_mapping", "db_mapping"):
                    if key in changes and not isinstance(changes[key], dict):
                        raise ValueError(f"{key} must be an object")
                for key in ("data", "user_read", "user_write"):
                    if key in changes and not isinstance(changes[key], list):
                        raise ValueError(f"{key} must be an array")
                variables = {item["var"] for item in candidate.get("data", []) if isinstance(item, dict) and "var" in item}
                if any(not isinstance(value, str) or value not in variables
                       for key in ("user_read", "user_write") for value in candidate.get(key, [])):
                    raise ValueError("Read/write variables must be declared in data")
                from .obligation_propagator import UIObligationPropagator
                for mapping in candidate.get("api_mapping", {}).values():
                    if not isinstance(mapping, str) or not UIObligationPropagator._api_field_schemas(mapping, self.apis):
                        raise ValueError(f"Unknown API field binding {mapping!r}")
            if candidate == previous:
                return {"status": "unchanged"}
            trigger_ids = {primitive_id} if kind == "trigger" else {
                tid for tid, trigger in self.triggers["triggers"].items()
                if trigger.get("source") == primitive_id or any(action.get("ui") == primitive_id
                                                               for action in trigger.get("action", []))}
            owners = {owner for owner, ids in self.triggers["requirements"].items() if trigger_ids & set(ids)}
            if kind == "ui":
                owners.update(owner for owner, ids in self.ui["requirements"].items() if primitive_id in ids)
            previous.update(candidate)
            change = {"by": rid, "kind": kind, "primitive_id": primitive_id, "fields": sorted(changes),
                      "reason": reason, "affected_requirements": sorted(owners)}
            self.changes.append(change)
            artifact = self.ui if kind == "ui" else self.triggers
            artifact.setdefault("changes", []).append(change)
            if kind == "ui":
                refresh_ui_flows(self.ui, {"apis": self.apis})
            else:
                self.triggers["validation"] = validate_trigger_framework(self.triggers, self.ui, {"apis": self.apis})
            save_json(self.arc_dir / ("ui_primitives.json" if kind == "ui" else "trigger_primitives.json"), artifact)
            legacy_name = "ui_design.json" if kind == "ui" else "trigger_design.json"
            legacy_keys = ("pages", "elements", "requirements") if kind == "ui" else ("triggers", "requirements", "steps")
            if kind == "ui" and shell:
                legacy_keys += ("app_shell",)
            save_json(self.arc_dir / legacy_name, {key: artifact.get(key, {}) for key in legacy_keys})
            return {"status": "updated", **change, "related_triggers": {
                tid: self.triggers["triggers"][tid] for tid in sorted(trigger_ids)},
                "instruction": "Update affected trigger bindings if needed and implement the changed behavior. "
                               "The host will revisit other affected requirements."}

        return [AgentTool("update_frontend_primitive", "Correct existing UI bindings or trigger behavior and notify all consumers.",
            {"type": "object", "properties": {"kind": {"type": "string", "enum": ["ui", "trigger"]},
                "primitive_id": {"type": "string"}, "changes": {"type": "object"}, "reason": {"type": "string"}},
             "required": ["kind", "primitive_id", "changes", "reason"], "additionalProperties": False}, update)]
