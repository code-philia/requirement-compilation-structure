"""Generate trigger primitives and retry invalid designs."""

import json

from infrastructure.stages.obligations import UI_RULES, field_evidence
from infrastructure.stages.frontend.primitive_links import frontend_consumers
from infrastructure.stages.frontend.ui_primitives import page_candidates
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.trigger_primitives import (
    ACTION_RULE, API_ACTION, UI_ACTION, NAVIGATION_ACTION, is_id_list,
    verify_obligation_conservation,
    validate_trigger,
    validate_trigger_framework,
    extract_control_flow_obligations,
)
from infrastructure.shared.agent.design_repairs import MAX_DESIGN_REPAIRS, proposal_feedback
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
from infrastructure.utils.files import save_json


TRIGGER_EXAMPLE = {
    "triggers": {"TR-LOGIN-SUBMIT": {
        "source": "UI-LOGIN-SUBMIT", "event": "click", "read": ["identifier", "password"],
        "action": [
            {"kind": UI_ACTION, "ui": "UI-LOGIN-ERROR",
             "description": "If required fields are empty show errors, stay here and stop without a request."},
            {"kind": API_ACTION, "api": "api-login",
             "description": "Send only valid input. On rejection, display the returned error."},
            {"kind": NAVIGATION_ACTION, "page": "PAGE-HOME", "description": "On success, open home"}],
        "write": ["loginError"]}},
    "step_triggers": {"STEP-LOGIN": ["TR-LOGIN-SUBMIT"]},
    "reuse_triggers": ["TR-LOAD-SESSION"],
}

PROPOSAL_RULE = ("Return only these top-level keys: " + ", ".join(TRIGGER_EXAMPLE) +
                 ". unresolved_bindings is input only. Never echo it or invent missing bindings.")

TRIGGER_DESIGN_PROMPT_BASE = UI_RULES + """Design ordered trigger actions for the requirement and its steps using the supplied UI,
pages and APIs. Cover every required API. Reuse accepted triggers by ID where applicable.
Start from requirement_description and each ordered Given/When/Then in scenarios.
Treat references as context for the step. Use ui_elements and backend_apis to connect
the required user action to its actual inputs, outputs and observable result.

For each action-bearing scenario step, identify the actual source element and event
(such as mount, click, submit or change). Link every trigger needed to perform that step.
Include every scenario step ID in step_triggers. Use [] for a step without a trigger,
such as a pure observation. For a requirement with no steps, return an empty step_triggers
object. A guard is the enabling condition before the
action runs. Read variables come from the supplied bindings in the relevant UI context.
Write variables are the state actually changed by the action. If one display has several
API bindings, select the variable mapped to the API used in this flow.

Describe the data sources for API inputs and how the UI handles success and failure.
""" + ACTION_RULE + """ Order validation before mutations.
Each persistent step write needs its real API action linked to that step. Missing
api_writes entries are unknown. Do not add mutations to read-only or negative paths.
Preserve supported local derivations.
Do not call extra APIs for a pure observation or repeat an earlier mutation.
Reuse a load trigger only for the same source and event. When distinct triggers share
an initial read, retain each API action and describe the shared load. Distinguish
required fresh reads from observing existing state.
Make conditional UI changes and navigation explicit, including when the user stays
on the current page after failure. Preserve the source behavior and accepted action
order when reusing a shared trigger.

""" + PROPOSAL_RULE + """
Return a JSON object:
""" + json.dumps(TRIGGER_EXAMPLE, ensure_ascii=False) + """

Each API action names an available api ID. Each UI action names an existing ui element ID.
Each navigation action names an existing page ID or ui element ID in a structured field.
Only those fields set the destination. Omit guard, read or write when
empty. List reused triggers in reuse_triggers only if they
are not already referenced by a step. Use menu_targets when present: reference its
accepted page_id, and leave pending targets with no page_id unbound.
The compiler assigns trigger IDs from the trigger
keys, collects requirement and step associations, and extracts API control-flow obligations.
On retry return the complete corrected proposal. Existing triggers may be updated by including
their ID in triggers. Preserve their source/event and every related consumer's behavior.
Use reuse_triggers for unchanged definitions. Changing one definition updates all its references.
"""


