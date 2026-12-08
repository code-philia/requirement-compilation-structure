"""Trigger Designer with Obligation Verification and Retry Logic.

This module analyzes requirements and generates trigger primitives with
complete validation and automatic retry on obligation violations.
"""

import json

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.trigger_primitives import (
    is_id_list,
    validate_trigger,
    validate_trigger_framework,
    extract_control_flow_obligations,
    verify_obligation_conservation,
)
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
from infrastructure.utils.files import save_json


# Trigger Design Prompt (with retry support)
TRIGGER_DESIGN_PROMPT_BASE = """# Task: Trigger Primitive Design

You are designing trigger primitives for a web application. Triggers describe how user interactions (clicks, form submissions, etc.) trigger actions (API calls, UI updates).

## Key Concepts

**Trigger Primitive**: A behavioral specification with the following structure:

```json
{{
  "id": "TR-LOGIN-SUBMIT",
  "source": "UI-LOGIN-SUBMIT-BUTTON",
  "event": "click",
  "guard": "form is valid",
  "read": ["username", "password"],
  "action": [
    {{
      "kind": "api",
      "api": "api-login",
      "description": "Submit username and password to login API; on success set token and navigate to dashboard; on error show error message"
    }}
  ],
  "write": ["authToken", "loginError"]
}}
```

**Fields:**
- `id`: Unique identifier (format: TR-<FEATURE>-<ACTION>)
- `source`: UI element ID that emits the event (MUST exist in provided UI elements)
- `event`: Interaction event (click, submit, change, mount, focus, blur)
- `guard`: Optional condition (plain language), null if always enabled
- `read`: Frontend variables consumed (MUST exist in UI element data or parent elements)
- `action`: **Ordered array** of actions to execute
- `write`: Frontend variables updated/produced (should be declared in UI elements)

**Action Types:**
1. **API action** (`kind: "api"`):
   - Call a backend API (api field MUST be in available APIs)
   - Description covers: input source, success/error handling, state updates

2. **UI action** (`kind: "ui"`):
   - Update UI element state (ui field MUST be valid UI element ID)
   - Description covers: what gets updated and why

3. **Navigation action** (`kind: "navigation"`):
   - Set `page` to a page ID from Available Pages, or `ui` to an existing UI element ID.
   - A URL in `description` is explanatory and does not set the destination.
   - Example: `{{"kind":"navigation","page":"PAGE-DESTINATION","description":"Open the selected section"}}`.

## Current Requirement

**Requirement ID**: {requirement_id}
**Requirement Name**: {requirement_name}
**Description**: {requirement_description}

**Scenarios**:
{scenarios}

## UI Elements for This Requirement

{ui_elements}

## Available Pages

{pages}

## Available Backend APIs

{backend_apis}

## ⚠️ CRITICAL: Required Control-Flow Obligations

This requirement MUST call ALL of these backend APIs through triggers:
{required_apis}

**You MUST ensure that your triggers' actions collectively call every API in the list above.**
Missing any required API will cause validation failure.

## Existing Triggers (read-only)

{existing_triggers}

Reuse an existing trigger by listing its ID in requirement_triggers and relevant step_triggers.
Do not redeclare it. New trigger definitions must use fresh IDs and be listed in requirement_triggers.
Retain the existing action order and API calls when a scenario depends on a shared trigger.

## Output Format (JSON)

If the request includes repair feedback, fix those errors in a complete replacement proposal.
Return a JSON object with these exact keys:

```json
{{
  "triggers": {{
    "TR-ID": {{
      "id": "TR-ID",
      "source": "UI-ELEMENT-ID",
      "event": "click",
      "guard": null,
      "read": ["var1", "var2"],
      "action": [
        {{
          "kind": "api",
          "api": "api-id",
          "description": "..."
        }}
      ],
      "write": ["var3"]
    }}
  }},
  "requirement_triggers": ["TR-ID"],
  "step_triggers": {{
    "STEP-ID": ["TR-ID"]
  }}
}}
```

## Validation Rules (MUST FOLLOW)

1. **Source validation**: Every trigger's `source` MUST be a valid UI element ID from the provided elements
2. **API validation**: Every API action's `api` field MUST be in the available backend APIs
3. **Variable validation**: Variables in `read` should exist in UI element data (or parent elements)
4. **Control-flow obligation**: ALL required APIs MUST be called by at least one trigger's action
5. **Step mapping**: Map each supplied scenario step ID in `step_triggers`. Use [] only when
   that step has no trigger. A step can reference only triggers in `requirement_triggers`.
6. **Action order**: Actions execute in array order; order matters for correctness

## Common Patterns

**Form submission with API call:**
```json
{{
  "source": "UI-SUBMIT-BUTTON",
  "event": "click",
  "read": ["field1", "field2"],
  "action": [
    {{
      "kind": "api",
      "api": "api-create",
      "description": "Submit field1 and field2; on success clear form and show message; on error show validation errors"
    }}
  ],
  "write": ["formErrors", "successMessage"]
}}
```

**Page mount (data loading):**
```json
{{
  "source": "UI-PAGE-ROOT",
  "event": "mount",
  "read": [],
  "action": [
    {{
      "kind": "api",
      "api": "api-load-data",
      "description": "Load data on mount; populate list on success; show error on failure"
    }}
  ],
  "write": ["dataList", "loadError"]
}}
```

Now design the triggers ensuring ALL validation rules are satisfied.
"""


