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
OBLIGATION_ANALYSIS_PROMPT = """Bind the assigned UI elements to data needed by the requirement and its scenarios.
Read requirement_description and the ordered Given/When/Then in scenarios first.
Use ui_elements, backend_apis and database_schema to realize the required behavior.
Cover user-entered values, displayed results and state that must survive navigation or
refresh. Trace user inputs to actual request fields and persisted displays to actual
response fields. The API primitive owns database reads and writes. Preserve the source
meaning of identifiers, codes and values along this path.
Map editable controls to user_write, displayed values to user_read, and collections to
array bindings where appropriate. Every required value needs a binding or a concrete
unresolved item. A binding may include db as Entity.field when the supplied schema and
API obligations establish that exact source or destination.

Use local variables for genuinely local state or UI-derived values, such as a row number
computed from list order. A derived value based on persisted data still needs its source
API binding. Report a missing API field as unresolved with the affected control or column.
Omit elements whose accepted bindings already support this requirement. For a changed
element, return its complete binding list including any bindings that still apply.

Return a JSON object with only nonempty element records:
{
  "element_obligations": {
    "UI-LOGIN-IDENTIFIER": {"data":[{"var":"identifier","api":"api-login.input.identifier","db":"user.username"}]},
    "UI-LOGIN-ERROR": {"data":[{"var":"error","dtype":"string","access":["user_read"]}]}
  }
}

Each variable gives var and, when bound to an API, api in the form API_ID.input.path
or API_ID.output.path. Supply dtype only for local values or when the API contract
does not specify a single type. Add constraints only for source-backed UI validation.
When the element has one mode the compiler uses it. Add access on variables whose
direction differs from that mode or whose element has zero or two modes. Use [] for
an internal variable. Return {"data":[]} for an element whose bindings must be cleared.

Report unresolved semantic requirements as optional
"unresolved":{"user_read":["variable"],"user_write":["variable"],"api_mapping":["variable.field"],"explanation":"..."}.
For a table without a required response field, report the collection variable and column
path in api_mapping. If a diagnosed column is optional and unsupported, return a
column_repairs entry with element_id, data_index and reason. Preserve source-required
columns. The compiler derives requirement-level flow and verification from the bindings,
API obligations and unresolved items. When retrying, return the complete corrected bindings.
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
            scoped_elements = [self.ui_primitives["elements"][eid] for eid in element_ids
                               if eid in self.ui_primitives["elements"]]
            obligation_analysis["requirement_data_flow"] = self._summarize_flow(
                scoped_elements, self._get_related_apis(rid))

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
        payload = {**self.tree.design_source(rid), "ui_elements": ui_elements,
                   "backend_apis": backend_apis, "database_schema": db_schema}
        prompt = OBLIGATION_ANALYSIS_PROMPT
        feedback = {}
        errors = []
        known_gaps = {}
        last_usable = None
        last_usable_errors = []
        for attempt in range(1, max_retries + 1):
            analysis = None
            usable = None
            try:
                proposed = self.model.generate_json(prompt, {**payload, **feedback})
                analysis = self._expand_analysis(proposed, ui_elements, backend_apis)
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
            if analysis is not None and len(json.dumps(proposed, ensure_ascii=False)) <= 24000:
                repair["rejected_analysis"] = proposed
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

    def _expand_analysis(self, analysis, ui_elements, backend_apis):
        """Resolve wire types and expand variable bindings into the persisted obligation shape."""
        if not isinstance(analysis, dict):
            raise ValueError("Obligation analysis must be an object")
        if unknown := analysis.keys() - {"element_obligations", "unresolved", "column_repairs",
                                         "verification", "requirement_data_flow"}:
            raise ValueError(f"Unknown obligation fields: {sorted(unknown)}")
        proposed = analysis.get("element_obligations")
        unresolved = analysis.get("unresolved", {})
        legacy_verification = analysis.get("verification", {})
        if not all(isinstance(value, dict) for value in (proposed, unresolved, legacy_verification)):
            raise ValueError("element_obligations and unresolved must be objects")
        verification = {"explanation": unresolved.get("explanation", legacy_verification.get("explanation", ""))}
        for name in ("user_read", "user_write", "api_mapping"):
            missing = unresolved.get(name, legacy_verification.get(f"missing_{name}", []))
            verification[f"missing_{name}"] = missing
            verification[f"{name}_complete"] = not missing and legacy_verification.get(f"{name}_complete", True)

        obligations = {}
        for eid, record in proposed.items():
            if not isinstance(record, dict):
                raise ValueError(f"{eid}: obligation must be an object")
            declared = record.get("data", [])
            old_mapping = record.get("api_mapping", {})
            old_db_mapping = record.get("db_mapping", {})
            if not isinstance(declared, list) or not all(isinstance(mapping, dict)
                                                        for mapping in (old_mapping, old_db_mapping)):
                raise ValueError(f"{eid}: data must be an array and mappings must be objects")
            legacy_access = {key: record[key] for key in ("user_read", "user_write") if key in record}
            if not all(isinstance(value, list) for value in legacy_access.values()):
                raise ValueError(f"{eid}: user_read and user_write must be arrays")
            obligation = {"data": [], "user_read": [], "user_write": [], "api_mapping": {}, "db_mapping": {}}
            mode = ui_elements.get(eid, {}).get("mode", [])
            variables = set()
            for item in declared:
                if not isinstance(item, dict) or not isinstance(item.get("var"), str) or not item["var"].strip():
                    raise ValueError(f"{eid}: every data entry needs a variable name")
                var = item["var"]
                if var in variables:
                    raise ValueError(f"{eid}: variable {var} is declared more than once")
                variables.add(var)
                default_access = [key for key, names in legacy_access.items() if var in names]
                if not legacy_access and len(mode) == 1:
                    default_access = mode
                access = item.get("access", default_access)
                if not isinstance(access, list) or any(key not in ("user_read", "user_write") for key in access):
                    raise ValueError(f"{eid}.{var}: access must list user_read or user_write")
                for key in dict.fromkeys(access):
                    obligation[key].append(var)

                constraints = item.get("constraints", [])
                if not isinstance(constraints, list) or not all(isinstance(value, str) for value in constraints):
                    raise ValueError(f"{eid}.{var}: constraints must be an array of strings")
                mapping = item.get("api", old_mapping.get(var))
                dtype = item.get("dtype")
                if mapping is not None:
                    if not isinstance(mapping, str):
                        raise ValueError(f"{eid}.{var}: api must be a contract field path")
                    obligation["api_mapping"][var] = mapping
                    wire_types = {schema_type for schema in self._api_field_schemas(mapping, backend_apis)
                                  if isinstance(schema_type := schema.get("type"), str)}
                    if len(wire_types) == 1:
                        dtype = next(iter(wire_types))
                db_field = item.get("db", old_db_mapping.get(var))
                if db_field is not None:
                    if not isinstance(db_field, str):
                        raise ValueError(f"{eid}.{var}: db must be an Entity.field path")
                    obligation["db_mapping"][var] = db_field
                obligation["data"].append({"var": var, "dtype": dtype, "constraints": constraints})
            obligations[eid] = obligation
        return {"element_obligations": obligations, "verification": verification,
                "column_repairs": analysis.get("column_repairs", [])}

    @staticmethod
    def _summarize_flow(elements, backend_apis):
        calls = {aid: {"input_vars": set(), "output_vars": set()} for aid in backend_apis}
        for element in elements:
            for var, mapping in element.get("api_mapping", {}).items():
                api_id, direction, _ = mapping.split(".", 2)
                if api_id in calls:
                    calls[api_id][f"{direction}_vars"].add(var)
        flow = {f"user_{label}_vars": sorted({var for element in elements for var in element.get(field, [])})
                for label, field in (("input", "user_write"), ("display", "user_read"))}
        flow["api_calls"] = {aid: {field: sorted(values) for field, values in fields.items()}
                             for aid, fields in calls.items()}
        for direction in ("read", "write"):
            flow[f"db_{direction}"] = sorted({symbol for api in backend_apis.values()
                                             for symbol in api.get("data_obligation", api).get(direction, [])})
        return flow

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
    def _schemas_at_path(schema, path):
        if not isinstance(schema, dict):
            return
        if not path:
            yield schema
            for variant in ("anyOf", "oneOf", "allOf"):
                for child in schema.get(variant) or []:
                    yield from UIObligationPropagator._schemas_at_path(child, path)
            return
        properties = schema.get("properties", {})
        field = path[0].removesuffix("[]")
        if isinstance(properties, dict) and field in properties:
            target = properties[field]
            if path[0] == field:
                yield from UIObligationPropagator._schemas_at_path(target, path[1:])
            else:
                for array in UIObligationPropagator._schemas_at_path(target, []):
                    yield from UIObligationPropagator._schemas_at_path(array.get("items"), path[1:])
        children = [schema.get("items"), *(schema.get("anyOf") or []), *(schema.get("oneOf") or []),
                    *(schema.get("allOf") or [])]
        for child in children:
            yield from UIObligationPropagator._schemas_at_path(child, path)

    @staticmethod
    def _response_has_path(schema, path):
        return next(UIObligationPropagator._schemas_at_path(schema, path), None) is not None

    @staticmethod
    def _api_field_schemas(mapping, backend_apis):
        parts = mapping.split(".", 2)
        if len(parts) != 3 or not parts[2] or parts[1] not in ("input", "output"):
            return []
        api_id, direction, path = parts
        contract = backend_apis.get(api_id, {}).get("request" if direction == "input" else "response")
        return list(UIObligationPropagator._schemas_at_path(contract, path.split(".")))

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
                if data_item["dtype"] not in ("string", "integer", "number", "boolean", "array", "object", "null"):
                    errors.append({
                        "element": elem_id,
                        "variable": data_item["var"],
                        "error": "Use an explicit dtype when the associated contract has no single type"
                    })

            # Check API mappings reference valid APIs
            for var, api_field in obligation.get("api_mapping", {}).items():
                if not self._api_field_schemas(api_field, backend_apis):
                    errors.append({
                        "element": elem_id,
                        "variable": var,
                        "api_mapping": api_field,
                        "error": "Select an actual request or response field from an available API"
                    })
            for var, db_field in obligation.get("db_mapping", {}).items():
                entity, separator, field = db_field.partition(".")
                if not separator or field not in self.schema.get("entities", {}).get(entity, {}).get("fields", {}):
                    errors.append({"element": elem_id, "variable": var, "db_mapping": db_field,
                                   "error": "Select an Entity.field from the database schema"})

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
