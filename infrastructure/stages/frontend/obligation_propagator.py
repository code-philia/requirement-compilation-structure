"""UI Obligation Propagator with Validation and Retry.

Propagates data obligations with automatic retry on validation failure.
"""

import json
from copy import deepcopy

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.ui_primitives import get_requirement_elements
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import save_json

# Obligation Analysis Prompt
OBLIGATION_ANALYSIS_PROMPT = """# Task: UI Data Obligation Analysis

You are analyzing data obligations for UI elements in a web application. Your task is to determine what data each UI element reads/writes and how it maps to backend APIs and database fields.

## Key Concepts

**Data-flow Obligation**: Describes what data flows through the system:
- `O_UR (User-Read)`: Data that users READ from the UI (displayed to user)
- `O_UW (User-Write)`: Data that users WRITE to the UI (user input)
- `D_UI`: Frontend intermediate variables (exist in browser memory/state)
- `D_API`: Backend API input/output fields
- `D_DB`: Database fields (table.column format)

**Data Mapping**:
- Frontend variables (D_UI) map to API parameters (D_API)
- API parameters map to database fields (D_DB)
- Example: username (UI) -> api-login.input.username (API) -> User.username (DB)

**UI Element Data Field**: Each UI element has a `data` array containing:
```json
{{
  "var": "username",           // Frontend variable name
  "dtype": "string",           // Data type: string, integer, number, boolean, array, object, null
  "constraints": ["non-empty", "length 3-20"]  // Validation constraints
}}
```

## Current Requirement

**Requirement ID**: {requirement_id}
**Requirement Name**: {requirement_name}
**Description**: {requirement_description}

**Scenarios**:
{scenarios}

## Assigned UI Elements

The following UI elements have been assigned to this requirement:

{ui_elements}

## Backend APIs

The following backend APIs are available for this requirement:

{backend_apis}

## Database Schema

Relevant database entities and fields:

{database_schema}

## Your Task

For each UI element, determine:

1. **What frontend variables does this element bind to?**
   - Input fields bind to variables users write
   - Display fields bind to variables users read
   - Tables/lists bind to array variables

2. **What is the data type and constraints?**
   - string, integer, number, boolean, array, object, null
   - Constraints: non-empty, length, format, range, etc.

3. **User read/write obligations?**
   - Which variables does the user READ from this element?
   - Which variables does the user WRITE to this element?

4. **How do these variables map to backend APIs?**
   - Input variables -> API request parameters
   - Display variables -> API response fields

5. **How do backend API fields map to database?**
   - API reads from which DB fields?
   - API writes to which DB fields?

## Output Format (JSON)

Return a JSON object with these EXACT keys:

```json
{{
  "element_obligations": {{
    "UI-LOGIN-USERNAME-INPUT": {{
      "data": [
        {{
          "var": "username",
          "dtype": "string",
          "constraints": ["non-empty", "length 3-20"]
        }}
      ],
      "user_read": [],
      "user_write": ["username"],
      "api_mapping": {{
        "username": "api-login.input.username"
      }},
      "db_mapping": {{
        "username": "User.username"
      }}
    }}
  }},
  "requirement_data_flow": {{
    "user_input_vars": ["username", "password"],
    "user_display_vars": ["loginError"],
    "api_calls": {{
      "api-login": {{
        "input_vars": ["username", "password"],
        "output_vars": ["token", "errorMessage"]
      }}
    }},
    "db_read": ["User.username", "User.password_hash"],
    "db_write": []
  }},
  "verification": {{
    "user_read_complete": true,
    "user_write_complete": true,
    "api_mapping_complete": true,
    "missing_user_read": [],
    "missing_user_write": [],
    "missing_api_mapping": [],
    "explanation": "All obligations satisfied"
  }}
}}
```

## Validation Rules

1. **Element IDs**: Must match provided UI elements
2. **API mapping format**: "api-{{api-id}}.input.{{field}}" or "api-{{api-id}}.output.{{field}}"
3. **DB mapping format**: "{{Table}}.{{column}}" - must match database schema
4. **API references**: Only use APIs from "Available Backend APIs"
5. **Consistency**: user_input_vars = union of all element.user_write
6. **Completeness**: All frontend variables should map to APIs or be UI-only

Now analyze the UI elements and generate the JSON output.
"""