class TriggerDesigner:
    """Designs trigger primitives with obligation verification and retry."""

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
                required_apis = self.backend.get("requirements", {}).get(rid, [])
                if required_apis:
                    failures.append({"type": "missing_ui_elements", "requirement_id": rid,
                                     "error": f"No UI elements can provide triggers for required APIs: {required_apis}"})
                else:
                    self.trigger_framework["requirements"][rid] = []
                    self.trigger_framework["steps"].update({sid: [] for sid in self.tree.own_steps[rid]})
                continue

            candidate, errors = self._design_with_retry(rid, requirement, element_ids)
            if errors:
                failures.append({"type": "trigger_proposal_rejected" if candidate is None else "trigger_proposal_fallback",
                                 "requirement_id": rid,
                                 "error": "No valid trigger proposal was accepted" if candidate is None else
                                          "Retained usable triggers after exhausting retries",
                                 "diagnostics": errors})
            if candidate is None:
                continue
            self.trigger_framework = candidate

            if arc_dir and index % 10 == 0:
                save_json(arc_dir / "trigger_framework_intermediate.json", self.trigger_framework)

        validation = validate_trigger_framework(self.trigger_framework, self.ui_primitives, self.backend)
        validation["errors"].extend(failures)
        validation["valid"] = not validation["errors"]
        self.trigger_framework["validation"] = validation
        if self.console:
            self.console.show("Trigger Designer | Accepted" if validation["valid"] else "Trigger Designer | Issues",
                              f"{validation['stats']['triggers']} validated triggers, {len(validation['errors'])} errors")
        return self.trigger_framework

    def _design_with_retry(self, rid, requirement, element_ids, max_retries=3):
        all_elements = self.ui_primitives["elements"]
        ui_elements = {eid: all_elements[eid] for eid in element_ids if eid in all_elements}
        pages = {pid: {"route": page.get("route"), "root": page.get("root"), "name": page.get("name")}
                 for pid, page in self.ui_primitives.get("pages", {}).items()}
        required_apis = self.backend.get("requirements", {}).get(rid, [])
        backend_apis = {aid: self.backend["apis"][aid] for aid in required_apis if aid in self.backend["apis"]}
        api_contracts = {
            aid: {key: api[key] for key in ("signature", "request", "response", "precondition", "postcondition")
                  if key in api}
            for aid, api in backend_apis.items()
        }
        element_context = {eid: {key: value for key, value in element.items()
                                 if key not in {"created_by", "db_mapping", "component"}}
                           for eid, element in ui_elements.items()}
        existing = self._get_existing_triggers(rid, ui_elements)
        prompt = TRIGGER_DESIGN_PROMPT_BASE.format(
            requirement_id=rid,
            requirement_name=requirement["name"],
            requirement_description=requirement["description"],
            scenarios=self.tree.concatenated_steps(rid),
            ui_elements=json.dumps(element_context, ensure_ascii=False, separators=(",", ":")),
            pages=json.dumps(pages, ensure_ascii=False),
            backend_apis=json.dumps(api_contracts, ensure_ascii=False, separators=(",", ":")),
            required_apis=json.dumps(required_apis, ensure_ascii=False),
            existing_triggers=json.dumps(existing, ensure_ascii=False, separators=(",", ":")),
        )
        feedback = {}
        errors = []
        fallback = None
        fallback_errors = []
        for attempt in range(1, max_retries + 1):
            proposal = None
            try:
                proposal = self.model.generate_json(prompt, feedback)
                candidate = self._candidate(rid, proposal, ui_elements, backend_apis, existing)
                validation = validate_trigger_framework(candidate, self.ui_primitives, self.backend)
                verification = verify_obligation_conservation(candidate, self.ui_primitives, self.backend, self.requirements)
                errors = [*validation["errors"], *[issue for issue in verification["issues"]
                                                  if issue["requirement"] == rid and issue.get("severity") != "warning"]]
                if not errors:
                    return candidate, []
            except ModelRequestError as error:
                if not error.retryable:
                    raise
                errors = [{"type": "model_request", "error": str(error)}]
            except (ValueError, IncompleteModelStreamError) as error:
                errors = [{"type": "invalid_proposal", "error": str(error)}]

            if isinstance(proposal, dict) and isinstance(proposal.get("triggers"), dict):
                usable = self._fallback_candidate(rid, proposal, ui_elements, backend_apis, existing)
                if fallback is None or usable["requirements"][rid]:
                    fallback = usable
                    fallback_errors = errors
            feedback = {"repair": {"attempt": attempt, "errors": errors,
                                    "instruction": "Return a complete proposal addressing these errors. "
                                                   "Existing triggers can only be reused by ID."}}
            if proposal is not None and len(json.dumps(proposal, ensure_ascii=False)) <= 24000:
                feedback["repair"]["rejected_proposal"] = proposal
            if self.console:
                status = "RETRY" if attempt < max_retries else "FAILED"
                self.console.show(f"Trigger Designer | {status} | {rid}",
                                  f"Attempt {attempt}/{max_retries} rejected. "
                                  + json.dumps(errors, ensure_ascii=False))
        if fallback is None:
            return None, errors
        if fallback_errors != errors:
            fallback_errors = [*fallback_errors, *errors]
        return fallback, fallback_errors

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
        if not isinstance(proposal, dict) or set(proposal) != {"triggers", "requirement_triggers", "step_triggers"}:
            raise ValueError("Return exactly triggers, requirement_triggers and step_triggers in a JSON object")
        proposed = proposal["triggers"]
        trigger_ids = proposal["requirement_triggers"]
        step_map = proposal["step_triggers"]
        if not isinstance(proposed, dict) or not is_id_list(trigger_ids) or not isinstance(step_map, dict):
            raise ValueError("triggers and step_triggers must be objects; requirement_triggers must be an array of IDs")
        errors = []
        step_ids = set(self.tree.own_steps[rid])
        missing_steps, unknown_steps = step_ids - step_map.keys(), step_map.keys() - step_ids
        if missing_steps or unknown_steps:
            errors.append(f"Step mapping for {rid}: missing {sorted(missing_steps)}, unknown {sorted(unknown_steps)}")

        accepted = self.trigger_framework
        triggers = dict(accepted["triggers"])
        new_ids = proposed.keys() - triggers.keys()
        for trigger_id, trigger in proposed.items():
            if isinstance(trigger, dict) and trigger.get("id") != trigger_id:
                errors.append(f"Trigger {trigger_id} must have a matching id field")
                continue
            if trigger_id in triggers:
                old = triggers[trigger_id]
                metadata = {"created_by", "control_flow_obligations"}
                if trigger_id in existing and isinstance(trigger, dict) and (
                    {key: value for key, value in trigger.items() if key not in metadata}
                    == {key: value for key, value in old.items() if key not in metadata}
                ):
                    continue
                errors.append(f"Trigger {trigger_id} already belongs to {old['created_by']}; "
                              "reference the accepted trigger by ID or use a fresh ID")
                continue
            try:
                validate_trigger(trigger, self.ui_primitives["elements"], backend_apis,
                                 self.ui_primitives.get("pages", {}))
            except ValueError as error:
                errors.append(f"{trigger_id}: {error}")
                continue
            if trigger["source"] not in ui_elements:
                errors.append(f"Trigger {trigger_id} source {trigger['source']} is outside requirement {rid}")
                continue
            triggers[trigger_id] = {**trigger, "created_by": rid,
                                    "control_flow_obligations": extract_control_flow_obligations(trigger)}

        linked = set(trigger_ids)
        unavailable = linked - (new_ids | existing.keys())
        unlinked = new_ids - linked
        if unavailable or unlinked:
            errors.append(f"Trigger links for {rid}: unavailable IDs {sorted(unavailable)}, "
                          f"new triggers missing from requirement_triggers {sorted(unlinked)}")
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
