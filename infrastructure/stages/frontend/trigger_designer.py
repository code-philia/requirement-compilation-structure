"""Generate trigger primitives and retry invalid designs."""

import json
from copy import copy

from .responsibilities import SCOPE_RULE, rule_context
from infrastructure.stages.obligations import UI_RULES, field_evidence
from infrastructure.stages.frontend.backend_api_sources import repair_sources
from infrastructure.stages.frontend.primitive_links import frontend_consumers, repair_consumers
from infrastructure.stages.frontend.ui_primitives import page_candidates, parse_api_binding
from infrastructure.stages.requirements.batches import compact_source, design_proposals, request_proposals
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.trigger_primitives import (
    ACTION_RULE, API_ACTION, UI_ACTION, NAVIGATION_ACTION, is_id_list,
    shared_coverage, verify_obligation_conservation,
    validate_trigger,
    validate_trigger_framework,
    extract_control_flow_obligations,
)
from infrastructure.shared.agent.final_design import repair_design
from infrastructure.shared.agent.design_repairs import MAX_DESIGN_REPAIRS, proposal_feedback
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
from infrastructure.utils.files import save_json
from infrastructure.debug import get_debug_session, set_debug_call_context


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

PROPOSAL_RULE = ("Each leaf proposal has only these keys: " + ", ".join(TRIGGER_EXAMPLE) +
                 ". unresolved_bindings is input only. Never echo it or invent missing bindings.")

