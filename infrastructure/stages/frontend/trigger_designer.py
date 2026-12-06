"""Trigger Designer with Obligation Verification and Retry Logic.

This module analyzes requirements and generates trigger primitives with
complete validation and automatic retry on obligation violations.
"""

import json
from copy import deepcopy

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.trigger_primitives import (
    validate_trigger_framework,
    verify_obligation_conservation,
    extract_control_flow_obligations,
    validate_trigger
)
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import save_json


# Trigger Design Prompt (with retry support)
TRIGGER_DESIGN_PROMPT_BASE = """# Task: Trigger Primitive Design

You are designing trigger primitives for a web application. Triggers describe how user interactions (clicks, form submissions, etc.) trigger actions (API calls, UI updates).

{retry_feedback}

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
   - Navigate to another page
   - Description covers: destination and parameters

## Current Requirement

**Requirement ID**: {requirement_id}
**Requirement Name**: {requirement_name}
**Description**: {requirement_description}

**Scenarios**:
{scenarios}

## UI Elements for This Requirement

{ui_elements}

## Available Backend APIs

{backend_apis}

## ⚠️ CRITICAL: Required Control-Flow Obligations

This requirement MUST call ALL of these backend APIs through triggers:
{required_apis}

**You MUST ensure that your triggers' actions collectively call every API in the list above.**
Missing any required API will cause validation failure.

## Existing Triggers (for reference/reuse)

{existing_triggers}

## Output Format (JSON)

Return a JSON object with these EXACT keys:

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
5. **Step mapping**: Every scenario step MUST be mapped in `step_triggers` (use [] if no triggers)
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
        """Design triggers for all requirements."""
        if self.console:
            self.console.show("Trigger Designer | Designing interaction triggers",
                            f"Processing {len(self.tree.leaves)} leaf requirements")

        for idx, rid in enumerate(self.tree.leaves, 1):
            requirement = self.tree.requirements[rid]

            if self.console:
                self.console.show(f"Trigger Designer | {idx}/{len(self.tree.leaves)} | {rid}",
                                f"Analyzing: {requirement['name']}")

            ui_element_ids = self.ui_primitives.get("requirements", {}).get(rid, [])

            if not ui_element_ids:
                if self.console:
                    self.console.show(f"Trigger Designer | SKIP | {rid}",
                                    "No UI elements for this requirement")
                self.trigger_framework["requirements"][rid] = []
                for step in self.tree.own_steps.get(rid, []):
                    self.trigger_framework["steps"][step] = []
                continue

            # Design with retry on validation failure
            trigger_proposal = self._design_with_retry(requirement, ui_element_ids, rid)

            self._merge_proposal(trigger_proposal, rid)

            if arc_dir and idx % 10 == 0:
                save_json(arc_dir / "trigger_framework_intermediate.json", self.trigger_framework)

        validation = validate_trigger_framework(
            self.trigger_framework,
            self.ui_primitives,
            self.backend
        )

        if self.console:
            self.console.show("Trigger Designer | Complete",
                            f"Designed {validation['stats']['triggers']} triggers")
            if not validation["valid"]:
                self.console.show("Trigger Designer | Validation Errors",
                                json.dumps(validation["errors"][:5], indent=2))

        self.trigger_framework["validation"] = validation
        return self.trigger_framework

    def _design_with_retry(self, requirement, ui_element_ids, rid, max_retries=3):
        """Design triggers with automatic retry on validation failure."""

        ui_elements = {eid: self.ui_primitives["elements"][eid]
                      for eid in ui_element_ids
                      if eid in self.ui_primitives.get("elements", {})}
        backend_apis = self._get_backend_apis(rid)
        required_apis = list(backend_apis.keys())
        existing_triggers = self._get_existing_triggers(rid)

        scenarios_text = self._format_scenarios(requirement)

        feedback = None
        for attempt in range(max_retries):
            try:
                # Build prompt with feedback if retrying
                prompt = self._build_prompt(
                    rid, requirement, scenarios_text, ui_elements,
                    backend_apis, required_apis, existing_triggers, feedback
                )

                # Call LLM
                response = self.model.generate_json(prompt, {})
                response_text = json.dumps(response) if isinstance(response, dict) else response
                proposal = response if isinstance(response, dict) else json.loads(response_text)

                # Step 1: Validate structure
                self._validate_structure(proposal, requirement)

                # Step 2: Validate triggers
                validation_errors = self._validate_triggers(proposal, ui_elements, backend_apis)

                # Step 3: Verify obligations
                obligation_errors = self._verify_obligations(proposal, required_apis, ui_elements)

                all_errors = validation_errors + obligation_errors

                if not all_errors:
                    # Success!
                    if self.console and attempt > 0:
                        self.console.show(f"Trigger Designer | SUCCESS | {rid}",
                                        f"Valid triggers on attempt {attempt + 1}")
                    return proposal

                # Has errors, retry with feedback
                feedback = self._format_feedback(all_errors, attempt + 1)

                if self.console:
                    self.console.show(f"Trigger Designer | RETRY | {rid}",
                                    f"Attempt {attempt + 1}/{max_retries}: {len(all_errors)} errors")

            except json.JSONDecodeError as e:
                feedback = {
                    "error_type": "JSON parsing failed",
                    "message": f"Output must be valid JSON. Error: {str(e)}",
                    "attempt": attempt + 1
                }
                if self.console:
                    self.console.show(f"Trigger Designer | RETRY | {rid}",
                                    f"Attempt {attempt + 1}/{max_retries}: JSON parse error")

            except Exception as e:
                feedback = {
                    "error_type": "Unexpected error",
                    "message": str(e),
                    "attempt": attempt + 1
                }
                if self.console:
                    self.console.show(f"Trigger Designer | RETRY | {rid}",
                                    f"Attempt {attempt + 1}/{max_retries}: {str(e)[:100]}")

        # All retries failed
        if self.console:
            self.console.show(f"Trigger Designer | FAILED | {rid}",
                            f"Could not generate valid triggers after {max_retries} attempts")

        return self._empty_proposal(requirement, rid)

    def _build_prompt(self, rid, requirement, scenarios_text, ui_elements,
                     backend_apis, required_apis, existing_triggers, feedback):
        """Build prompt with optional feedback for retry."""

        retry_feedback = ""
        if feedback:
            retry_feedback = f"""
