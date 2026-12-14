"""Read-only consumer links over existing UI and trigger primitives."""

from copy import deepcopy

from infrastructure.shared.agent import AgentTool
from .recall import fair_ids
from .ui_primitives import parse_api_binding


def refresh_ui_flows(ui, backend):
    """Recompute requirement snapshots from the latest shared element definitions."""
    from .obligation_propagator import UIObligationPropagator

    for owner, analysis in ui.get("obligations", {}).items():
        elements = {eid: ui["elements"][eid] for eid in ui["requirements"].get(owner, []) if eid in ui["elements"]}
        # Some callers supply only the API inventory. Retain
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


def frontend_consumers(tree, ui, triggers, rid, extra_trigger_ids=(), *, element_owners=None, accepted=()):
    """Recall a bounded set of direct consumers for model context."""
    elements = set(ui.get("requirements", {}).get(rid, []))
    trigger_ids = set(triggers.get("requirements", {}).get(rid, [])) | set(extra_trigger_ids)
    definitions = triggers.get("triggers", {})
    apis = {action["api"] for tid in trigger_ids for action in definitions.get(tid, {}).get("action", [])
            if action.get("kind") == "api" and action.get("api")}
    apis.update(parse_api_binding(mapping)[0] for eid in elements
                for mapping in ui.get("elements", {}).get(eid, {}).get("api_mapping", {}).values())
    if element_owners is None:
        direct_owners = {owner for owner, ids in ui.get("requirements", {}).items() if elements.intersection(ids)}
    else:
        direct_owners = {owner for eid in elements for owner in element_owners.get(eid, ())}
    owners = set(direct_owners)
    related_triggers = {}
    for owner, ids in triggers.get("requirements", {}).items():
        if owner == rid:
            continue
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
    ranked = sorted(owners, key=lambda owner: (owner not in direct_owners, owner not in accepted, owner))
    selected = ranked[:6]
    requirements = {}
    groups = []
    for owner in selected:
        source = tree.design_source(owner)
        ids = triggers.get("requirements", {}).get(owner, [])
        matched = [tid for tid in ids if tid in related_triggers]
        groups.append(sorted(matched, key=lambda tid: (
            tid not in trigger_ids, related_triggers[tid].get("source") not in elements)))
        # Keep complete associated steps, without slicing a serialized object in mid-field.
        step_ids = getattr(tree, "own_steps", {}).get(owner, [])
        linked_steps = [sid for sid in step_ids if set(triggers.get("steps", {}).get(sid, [])) & set(matched)]
        scenarios = source["scenarios"]
        detail = {"scenarios": scenarios}
        if len(scenarios) > 1200 and linked_steps:
            detail = {"linked_steps": [tree.steps[sid] for sid in linked_steps],
                      "other_step_ids": sorted(set(step_ids) - set(linked_steps))}
        requirements[owner] = {
            **({"preserve": True} if owner in accepted else {}),
            "requirement_name": source["requirement_name"],
            "match": "shared_element_or_trigger" if owner in direct_owners else "shared_api",
            "shared_elements": sorted(elements.intersection(ui["requirements"].get(owner, []))),
            "trigger_ids": matched,
            "requirement_description": source["requirement_description"],
            **detail,
        }
    selected_triggers = fair_ids(groups, 16)
    return {"requirements": requirements,
            "candidate_count": len(ranked), "omitted_owners": ranked[6:],
            "omitted_triggers": sorted(related_triggers.keys() - set(selected_triggers)),
            "triggers": {tid: related_triggers[tid] for tid in selected_triggers},
            "instruction": "Preserve these consumers when changing shared UI, state, API clients or triggers. "
                           "Update affected call sites together using the supplied contracts."}


def repair_consumers(consumers, existing=()):
    """Keep direct constraints once. The host rechecks every owner after a local edit."""
    requirements = {
        rid: {key: item[key] for key in ("requirement_name", "shared_elements", "trigger_ids")}
        for rid, item in consumers["requirements"].items()
    }
    return {
        "requirements": requirements,
        "consumer_count": consumers["candidate_count"],
        "triggers": {tid: trigger for tid, trigger in consumers["triggers"].items() if tid not in existing},
        "instruction": "Preserve accepted bindings, guards and action order for all consumers. "
                       "Shared trigger IDs also reference existing_triggers.",
    }


class FrontendLinks:
    """Expose published primitives without any design mutation tools."""

    def __init__(self, tree, ui, triggers, apis):
        self.tree, self.ui, self.triggers, self.apis = tree, ui, triggers, apis

    def tools(self):
        def inspect(kind, primitive_id):
            if kind == "requirement" and primitive_id in self.tree.requirements:
                return {"source": self.tree.design_source(primitive_id),
                        "elements": self.ui["requirements"].get(primitive_id, []),
                        "triggers": self.triggers["requirements"].get(primitive_id, [])}
            collection = {"ui": self.ui["elements"], "trigger": self.triggers["triggers"],
                          "api": self.apis, "page": self.ui["pages"]}.get(kind, {})
            if primitive_id not in collection:
                raise ValueError(f"Unknown {kind} ID {primitive_id}")
            return collection[primitive_id]

        return [AgentTool("read_frontend_primitive", "Look up an exact accepted ID, including omitted consumers.",
            {"type": "object", "properties": {"kind": {"type": "string",
                "enum": ["requirement", "page", "ui", "trigger", "api"]}, "primitive_id": {"type": "string"}},
             "required": ["kind", "primitive_id"], "additionalProperties": False}, inspect)]
