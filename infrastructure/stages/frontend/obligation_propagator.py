"""UI Obligation Propagator with Validation and Retry.

Propagates data obligations with automatic retry on validation failure.
"""

import json
from copy import deepcopy

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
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

The scenario and available contracts govern the data shown by the UI. For a table column,
use the actual response item field or explain a valid UI-only derivation such as a row number.
If the framework introduced an optional column that the source does not require and the API
does not provide, use the repair feedback to request removal with an optional top-level column_repairs array.
Each entry is {{"element_id":"UI-TABLE-ID","data_index":"field","reason":"not required by the scenario and absent from the API response"}}.
Do not remove a source-required column to make validation pass. If a source-required field
has no provider, keep it in missing_api_mapping and explain which contract needs revision.
When repair feedback is attached, fix the named problems and return the complete analysis.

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

            if obligation_analysis.get("status") == "FALLBACK":
                for previous in self.ui_primitives["obligations"].values():
                    if previous.get("status") in {"FAILED", "FALLBACK"}:
                        continue
                    for eid in previous["element_obligations"]:
                        obligation_analysis["element_obligations"].pop(eid, None)

            # Fill element data fields
            self._apply_analysis(obligation_analysis)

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
        elements = self.ui_primitives["elements"]
        ui_elements = {eid: elements[eid] for eid in element_ids if eid in elements}

        backend_apis = self._get_related_apis(rid)
        db_schema = self._get_relevant_schema(requirement, backend_apis)
        prompt = self._build_prompt(rid, requirement, self.tree.concatenated_steps(rid), ui_elements,
                                    backend_apis, db_schema)
        feedback = {}
        errors = []
        known_gaps = {}
        last_usable = None
        last_usable_errors = []
        for attempt in range(1, max_retries + 1):
            analysis = None
            usable = None
            try:
                analysis = self.model.generate_json(prompt, feedback)
                self._validate_structure(analysis)
                errors = self._validate_obligations(analysis, ui_elements, backend_apis)
                issues = self._verification_issues(rid, analysis["verification"])
                invalid_elements = {error["element"] for error in errors}
                usable = {**analysis, "element_obligations": {
                    eid: obligation for eid, obligation in analysis["element_obligations"].items()
                    if eid not in invalid_elements
                }}
                usable.pop("column_repairs", None)
                errors.extend(issues)
                known_gaps.update(self._find_column_gaps(analysis, ui_elements, issues))
                errors.extend(self._validate_column_repairs(rid, analysis, ui_elements, backend_apis, known_gaps))
                if not errors:
                    return analysis
            except ModelRequestError as error:
                if not error.retryable:
                    raise
                errors = [{"type": "model_request", "error": str(error)}]
            except (ValueError, IncompleteModelStreamError) as error:
                errors = [{"type": "invalid_obligation_analysis", "error": str(error)}]

            if usable is not None and (last_usable is None or usable["element_obligations"]):
                last_usable = usable
                last_usable_errors = errors
            repair = {"attempt": attempt, "issues": errors, "table_column_gaps": list(known_gaps.values()),
                      "instruction": "Resolve the named mappings using the supplied contracts. For an optional unsupported "
                                     "column return a column_repairs entry, retaining source-required columns."}
            if analysis is not None and len(json.dumps(analysis, ensure_ascii=False)) <= 24000:
                repair["rejected_analysis"] = analysis
            feedback = {"repair": repair}
            if self.console:
                status = "RETRY" if attempt < max_retries else "FAILED"
                self.console.show(f"Obligation Propagator | {status} | {rid}",
                                  f"Attempt {attempt}/{max_retries} rejected. " + json.dumps(errors, ensure_ascii=False))

        if last_usable is not None:
            if last_usable_errors != errors:
                last_usable_errors = [*last_usable_errors, *errors]
            if self.console:
                self.console.show(f"Obligation Propagator | Fallback | {rid}",
                                  "Retaining the latest usable element bindings with unresolved diagnostics")
            return {**last_usable, "status": "FALLBACK", "diagnostics": last_usable_errors,
                    "unresolved_columns": list(known_gaps.values())}
        return {"element_obligations": {}, "status": "FAILED", "diagnostics": errors,
                "unresolved_columns": list(known_gaps.values())}

    def _build_prompt(self, rid, requirement, scenarios_text, ui_elements, backend_apis, db_schema):

        # Format requirement description
        description = requirement.get("description", "")
        if isinstance(description, dict):
            requirement_description = description.get("text", "")
        else:
            requirement_description = str(description) if description else ""

        return OBLIGATION_ANALYSIS_PROMPT.format(
            requirement_id=rid,
            requirement_name=requirement["name"],
            requirement_description=requirement_description,
            scenarios=scenarios_text,
            ui_elements=json.dumps(ui_elements, ensure_ascii=False, separators=(",", ":")),
            backend_apis=json.dumps(backend_apis, ensure_ascii=False, separators=(",", ":")),
            database_schema=json.dumps(db_schema, ensure_ascii=False, separators=(",", ":"))
        )

    def _validate_structure(self, analysis):
        if not isinstance(analysis, dict):
            raise ValueError("Obligation analysis must be an object")
        for key in ("element_obligations", "requirement_data_flow", "verification"):
            if not isinstance(analysis.get(key), dict):
                raise ValueError(f"{key} must be an object")
        for eid, obligation in analysis["element_obligations"].items():
            if not isinstance(obligation, dict):
                raise ValueError(f"{eid}: obligation must be an object")
            for field in ("data", "user_read", "user_write"):
                if not isinstance(obligation.get(field), list):
                    raise ValueError(f"{eid}: {field} must be an array")
            for field in ("api_mapping", "db_mapping"):
                mappings = obligation.get(field)
                if not isinstance(mappings, dict) or not all(isinstance(value, str) for value in mappings.values()):
                    raise ValueError(f"{eid}: {field} must map variable names to strings")
            if not all(isinstance(item, dict) for item in obligation["data"]):
                raise ValueError(f"{eid}: data entries must be objects")

    @staticmethod
    def _verification_issues(rid, verification):
        issues = []
        for name in ("user_read", "user_write", "api_mapping"):
            missing = verification.get(f"missing_{name}", [])
            if not isinstance(missing, list) or not all(isinstance(item, str) for item in missing):
                raise ValueError(f"missing_{name} must be an array of strings")
            if verification.get(f"{name}_complete") is not True or missing:
                issues.append({"requirement": rid, "type": f"incomplete_{name}", "missing": missing,
                               "explanation": verification.get("explanation", "")})
        return issues

    @staticmethod
    def _find_column_gaps(analysis, ui_elements, issues):
        missing = {var for issue in issues if issue["type"] == "incomplete_api_mapping"
                   for var in issue["missing"]}
        gaps = {}
        for eid, element in ui_elements.items():
            if element.get("type") != "table":
                continue
            obligation = analysis["element_obligations"].get(eid, {})
            variables = {item.get("var") for item in obligation.get("data", []) if isinstance(item.get("var"), str)}
            for column in element.get("prop", {}).get("columns", []):
                index = column.get("dataIndex") if isinstance(column, dict) else None
                if not isinstance(index, str):
                    continue
                paths = sorted(f"{var}.{index}" for var in variables if f"{var}.{index}" in missing)
                if paths:
                    mappings = obligation.get("api_mapping", {})
                    providers = sorted({mappings[var] for var in variables
                                        if f"{var}.{index}" in missing and var in mappings})
                    gaps[eid, index] = {"element_id": eid, "data_index": index, "title": column.get("title"),
                                        "missing_paths": paths, "collection_mappings": providers}
        return gaps

    @staticmethod
    def _response_has_path(schema, path):
        if not isinstance(schema, dict):
            return False
        if not path:
            return True
        properties = schema.get("properties", {})
        if (isinstance(properties, dict) and path[0] in properties
                and UIObligationPropagator._response_has_path(properties[path[0]], path[1:])):
            return True
        children = [schema.get("items"), *(schema.get("anyOf") or []), *(schema.get("oneOf") or []),
                    *(schema.get("allOf") or [])]
        return any(UIObligationPropagator._response_has_path(child, path) for child in children)

    def _validate_column_repairs(self, rid, analysis, ui_elements, backend_apis, known_gaps):
        repairs = analysis.get("column_repairs", [])
        if not isinstance(repairs, list):
            raise ValueError("column_repairs must be an array")
        proposed = set()
        errors = []
        for repair in repairs:
            if not isinstance(repair, dict) or not all(isinstance(repair.get(key), str) and repair[key].strip()
                                                       for key in ("element_id", "data_index", "reason")):
                errors.append({"type": "invalid_column_repair", "error": "Use element_id, data_index and a nonempty reason"})
                continue
            eid, index = repair["element_id"], repair["data_index"]
            key = (eid, index)
            element = ui_elements.get(eid, {})
            shared = any(owner != rid and eid in elements
                         for owner, elements in self.framework["requirements"].items())
            if key not in known_gaps or key in proposed or element.get("created_by") != rid or shared:
                errors.append({"type": "invalid_column_repair", "element": eid, "data_index": index,
                               "error": "Only remove a diagnosed optional column owned and used exclusively by this requirement"})
                continue
            providers = []
            for mapping in known_gaps[key]["collection_mappings"]:
                api_id, direction, path = mapping.partition(".output.")
                response = backend_apis.get(api_id, {}).get("response")
                if direction and path and self._response_has_path(response, path.split(".")):
                    providers.append((response, path))
            if not providers:
                errors.append({"type": "invalid_column_repair", "element": eid, "data_index": index,
                               "error": "Identify the table collection's API response mapping before removing its column"})
                continue
            if any(self._response_has_path(response, path.split(".") + index.split("."))
                   for response, path in providers):
                errors.append({"type": "invalid_column_repair", "element": eid, "data_index": index,
                               "error": "The mapped collection response provides this column; map it or report the contract conflict"})
                continue
            proposed.add(key)

        for (eid, index), gap in known_gaps.items():
            mappings = analysis["element_obligations"].get(eid, {}).get("api_mapping", {})
            resolved = True
            for variable in gap["missing_paths"]:
                api_id, _, field = mappings.get(variable, "").partition(".output.")
                if not field or not self._response_has_path(backend_apis.get(api_id, {}).get("response"), field.split(".")):
                    resolved = False
                    break
            if (eid, index) not in proposed and not resolved:
                errors.append({"type": "unresolved_table_column", **gap,
                               "error": "Map the column to a real API response field, remove it if optional, or explain the upstream blocker"})
        return errors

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

    def _apply_analysis(self, analysis):
        """Apply only an accepted analysis and its scoped column repairs."""
        for repair in analysis.get("column_repairs", []):
            element = self.ui_primitives["elements"][repair["element_id"]]
            columns = element["prop"]["columns"]
            element["prop"]["columns"] = [
                column for column in columns
                if not isinstance(column, dict) or column.get("dataIndex") != repair["data_index"]
            ]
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
            if analysis.get("status") in {"FAILED", "FALLBACK"}:
                issues.append({"requirement": rid, "type": f"obligation_analysis_{analysis['status'].lower()}",
                               "diagnostics": analysis["diagnostics"],
                               "unresolved_columns": analysis["unresolved_columns"]})
                continue
            requirement_issues = self._verification_issues(rid, analysis["verification"])
            issues.extend(requirement_issues)
            if not requirement_issues:
                satisfied_count += 1

        return {
            "all_satisfied": len(issues) == 0,
            "satisfied_count": satisfied_count,
            "total_count": total_count,
            "satisfaction_rate": satisfied_count / total_count if total_count > 0 else 0,
            "issues": issues
        }