## ⚠️ PREVIOUS ATTEMPT FAILED (Attempt {feedback.get('attempt', 0)})

**Error Type**: {feedback.get('error_type', 'Validation failed')}

**Issues Found**:
{feedback.get('message', 'Please fix the issues below')}

**What to fix**:
{feedback.get('fix_instructions', 'Follow the validation rules strictly')}

---
"""

        # Format requirement description
        description = requirement.get("description", "")
        if isinstance(description, dict):
            requirement_description = description.get("text", "")
        else:
            requirement_description = str(description) if description else ""

        return TRIGGER_DESIGN_PROMPT_BASE.format(
            retry_feedback=retry_feedback,
            requirement_id=rid,
            requirement_name=requirement["name"],
            requirement_description=requirement_description,
            scenarios=scenarios_text,
            ui_elements=json.dumps(ui_elements, ensure_ascii=False, indent=2),
            backend_apis=json.dumps(backend_apis, ensure_ascii=False, indent=2),
            required_apis=json.dumps(required_apis, ensure_ascii=False, indent=2),
            existing_triggers=json.dumps(existing_triggers, ensure_ascii=False, indent=2)
        )

    def _validate_structure(self, proposal, requirement):
        """Validate proposal structure."""
        required_keys = ["triggers", "requirement_triggers", "step_triggers"]
        for key in required_keys:
            if key not in proposal:
                raise ValueError(f"Missing required key: {key}")

        for trigger_id, trigger in proposal["triggers"].items():
            required_fields = ["id", "source", "event", "read", "action", "write"]
            for field in required_fields:
                if field not in trigger:
                    raise ValueError(f"Trigger {trigger_id} missing field: {field}")

    def _validate_triggers(self, proposal, ui_elements, backend_apis):
        """Validate triggers against UI elements and backend APIs."""
        errors = []

        for trigger_id, trigger in proposal["triggers"].items():
            # Validate source
            source = trigger.get("source")
            if source not in ui_elements:
                errors.append({
                    "trigger": trigger_id,
                    "field": "source",
                    "value": source,
                    "error": f"Source UI element '{source}' does not exist in provided UI elements"
                })

            # Validate actions
            for idx, action in enumerate(trigger.get("action", [])):
                if action.get("kind") == "api":
                    api_id = action.get("api")
                    if not api_id:
                        errors.append({
                            "trigger": trigger_id,
                            "action_index": idx,
                            "error": "API action missing 'api' field"
                        })
                    elif api_id not in backend_apis:
                        errors.append({
                            "trigger": trigger_id,
                            "action_index": idx,
                            "api": api_id,
                            "error": f"API '{api_id}' not in available backend APIs"
                        })

                elif action.get("kind") == "ui":
                    ui_id = action.get("ui")
                    if not ui_id:
                        errors.append({
                            "trigger": trigger_id,
                            "action_index": idx,
                            "error": "UI action missing 'ui' field"
                        })
                    elif ui_id not in ui_elements:
                        errors.append({
                            "trigger": trigger_id,
                            "action_index": idx,
                            "ui": ui_id,
                            "error": f"UI element '{ui_id}' not found"
                        })

        return errors

    def _verify_obligations(self, proposal, required_apis, ui_elements):
        """Verify control-flow obligations."""
        errors = []

        # Collect all API calls from triggers
        called_apis = set()
        for trigger in proposal["triggers"].values():
            for action in trigger.get("action", []):
                if action.get("kind") == "api":
                    called_apis.add(action["api"])

        # Check if all required APIs are called
        required_set = set(required_apis)
        missing_apis = required_set - called_apis

        if missing_apis:
            errors.append({
                "type": "missing_control_flow_obligations",
                "missing_apis": list(missing_apis),
                "error": f"These required APIs are not called by any trigger: {list(missing_apis)}"
            })

        return errors

    def _format_feedback(self, errors, attempt):
        """Format errors into feedback for LLM."""
        messages = []
        fix_instructions = []

        for error in errors:
            if "trigger" in error:
                trigger_id = error["trigger"]
                if "source" in error:
                    messages.append(f"- Trigger '{trigger_id}': Invalid source '{error['value']}' - must be a valid UI element ID from provided elements")
                    fix_instructions.append(f"Change trigger '{trigger_id}' source to a valid UI element ID")
                elif "api" in error:
                    messages.append(f"- Trigger '{trigger_id}' action {error.get('action_index', '?')}: API '{error['api']}' not found")
                    fix_instructions.append(f"Use only APIs from the 'Available Backend APIs' section")
                else:
                    messages.append(f"- Trigger '{trigger_id}': {error.get('error', 'Unknown error')}")
            elif error.get("type") == "missing_control_flow_obligations":
                missing = error["missing_apis"]
                messages.append(f"- CRITICAL: Missing required API calls: {missing}")
                fix_instructions.append(f"ADD triggers that call these APIs: {missing}")
                fix_instructions.append(f"These APIs MUST be called - this is a control-flow obligation")
            else:
                messages.append(f"- {error.get('error', str(error))}")

        return {
            "error_type": "Validation errors",
            "message": "\n".join(messages),
            "fix_instructions": "\n".join(fix_instructions),
            "attempt": attempt
        }

    def _format_scenarios(self, requirement):
        """Format scenarios for prompt."""
        text = ""
        for scenario in requirement.get("scenarios", []):
            text += f"\n**Scenario**: {scenario.get('name', scenario.get('id', ''))}\n"
            for step in scenario.get("steps", []):
                text += f"  - Given: {step.get('Given', '')}\n"
                text += f"  - When: {step.get('When', '')}\n"
                text += f"  - Then: {step.get('Then', '')}\n"
                text += f"  - Step ID: {step.get('id', 'unknown')}\n"
        return text

    def _empty_proposal(self, requirement, rid):
        """Return empty proposal."""
        step_triggers = {}
        for scenario in requirement.get("scenarios", []):
            for step in scenario.get("steps", []):
                step_triggers[step.get("id", "unknown")] = []
        return {
            "triggers": {},
            "requirement_triggers": [],
            "step_triggers": step_triggers
        }

    def _merge_proposal(self, proposal, rid):
        """Merge proposal into framework."""
        for trigger_id, trigger in proposal.get("triggers", {}).items():
            if trigger_id not in self.trigger_framework["triggers"]:
                self.trigger_framework["triggers"][trigger_id] = {
                    **trigger,
                    "created_by": rid,
                    "control_flow_obligations": extract_control_flow_obligations(trigger)
                }
                if self.console:
                    self.console.show(f"Trigger Designer | New Trigger | {trigger_id}",
                                    f"Source: {trigger['source']}, Event: {trigger['event']}")
            else:
                self.trigger_framework["triggers"][trigger_id].update(trigger)

        self.trigger_framework["requirements"][rid] = proposal.get("requirement_triggers", [])
        self.trigger_framework["steps"].update(proposal.get("step_triggers", {}))

    def _get_backend_apis(self, rid):
        """Get backend APIs for requirement."""
        api_dict = {}
        if rid in self.backend.get("requirements", {}):
            for api_id in self.backend["requirements"][rid]:
                if api_id in self.backend["apis"]:
                    api_dict[api_id] = self.backend["apis"][api_id]
        return api_dict

    def _get_existing_triggers(self, rid):
        """Get triggers from dependencies."""
        existing = {}
        for dep_rid in self.tree.leaf_dependencies.get(rid, []):
            if dep_rid in self.trigger_framework["requirements"]:
                for trigger_id in self.trigger_framework["requirements"][dep_rid]:
                    if trigger_id in self.trigger_framework["triggers"]:
                        existing[trigger_id] = self.trigger_framework["triggers"][trigger_id]
        return existing