TRIGGER_DESIGN_PROMPT_BASE = UI_RULES + SCOPE_RULE + """Design ordered trigger actions for the requirement and its steps using the supplied UI,
pages and APIs. Use only backend_apis assigned to this requirement, including explicit reuse.
Navigation to another feature does not require running that feature's API calls. Cover every required API. Reuse accepted triggers by ID where applicable.
Start from requirement_description and each ordered Given/When/Then in scenarios.
Treat references as context for the step. Use ui_elements and backend_apis to connect
the required user action to its actual inputs, outputs and observable result.

Attach actions to the actual named control. Keep its explicit role and activation
behavior, including keyboard submission, selection, or dialog dismissal where
required. Bind form submission once. If a required control is missing or incompatible,
surface the gap instead of substituting one with a different role.
Also cover actions required only by the description or incoming rules. Keep them
at requirement scope without adding them to unrelated steps. For each action-bearing
scenario step, identify the actual source element and event
(such as mount, click, submit or change). Link every trigger needed to perform that step.
Include every scenario step ID in step_triggers. Use [] for a step without a trigger,
such as a pure observation. For a requirement with no steps, return an empty step_triggers
object. A guard is the enabling condition before the
action runs. Read variables come from the supplied bindings in the relevant UI context.
Write variables are the state actually changed by the action. If one display has several
API bindings, select the variable mapped to the API used in this flow.

Describe the data sources for API inputs and how the UI handles success and failure.
Trace in-scope controls even without scenario steps. Cover initial loads, selection,
open/prefill, confirm, cancel and retry where applicable. Carry the selected ID and
scope into the next action. On success update affected views or invalidate stale data.
On failure preserve recoverable input and stop success-only actions. Distinguish local
state changes from server calls. Never repeat a mutation just to refresh its result.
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
order when reusing a shared trigger. Reuse other owners’ triggers unchanged by ID.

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
On retry return the complete corrected proposal. Only update local definitions, preserving source/event.
For mode=reuse_only, covers lists the assigned APIs already handled by the event. Link its ID
in step_triggers (or reuse_triggers for a requirement-wide event). Never redefine it.
For example, when navigation opens a page with TR-LIST-MOUNT, link that mount ID to the
step and keep the click navigation-only. Do not repeat the load on click.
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

    def design(self, arc_dir, *, batch_size=1, final_checks=True):
        """Publish validated proposals or usable trigger definitions after retries."""
        failures = []
        if self.console:
            self.console.show("Trigger Designer | Designing interaction triggers",
                              f"Processing {len(self.tree.leaves)} leaf requirements")

        for index, (rid, proposed) in enumerate(design_proposals(self.tree, batch_size, self._batch), 1):
            set_debug_call_context(stage="design_frontend", step="triggers", requirement_ids=(rid,))
            requirement = self.tree.requirements[rid]
            if self.console:
                self.console.show(f"Trigger Designer | {index}/{len(self.tree.leaves)} | {rid}", requirement["name"])

            element_ids = self.ui_primitives.get("requirements", {}).get(rid, [])
            if not element_ids:
                self.trigger_framework["requirements"][rid] = []
                self.trigger_framework["steps"].update({sid: [] for sid in self.tree.own_steps[rid]})
                if arc_dir:
                    save_json(arc_dir / "trigger_framework_intermediate.json", self.trigger_framework)
                    debug = get_debug_session()
                    if debug:
                        debug.checkpoint(f"[design_frontend] Triggers {rid}",
                                         stage="design_frontend", requirement_id=rid,
                                         phase="triggers", status="SKIPPED")
                continue

            try:
                candidate = self._accept_batched(proposed, rid, element_ids)
                if candidate is None:
                    candidate, errors = self._design_with_retry(rid, element_ids)
                else:
                    errors = []
            except Exception as error:
                candidate, errors = None, [str(error)]
            if errors:
                failures.append({"type": "trigger_proposal_rejected" if candidate is None else "trigger_proposal_fallback",
                                 "requirement_id": rid,
                                 "error": "No valid trigger proposal was accepted" if candidate is None else
                                          "Retained usable triggers after exhausting retries",
                                 "diagnostics": errors, "repair_attempts": MAX_DESIGN_REPAIRS})
            if candidate is None:
                if arc_dir:
                    save_json(arc_dir / "trigger_framework_intermediate.json", self.trigger_framework)
                    debug = get_debug_session()
                    if debug:
                        debug.checkpoint(f"[design_frontend] Triggers {rid}",
                                         stage="design_frontend", requirement_id=rid,
                                         phase="triggers", status="FAILED")
                continue
            self.trigger_framework = candidate

            if arc_dir:
                save_json(arc_dir / "trigger_framework_intermediate.json", self.trigger_framework)
                debug = get_debug_session()
                if debug:
                    debug.checkpoint(f"[design_frontend] Triggers {rid}",
                                     stage="design_frontend", requirement_id=rid,
                                     phase="triggers")

        self.trigger_framework["failures"] = {item["requirement_id"]: item for item in failures}
        if not final_checks:
            return self.trigger_framework
        owners = (rid for rid in self.tree.leaves if self.ui_primitives["requirements"].get(rid))
        self.trigger_framework = repair_design(
            self.trigger_framework, owners, self._issues, self._repair,
            limit=MAX_DESIGN_REPAIRS, console=self.console, label="Triggers")
        failures = list(self.trigger_framework.pop("failures").values())
        validation = validate_trigger_framework(self.trigger_framework, self.ui_primitives, self.backend)
        validation["errors"].extend(failures)
        validation["valid"] = not validation["errors"]
        self.trigger_framework["validation"] = validation
        if self.console:
            self.console.show("Trigger Designer | Accepted" if validation["valid"] else "Trigger Designer | Issues",
                              f"{validation['stats']['triggers']} validated triggers, {len(validation['errors'])} errors")
        return self.trigger_framework

    def _issues(self, framework):
        issues = {rid: [failure] for rid, failure in framework["failures"].items()}
        validation = validate_trigger_framework(framework, self.ui_primitives, self.backend)
        coverage = verify_obligation_conservation(framework, self.backend, self.tree)
        for issue in validation["errors"] + coverage["issues"]:
            if issue.get("missing") == "backend declaration":
                continue
            trigger = framework["triggers"].get(issue.get("trigger_id"), {})
            rid = issue.get("requirement") or issue.get("requirement_id") or trigger.get("created_by")
            issues.setdefault(rid, []).append(issue)
        return issues

    def _repair(self, framework, rid, issues, feedback):
        set_debug_call_context(stage="design_frontend", step="triggers_repair", requirement_ids=(rid,))
        designer = copy(self)
        designer.trigger_framework = framework
        ids = self.ui_primitives["requirements"][rid]
        candidate, errors = designer._design_with_retry(
            rid, ids, max_repairs=0, previous_issues=[*issues, *feedback])
        if candidate is None or errors:
            raise ValueError(json.dumps(errors, ensure_ascii=False))
        if not candidate["requirements"][rid] and framework["failures"].get(rid):
            raise ValueError("Empty trigger proposal cannot resolve a previously rejected design")
        if set(framework["requirements"].get(rid, [])) - set(candidate["requirements"][rid]):
            raise ValueError("Retain previously accepted trigger IDs")
        for sid in self.tree.own_steps[rid]:
            if set(framework["steps"].get(sid, [])) - set(candidate["steps"].get(sid, [])):
                raise ValueError(f"Preserve accepted triggers for step {sid}")
        shared = {tid for owner, links in framework["requirements"].items() if owner != rid for tid in links}
        for tid, old in framework["triggers"].items():
            new = candidate["triggers"][tid]
            if old == new:
                continue
            if tid in shared or tid not in candidate["requirements"][rid]:
                raise ValueError(f"Reuse shared or unrelated trigger {tid} unchanged")
            actions = iter(new["action"])
            if (old.get("guard") != new.get("guard")
                    or any(set(old.get(k, [])) - set(new.get(k, [])) for k in ("read", "write"))
                    or not all(action in actions for action in old["action"])):
                raise ValueError(f"Preserve the guard, data and ordered actions of {tid}")
        candidate["failures"] = dict(framework["failures"])
        candidate["failures"].pop(rid, None)
        return candidate

    def _task(self, rid, element_ids, *, previous_issues=None):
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
        existing = self._get_existing_triggers(rid, ui_elements, backend_apis)
        api_contracts = {
            aid: {key: api[key] for key in ("signature", "request", "response", "precondition", "postcondition")
                  if key in api}
            for aid, api in backend_apis.items()
        }
        element_context = {eid: {key: value for key, value in element.items()
                                 if key not in {"created_by", "db_mapping", "component"}}
                           for eid, element in ui_elements.items()}
        for element in element_context.values():
            if "api_mapping" in element:
                element["api_mapping"] = {var: path for var, path in element["api_mapping"].items()
                                          if parse_api_binding(path)[0] in backend_apis}
        consumers = frontend_consumers(self.tree, self.ui_primitives,
                                       {**self.trigger_framework, "triggers": existing}, rid, existing)
        payload = {**source, **rule_context(self.ui_primitives, rid),
                   "ui_elements": element_context, "pages": pages, "backend_apis": api_contracts,
                   "menu_targets": {eid: {"route": route, "page_id": target_ids.get(route)}
                                    for eid, route in targets.items()},
                   "required_apis": required_apis, "existing_triggers": existing,
                   "related_consumers": repair_consumers(consumers, existing),
                   "backend_implementation": {aid: self.backend.get("implementations", {}).get(aid, {}) for aid in backend_apis}}
        if previous_issues:
            payload["backend_implementation"] = repair_sources(payload["backend_implementation"])
            payload["previous_issues"] = previous_issues
            payload["accepted_steps"] = {sid: self.trigger_framework["steps"].get(sid, [])
                                         for sid in self.tree.own_steps[rid]}
            payload["instruction"] = ("Preserve accepted step links, guards, reads, writes and ordered actions. "
                                      "Reuse shared triggers unchanged and add only missing, source-backed behavior.")
            payload["retain_trigger_ids"] = self.trigger_framework["requirements"].get(rid, [])
        payload["canonical_fields"] = field_evidence(self.schema, *(api.get("data_obligation") for api in backend_apis.values()))
        if inherited := self.backend.get("inherited_obligations", {}).get(rid):
            payload["inherited_obligations"] = inherited
        if rid in self.backend.get("step_obligations", {}):
            payload["step_db_obligations"] = self.backend["step_obligations"][rid]
            payload["api_writes"] = {aid: api["data_obligation"]["write"] for aid, api in backend_apis.items()
                                     if "write" in api.get("data_obligation", {})}
        analysis = self.ui_primitives.get("obligations", {}).get(rid, {})
        if analysis.get("unresolved"):
            payload["unresolved_bindings"] = analysis["unresolved"]
        return payload, ui_elements, backend_apis, existing

    def _batch(self, members):
        tasks = {}
        for rid in members:
            ids = self.ui_primitives["requirements"].get(rid)
            if ids:
                tasks[rid] = compact_source(self._task(rid, ids)[0])
        return request_proposals(
            self.model, TRIGGER_DESIGN_PROMPT_BASE + "\nDefine each shared trigger once. "
            "Later leaves may link a shared event by ID. Define new actions only within each leaf’s API scope.\n",
            self.tree, tasks, shared_fields=("pages", "backend_apis", "backend_implementation",
                                             "canonical_fields", "existing_triggers", "ui_elements"),
        )

    def _accept_batched(self, proposed, rid, ids):
        if proposed is None:
            return None
        elements = {eid: self.ui_primitives["elements"][eid] for eid in ids if eid in self.ui_primitives["elements"]}
        apis = {aid: self.backend["apis"][aid] for aid in self.backend["requirements"].get(rid, [])
                if aid in self.backend["apis"]}
        existing = self._get_existing_triggers(rid, elements, apis)
        try:
            proposal = self._normalize_proposal(proposed)
            candidate = self._candidate(rid, proposal, elements, apis, existing)
            if not self._proposal_issues(rid, proposal, candidate):
                return candidate
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        return None

    def _proposal_issues(self, rid, proposal, candidate):
        validation = validate_trigger_framework(candidate, self.ui_primitives, self.backend)
        affected = {rid} | {owner for owner, ids in self.trigger_framework["requirements"].items()
                            if set(ids).intersection(proposal["triggers"])}
        coverage = verify_obligation_conservation(candidate, self.backend, self.tree, affected)
        return validation["errors"] + [issue for issue in coverage["issues"]
                                       if issue["type"] != "missing_trigger_context"]

    def _design_with_retry(self, rid, element_ids, max_repairs=MAX_DESIGN_REPAIRS, *, previous_issues=None):
        payload, ui_elements, backend_apis, existing = self._task(rid, element_ids, previous_issues=previous_issues)
        feedback = {}
        errors = []
        fallback = None
        fallback_errors = []
        for attempt in range(max_repairs + 1):
            proposal = None
            response = None
            try:
                response = self.model.generate_json(TRIGGER_DESIGN_PROMPT_BASE, {**payload, **feedback})
                proposal = self._normalize_proposal(response)
                candidate = self._candidate(rid, proposal, ui_elements, backend_apis, existing)
                if previous_issues:
                    # The final pass compares all diagnostics with the previous baseline.
                    return candidate, []
                errors = self._proposal_issues(rid, proposal, candidate)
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
            if existing.get(trigger_id, {}).get("mode") == "reuse_only":
                errors.append(f"Link {trigger_id} by ID only. Omit its definition from triggers.")
                continue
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
            updated = {**trigger, "created_by": old.get("created_by") if old else rid,
                       "control_flow_obligations": extract_control_flow_obligations(trigger)}
            if old and old != updated and any(owner != rid and trigger_id in ids
                                              for owner, ids in accepted["requirements"].items()):
                errors.append(f"Reuse shared trigger {trigger_id} unchanged by ID")
                continue
            triggers[trigger_id] = updated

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

    def _get_existing_triggers(self, rid, ui_elements, backend_apis):
        """A dependency can supply a reusable event, never additional API authority."""
        own = self.trigger_framework["requirements"].get(rid, [])
        dependencies = {tid for dep in self.tree.leaf_dependencies[rid]
                        for tid in self.trigger_framework["requirements"].get(dep, [])}
        shared = {tid for owner, ids in self.trigger_framework["requirements"].items() if owner != rid for tid in ids}
        existing = {}
        for tid, trigger in self.trigger_framework["triggers"].items():
            calls = set(extract_control_flow_obligations(trigger))
            if not (tid in own or trigger["source"] in ui_elements or (calls and tid in dependencies)):
                continue
            if not calls.issubset(backend_apis):
                if covers := shared_coverage(self.trigger_framework, self.backend, rid, tid):
                    existing[tid] = {"source": trigger["source"], "event": trigger["event"],
                                     "mode": "reuse_only", "covers": covers}
            elif trigger.get("created_by", rid) != rid or tid in shared:
                existing[tid] = {**trigger, "mode": "reuse_only", "covers": sorted(calls)}
            else:
                existing[tid] = trigger
        return existing