class TriggerDesigner:
    """Design trigger primitives with structural validation and retry."""

    def __init__(self, ui_primitives, requirements, schema, backend, model=None, console=None):
        self.ui_primitives = ui_primitives
        self.requirements = requirements
        self.schema = schema
        self.backend = backend
        self.tree = RequirementTree(requirements)
        self.model = model or TextModel(json_mode=True)
        self.console = console

        self.trigger_framework = {
            "triggers": {},
            "requirements": {},
            "steps": {}
        }

    def design(self, arc_dir):
        """Publish validated proposals or usable trigger definitions after retries."""
        failures = []
        if self.console:
            self.console.show("Trigger Designer | Designing interaction triggers",
                              f"Processing {len(self.tree.leaves)} leaf requirements")

        for index, rid in enumerate(self.tree.leaves, 1):
            requirement = self.tree.requirements[rid]
            if self.console:
                self.console.show(f"Trigger Designer | {index}/{len(self.tree.leaves)} | {rid}", requirement["name"])

            element_ids = self.ui_primitives.get("requirements", {}).get(rid, [])
            if not element_ids:
                self.trigger_framework["requirements"][rid] = []
                self.trigger_framework["steps"].update({sid: [] for sid in self.tree.own_steps[rid]})
                continue

            try:
                candidate, errors = self._design_with_retry(rid, element_ids)
            except Exception as error:
                candidate, errors = None, [str(error)]
            if errors:
                failures.append({"type": "trigger_proposal_rejected" if candidate is None else "trigger_proposal_fallback",
                                 "requirement_id": rid,
                                 "error": "No valid trigger proposal was accepted" if candidate is None else
                                          "Retained usable triggers after exhausting retries",
                                 "diagnostics": errors, "repair_attempts": MAX_DESIGN_REPAIRS})
            if candidate is None:
                continue
            self.trigger_framework = candidate

            if arc_dir and index % 10 == 0:
                save_json(arc_dir / "trigger_framework_intermediate.json", self.trigger_framework)

        if MAX_DESIGN_REPAIRS:
            # Retry against the finished trigger inventory. A second fallback must
            # never replace the original accepted subset.
            for failure in failures.copy():
                rid = failure["requirement_id"]
                try:
                    candidate, errors = self._design_with_retry(
                        rid, self.ui_primitives["requirements"][rid], max_repairs=0,
                        previous_issues=failure["diagnostics"])
                    retained = set(self.trigger_framework["requirements"].get(rid, []))
                    if candidate is not None and not errors and retained.issubset(
                            candidate["requirements"].get(rid, [])):
                        self.trigger_framework = candidate
                        failures.remove(failure)
                except Exception as error:
                    failure["final_repair_error"] = str(error)

        validation = validate_trigger_framework(self.trigger_framework, self.ui_primitives, self.backend)
        validation["errors"].extend(failures)
        validation["valid"] = not validation["errors"]
        self.trigger_framework["validation"] = validation
        if self.console:
            self.console.show("Trigger Designer | Accepted" if validation["valid"] else "Trigger Designer | Issues",
                              f"{validation['stats']['triggers']} validated triggers, {len(validation['errors'])} errors")
        return self.trigger_framework

    def _design_with_retry(self, rid, element_ids, max_repairs=MAX_DESIGN_REPAIRS, *, previous_issues=None):
        all_elements = self.ui_primitives["elements"]
        ui_elements = {eid: all_elements[eid] for eid in element_ids if eid in all_elements}
        targets = {element["id"]: element["prop"]["target_route"] for element in ui_elements.values()
                   if isinstance(element.get("prop", {}).get("target_route"), str)}
        all_pages = self.ui_primitives.get("pages", {})
        source = self.tree.design_source(rid)
        selected_pages = page_candidates(all_pages, [source, *targets.values()], {rid, *self.tree.leaf_dependencies[rid]})
        pages = {pid: {"route": page.get("route"), "root": page.get("root"), "name": page.get("name")}
                 for pid, page in selected_pages.items()}
        target_ids = {page["route"]: pid for pid, page in all_pages.items()}
        required_apis = self.backend.get("requirements", {}).get(rid, [])
        backend_apis = {aid: self.backend["apis"][aid] for aid in required_apis if aid in self.backend["apis"]}
        existing = self._get_existing_triggers(rid, ui_elements)
        for trigger in existing.values():
            for action in trigger.get("action", []):
                aid = action.get("api")
                if aid in self.backend["apis"]:
                    backend_apis[aid] = self.backend["apis"][aid]
        api_contracts = {
            aid: {key: api[key] for key in ("signature", "request", "response", "precondition", "postcondition")
                  if key in api}
            for aid, api in backend_apis.items()
        }
        element_context = {eid: {key: value for key, value in element.items()
                                 if key not in {"created_by", "db_mapping", "component"}}
                           for eid, element in ui_elements.items()}
        consumers = frontend_consumers(self.tree, self.ui_primitives, self.trigger_framework, rid, existing)
        prompt = TRIGGER_DESIGN_PROMPT_BASE
        payload = {**source,
                   "ui_elements": element_context, "pages": pages, "backend_apis": api_contracts,
                   "menu_targets": {eid: {"route": route, "page_id": target_ids.get(route)}
                                    for eid, route in targets.items()},
                   "required_apis": required_apis, "existing_triggers": existing,
                   "related_consumers": consumers,
                   "backend_implementation": {aid: self.backend.get("implementations", {}).get(aid, {}) for aid in backend_apis}}
        if previous_issues:
            payload["previous_issues"] = previous_issues
            payload["retain_trigger_ids"] = self.trigger_framework["requirements"].get(rid, [])
        payload["canonical_fields"] = field_evidence(self.schema, *(api.get("data_obligation") for api in backend_apis.values()))
        feedback = {}
        errors = []
        if inherited := self.backend.get("inherited_obligations", {}).get(rid):
            payload["inherited_obligations"] = inherited
        if rid in self.backend.get("step_obligations", {}):
            payload["step_db_obligations"] = self.backend["step_obligations"][rid]
            payload["api_writes"] = {aid: api["data_obligation"]["write"] for aid, api in backend_apis.items()
                                     if "write" in api.get("data_obligation", {})}
        analysis = self.ui_primitives.get("obligations", {}).get(rid, {})
        if analysis.get("unresolved"):
            payload["unresolved_bindings"] = analysis["unresolved"]
        fallback = None
        fallback_errors = []
        for attempt in range(max_repairs + 1):
            proposal = None
            response = None
            try:
                response = self.model.generate_json(prompt, {**payload, **feedback})
                proposal = self._normalize_proposal(response)
                candidate = self._candidate(rid, proposal, ui_elements, backend_apis, existing)
                validation = validate_trigger_framework(candidate, self.ui_primitives, self.backend)
                # Check current owner and previously accepted consumers of edited triggers.
                affected = {rid} | {owner for owner, ids in self.trigger_framework["requirements"].items()
                                    if set(ids).intersection(proposal["triggers"])}
                coverage = verify_obligation_conservation(candidate, self.backend, self.tree, affected)
                errors = validation["errors"] + [issue for issue in coverage["issues"]
                                                  if issue["type"] != "missing_trigger_context"]
                if not errors:
                    return candidate, []
            except ModelRequestError as error:
                if not error.retryable:
                    raise
                errors = [{"type": "model_request", "error": str(error)}]
            except (ValueError, IncompleteModelStreamError) as error:
                if isinstance(error, json.JSONDecodeError) and response is None:
                    response = error.doc
                errors = [{"type": "invalid_proposal", "error": str(error)}]

            if isinstance(proposal, dict) and isinstance(proposal.get("triggers"), dict):
                usable = self._fallback_candidate(rid, proposal, ui_elements, backend_apis, existing)
                if usable["requirements"][rid]:
                    fallback = usable
                    fallback_errors = errors
            if attempt < max_repairs:
                feedback = proposal_feedback(attempt + 1, errors, response, prior=feedback,
                    target={"artifact": "ui_triggers", "requirement_id": rid},
                    response_contract="Return step_triggers for every step of this requirement and all required "
                                      "trigger definitions or their accepted reuse IDs. For an updated trigger, "
                                      "return its complete definition and preserve its accepted ID, source and event. Keep unaffected trigger IDs and step mappings.")
            if self.console:
                self.console.show(f"Trigger Designer | {rid} | Proposal rejected",
                                  f"Repair rounds used: {attempt}/{max_repairs}\n"
                                  + json.dumps(errors, ensure_ascii=False))
        if fallback is None:
            return None, errors
        if fallback_errors != errors:
            fallback_errors = [*fallback_errors, *errors]
        return fallback, fallback_errors

    @staticmethod
    def _normalize_proposal(proposal):
        """Expand the sparse model output to the trigger framework's proposal shape."""
        if not isinstance(proposal, dict):
            raise ValueError("Trigger proposal must be an object")
        if unknown := proposal.keys() - TRIGGER_EXAMPLE.keys() - {"requirement_triggers"}:
            raise ValueError(f"Unknown trigger proposal fields: {sorted(unknown)}. {PROPOSAL_RULE}")
        proposed = proposal.get("triggers", {})
        step_map = proposal.get("step_triggers")
        reused = proposal.get("reuse_triggers", proposal.get("requirement_triggers", []))
        if not isinstance(proposed, dict) or not isinstance(step_map, dict) or not is_id_list(reused):
            raise ValueError("triggers and step_triggers must be objects; reuse_triggers must be an array of IDs")

        triggers = {}
        for tid, trigger in proposed.items():
            if isinstance(trigger, dict):
                triggers[tid] = {"guard": None, "read": [], "write": [], **trigger, "id": tid}
            else:
                triggers[tid] = trigger
        step_refs = [tid for refs in step_map.values() if is_id_list(refs) for tid in refs]
        return {"triggers": triggers, "requirement_triggers": list(dict.fromkeys([*triggers, *reused, *step_refs])),
                "step_triggers": step_map}

    def _fallback_candidate(self, rid, proposal, ui_elements, backend_apis, existing):
        """Keep individually valid new triggers and reuse accepted definitions by ID."""
        accepted = self.trigger_framework
        definitions = {}
        for tid, trigger in proposal["triggers"].items():
            if tid in accepted["triggers"] or not isinstance(trigger, dict) or trigger.get("id") != tid:
                continue
            try:
                validate_trigger(trigger, self.ui_primitives["elements"], backend_apis,
                                 self.ui_primitives.get("pages", {}))
            except ValueError:
                continue
            if trigger["source"] in ui_elements:
                definitions[tid] = trigger

        links = proposal.get("requirement_triggers", [])
        available = definitions.keys() | existing.keys()
        linked = [tid for tid in links if isinstance(tid, str) and tid in available] if isinstance(links, list) else []
        linked.extend(tid for tid in definitions if tid not in linked)
        steps = proposal.get("step_triggers")
        steps = steps if isinstance(steps, dict) else {}
        step_map = {}
        for sid in self.tree.own_steps[rid]:
            refs = steps.get(sid, [])
            step_map[sid] = [tid for tid in refs if isinstance(tid, str) and tid in linked] if isinstance(refs, list) else []
        return self._candidate(rid, {"triggers": definitions, "requirement_triggers": linked,
                                     "step_triggers": step_map}, ui_elements, backend_apis, existing)

    def _candidate(self, rid, proposal, ui_elements, backend_apis, existing):
        """Build a candidate without modifying any accepted trigger or association."""
        proposed = proposal["triggers"]
        trigger_ids = proposal["requirement_triggers"]
        step_map = proposal["step_triggers"]
        errors = []
        step_ids = set(self.tree.own_steps[rid])
        missing_steps = step_ids - step_map.keys()
        unknown_steps = step_map.keys() - step_ids
        if missing_steps or unknown_steps:
            errors.append(f"Step mapping for {rid}: missing {sorted(missing_steps)}, unknown {sorted(unknown_steps)}")

        accepted = self.trigger_framework
        triggers = dict(accepted["triggers"])
        new_ids = proposed.keys() - triggers.keys()
        for trigger_id, trigger in proposed.items():
            old = triggers.get(trigger_id)
            if old and (trigger_id not in existing or not isinstance(trigger, dict)
                        or trigger.get("source") != old["source"] or trigger.get("event") != old["event"]):
                errors.append(f"Trigger {trigger_id}: updates must preserve the existing source and event")
                continue
            try:
                validate_trigger(trigger, self.ui_primitives["elements"], backend_apis,
                                 self.ui_primitives.get("pages", {}))
            except ValueError as error:
                errors.append(f"{trigger_id}: {error}")
                continue
            if not old and trigger["source"] not in ui_elements:
                errors.append(f"Trigger {trigger_id} source {trigger['source']} is outside requirement {rid}")
                continue
            triggers[trigger_id] = {**trigger, "created_by": old["created_by"] if old else rid,
                                    "control_flow_obligations": extract_control_flow_obligations(trigger)}

        linked = set(trigger_ids)
        unavailable = linked - (new_ids | existing.keys())
        if unavailable:
            errors.append(f"Trigger links for {rid}: unavailable IDs {sorted(unavailable)}")
        for sid, ids in step_map.items():
            if not is_id_list(ids):
                errors.append(f"Step {sid} must map to an array of trigger IDs")
            elif unknown := set(ids) - linked:
                errors.append(f"Step {sid} references IDs outside requirement_triggers: {sorted(unknown)}")

        if errors:
            raise ValueError("\n".join(errors))

        return {"triggers": triggers,
                "requirements": {**accepted["requirements"], rid: list(dict.fromkeys(trigger_ids))},
                "steps": {**accepted["steps"], **step_map}}

    def _get_existing_triggers(self, rid, ui_elements):
        """Make dependency triggers and triggers on shared UI elements available for reuse."""
        dependency_ids = {tid for dep in self.tree.leaf_dependencies[rid]
                          for tid in self.trigger_framework["requirements"].get(dep, [])}
        return {tid: trigger for tid, trigger in self.trigger_framework["triggers"].items()
                if tid in dependency_ids or trigger["source"] in ui_elements}