class UIObligationPropagator:
    """Propagates obligations with validation and retry."""

    def __init__(self, framework, requirements, schema, backend, model=None, console=None):
        self.framework = framework
        self.requirements = requirements
        self.schema = schema
        self.backend = backend
        self.tree = RequirementTree(requirements)
        self.model = model or TextModel(json_mode=True)
        self.console = console

        self.ui_primitives = {
            "elements": deepcopy(framework["elements"]),
            "pages": deepcopy(framework["pages"]),
            "requirements": deepcopy(framework["requirements"]),
            "obligations": {}
        }

    def propagate(self, arc_dir):
        """Propagate obligations for all requirements with retry."""
        if self.console:
            self.console.show("UI Obligation Propagator | Phase 2: Obligation Propagation",
                            f"Processing {len(self.tree.leaves)} leaf requirements")

        for idx, rid in enumerate(self.tree.leaves, 1):
            requirement = self.tree.requirements[rid]

            if self.console:
                self.console.show(f"Obligation Propagator | {idx}/{len(self.tree.leaves)} | {rid}",
                                f"Analyzing: {requirement['name']}")

            element_ids = self.framework["requirements"].get(rid, [])

            if not element_ids:
                if self.console:
                    self.console.show(f"Obligation Propagator | SKIP | {rid}",
                                    "No UI elements assigned")
                continue

            # Analyze with retry
            obligation_analysis = self._analyze_with_retry(requirement, element_ids, rid)

            # Fill element data fields
            self._fill_element_data(obligation_analysis)

            # Store obligation analysis
            self.ui_primitives["obligations"][rid] = obligation_analysis

            if arc_dir and idx % 10 == 0:
                save_json(arc_dir / "ui_primitives_intermediate.json", self.ui_primitives)

        # Final verification
        verification = self._verify_obligations()
        self.ui_primitives["obligation_verification"] = verification

        if self.console:
            self.console.show("UI Obligation Propagator | Complete",
                            f"Obligations assigned to {len(self.ui_primitives['obligations'])} requirements")
            if not verification["all_satisfied"]:
                self.console.show("UI Obligation Propagator | Verification Issues",
                                json.dumps(verification["issues"][:5], indent=2))

        return self.ui_primitives

    def _analyze_with_retry(self, requirement, element_ids, rid, max_retries=3):
        """Analyze with retry on validation failure."""

        # Get UI elements detail
        ui_elements = {eid: self.framework["elements"][eid]
                      for eid in element_ids
                      if eid in self.framework["elements"]}

        backend_apis = self._get_related_apis(rid)
        db_schema = self._get_relevant_schema(requirement, backend_apis)
        scenarios_text = self._format_scenarios(requirement)

        feedback = None
        for attempt in range(max_retries):
            try:
                # Build prompt with feedback
                prompt = self._build_prompt(
                    rid, requirement, scenarios_text, ui_elements,
                    backend_apis, db_schema, feedback
                )

                # Call LLM
                response = self.model.generate_json(prompt, {})
                response_text = json.dumps(response) if isinstance(response, dict) else response
                analysis = response if isinstance(response, dict) else json.loads(response_text)

                # Validate structure
                self._validate_structure(analysis)

                # Validate obligations
                validation_errors = self._validate_obligations(analysis, ui_elements, backend_apis)

                if not validation_errors:
                    # Success!
                    if self.console and attempt > 0:
                        self.console.show(f"Obligation Propagator | SUCCESS | {rid}",
                                        f"Valid obligations on attempt {attempt + 1}")
                    return analysis

                # Has errors, retry
                feedback = self._format_feedback(validation_errors, attempt + 1)

                if self.console:
                    self.console.show(f"Obligation Propagator | RETRY | {rid}",
                                    f"Attempt {attempt + 1}/{max_retries}: {len(validation_errors)} errors")

            except json.JSONDecodeError as e:
                feedback = {
                    "error_type": "JSON parsing failed",
                    "message": f"Output must be valid JSON. Error: {str(e)}",
                    "attempt": attempt + 1
                }
                if self.console:
                    self.console.show(f"Obligation Propagator | RETRY | {rid}",
                                    f"Attempt {attempt + 1}/{max_retries}: JSON parse error")

            except Exception as e:
                feedback = {
                    "error_type": "Validation error",
                    "message": str(e),
                    "attempt": attempt + 1
                }
                if self.console:
                    self.console.show(f"Obligation Propagator | RETRY | {rid}",
                                    f"Attempt {attempt + 1}/{max_retries}: {str(e)[:100]}")

        # All retries failed
        if self.console:
            self.console.show(f"Obligation Propagator | FAILED | {rid}",
                            f"Could not generate valid obligations after {max_retries} attempts")

        return self._empty_analysis()

    def _build_prompt(self, rid, requirement, scenarios_text, ui_elements,
                     backend_apis, db_schema, feedback):
        """Build prompt with optional feedback."""

        retry_feedback = ""
        if feedback:
            retry_feedback = f"""
## ⚠️ PREVIOUS ATTEMPT FAILED (Attempt {feedback.get('attempt', 0)})

**Error**: {feedback.get('error_type', 'Validation failed')}

**Issues**:
{feedback.get('message', '')}

**Fix**:
{feedback.get('fix_instructions', 'Follow validation rules strictly')}

---
"""

        # Format requirement description
        description = requirement.get("description", "")
        if isinstance(description, dict):
            requirement_description = description.get("text", "")
        else:
            requirement_description = str(description) if description else ""

        prompt_with_feedback = retry_feedback + OBLIGATION_ANALYSIS_PROMPT

        return prompt_with_feedback.format(
            requirement_id=rid,
            requirement_name=requirement["name"],
            requirement_description=requirement_description,
            scenarios=scenarios_text,
            ui_elements=json.dumps(ui_elements, ensure_ascii=False, indent=2),
            backend_apis=json.dumps(backend_apis, ensure_ascii=False, indent=2),
            database_schema=json.dumps(db_schema, ensure_ascii=False, indent=2)
        )

    def _validate_structure(self, analysis):
        """Validate analysis structure."""
        required_keys = ["element_obligations", "requirement_data_flow", "verification"]
        for key in required_keys:
            if key not in analysis:
                raise ValueError(f"Missing required key: {key}")

        for elem_id, obligation in analysis["element_obligations"].items():
            required_fields = ["data", "user_read", "user_write", "api_mapping", "db_mapping"]
            for field in required_fields:
                if field not in obligation:
                    raise ValueError(f"Element {elem_id} obligation missing field: {field}")

    def _validate_obligations(self, analysis, ui_elements, backend_apis):
        """Validate obligations."""
        errors = []

        for elem_id, obligation in analysis["element_obligations"].items():
            # Check element exists
            if elem_id not in ui_elements:
                errors.append({
                    "element": elem_id,
                    "error": f"Element '{elem_id}' not in provided UI elements"
                })
                continue

            # Validate data declarations
            for data_item in obligation.get("data", []):
                if "var" not in data_item or "dtype" not in data_item:
                    errors.append({
                        "element": elem_id,
                        "error": "Data item missing 'var' or 'dtype'"
                    })

            # Check API mappings reference valid APIs
            for var, api_field in obligation.get("api_mapping", {}).items():
                if "." in api_field:
                    api_id = api_field.split(".")[0]
                    if api_id not in backend_apis:
                        errors.append({
                            "element": elem_id,
                            "variable": var,
                            "api_mapping": api_field,
                            "error": f"API '{api_id}' not in available backend APIs"
                        })

        return errors

    def _format_feedback(self, errors, attempt):
        """Format errors into feedback."""
        messages = []
        fix_instructions = []

        for error in errors:
            elem_id = error.get("element", "unknown")
            if "api_mapping" in error:
                messages.append(f"- Element '{elem_id}': Invalid API mapping '{error['api_mapping']}'")
                fix_instructions.append(f"Use only APIs from 'Available Backend APIs' section")
            else:
                messages.append(f"- Element '{elem_id}': {error.get('error', 'Unknown error')}")

        return {
            "error_type": "Validation errors",
            "message": "\n".join(messages),
            "fix_instructions": "\n".join(fix_instructions) if fix_instructions else "Fix all validation errors",
            "attempt": attempt
        }

    def _format_scenarios(self, requirement):
        """Format scenarios."""
        text = ""
        for scenario in requirement.get("scenarios", []):
            text += f"\n**Scenario**: {scenario.get('name', scenario.get('id', ''))}\n"
            for step in scenario.get("steps", []):
                text += f"  - Given: {step.get('Given', '')}\n"
                text += f"  - When: {step.get('When', '')}\n"
                text += f"  - Then: {step.get('Then', '')}\n"
        return text

    def _empty_analysis(self):
        """Empty analysis structure."""
        return {
            "element_obligations": {},
            "requirement_data_flow": {
                "user_input_vars": [],
                "user_display_vars": [],
                "api_calls": {},
                "db_read": [],
                "db_write": []
            },
            "verification": {
                "user_read_complete": False,
                "user_write_complete": False,
                "api_mapping_complete": False,
                "missing_user_read": [],
                "missing_user_write": [],
                "missing_api_mapping": [],
                "explanation": "Analysis failed"
            }
        }

    def _fill_element_data(self, analysis):
        """Fill element data fields."""
        for elem_id, obligation in analysis["element_obligations"].items():
            if elem_id in self.ui_primitives["elements"]:
                elem = self.ui_primitives["elements"][elem_id]
                elem["data"] = obligation["data"]
                elem["user_read"] = obligation["user_read"]
                elem["user_write"] = obligation["user_write"]
                elem["api_mapping"] = obligation["api_mapping"]
                elem["db_mapping"] = obligation["db_mapping"]

                if self.console:
                    self.console.show(f"Obligation Propagator | Element | {elem_id}",
                                    f"Data: {len(obligation['data'])} vars, "
                                    f"Read: {len(obligation['user_read'])}, "
                                    f"Write: {len(obligation['user_write'])}")

    def _get_related_apis(self, rid):
        """Get related backend APIs."""
        api_dict = {}
        if rid in self.backend.get("requirements", {}):
            for api_id in self.backend["requirements"][rid]:
                if api_id in self.backend["apis"]:
                    api_dict[api_id] = self.backend["apis"][api_id]
        return api_dict

    def _get_relevant_schema(self, requirement, backend_apis):
        """Get relevant database schema."""
        relevant_entities = {}
        for api in backend_apis.values():
            obligation = api.get("data_obligation", api)
            for field in obligation.get("read", []) + obligation.get("write", []):
                if "." in field:
                    entity_name = field.split(".")[0]
                    if entity_name in self.schema.get("entities", {}):
                        relevant_entities[entity_name] = self.schema["entities"][entity_name]

        if not relevant_entities and "entities" in self.schema:
            relevant_entities = self.schema["entities"]

        return {"entities": relevant_entities}

    def _verify_obligations(self):
        """Verify obligation conservation."""
        issues = []
        satisfied_count = 0
        total_count = len(self.ui_primitives["obligations"])

        for rid, analysis in self.ui_primitives["obligations"].items():
            verification = analysis.get("verification", {})

            if not verification.get("user_read_complete", False):
                issues.append({
                    "requirement": rid,
                    "type": "incomplete_user_read",
                    "missing": verification.get("missing_user_read", [])
                })

            if not verification.get("user_write_complete", False):
                issues.append({
                    "requirement": rid,
                    "type": "incomplete_user_write",
                    "missing": verification.get("missing_user_write", [])
                })

            if not verification.get("api_mapping_complete", False):
                issues.append({
                    "requirement": rid,
                    "type": "incomplete_api_mapping",
                    "missing": verification.get("missing_api_mapping", [])
                })

            if (verification.get("user_read_complete", False) and
                verification.get("user_write_complete", False) and
                verification.get("api_mapping_complete", False)):
                satisfied_count += 1

        return {
            "all_satisfied": len(issues) == 0,
            "satisfied_count": satisfied_count,
            "total_count": total_count,
            "satisfaction_rate": satisfied_count / total_count if total_count > 0 else 0,
            "issues": issues
        }
