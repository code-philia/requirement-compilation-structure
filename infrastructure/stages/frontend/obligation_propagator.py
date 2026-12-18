"""Generate UI data obligations with retries for malformed proposals."""

import json
from copy import copy, deepcopy

from .responsibilities import SCOPE_RULE, rule_context
from infrastructure.stages.obligations import UI_RULES, field_evidence
from infrastructure.stages.frontend.backend_api_sources import repair_sources
from infrastructure.stages.frontend.primitive_links import frontend_consumers, refresh_ui_flows, repair_consumers
from infrastructure.stages.frontend.ui_primitives import parse_api_binding
from infrastructure.stages.requirements.batches import compact_source, design_proposals, request_proposals
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.shared.agent.final_design import repair_design
from infrastructure.shared.agent.design_repairs import MAX_DESIGN_REPAIRS, proposal_feedback
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
from infrastructure.utils.files import save_json
from infrastructure.debug import get_debug_session, set_debug_call_context

# Obligation Analysis Prompt
DATA_KEYS = ("var", "api", "db", "access", "constraints", "dtype", "derivation")
DATA_RULE = ("Allowed data entry keys: " + ", ".join(DATA_KEYS) +
             ". Nullability comes from the contract. Do not copy nullable into data entries.")


OBLIGATION_ANALYSIS_PROMPT = UI_RULES + SCOPE_RULE + """Bind the assigned UI elements to data needed by the requirement and its scenarios.
Read requirement_description and the ordered Given/When/Then in scenarios first.
Use ui_elements, backend_apis and database_schema to realize the required behavior.
Bind the actual typed controls already assigned in the design. Preserve each
explicit role and accessible name. Model required values, selection, checked state,
or feedback on the element that users interact with or perceive.
Cover user-entered values, displayed results and state that must survive navigation or
refresh. Trace user inputs to actual request fields and persisted displays to actual
response fields. The API primitive owns database reads and writes. Preserve the source
meaning of identifiers, codes and values along this path.
Trace option keys separately from labels, selected row identity into detail or edit,
and prefilled fields from response to form to submission. Account for route parameters,
filter state and pagination. Keep confirmation and draft state local until committed.
Bind each editable input, textarea and select on its own element, including local
filters and editable prefilled values. Map input to user_write, display to user_read,
and collections to array bindings where appropriate. Every required value needs a binding or a concrete
unresolved item. A binding may include db as Entity.field when the supplied schema and
API obligations establish that exact source or destination.

Return one JSON object. element_obligations maps exact assigned element IDs to records.
Each data list describes every variable of that element. Omit unchanged elements and
static decoration. Preserve accepted variables, API/DB paths and access when extending
a shared element. Use distinct variables for different sources of the same display.
Example for a search form and an unpaginated root array response:
{"element_obligations":{
  "UI-QUERY":{"data":[{"var":"query","api":"api-list.input.q","constraints":["max 40 characters"]}]},
  "UI-TABLE":{"data":[{"var":"rows","api":"api-list.output"},
    {"var":"name","api":"api-list.output[].name","db":"product.name","access":["user_read"]}]},
  "UI-TOTAL":{"data":[{"var":"total","api":"api-list.output","derivation":"count all rows","dtype":"integer"}]},
  "UI-FILTER":{"data":[{"var":"localFilter","dtype":"string","access":["user_write"]}]},
  "UI-MENU":{"data":[{"var":"open","dtype":"boolean","access":[],"constraints":["toggle on click"]}]}
},"unresolved":{"user_read":["price"],"explanation":"The response lacks a price field."}}

""" + DATA_RULE + """
- var is a stable name unique on that element, e.g. query. Use local state only for
  UI-only values such as a client filter. Persisted values need their real source.
- api uses the exact API ID, input for request or output for response, then the wire
  field. Object {"name":"A"} -> api-get.output.name. Root array [{"name":"A"}] ->
  api-list.output for the collection, api-list.output[].name for a row field.
  Wrapper {"rows":[{"name":"A"}]} -> api-list.output.rows or api-list.output.rows[].name.
  Bare .input or .output is ONLY for a root array. An object needs a real field.
  Use items in the path only for a real JSON property named items. The same rules
  apply to input, e.g. api-save.input[].name. Follow root_array_examples when supplied.
- db is optional, e.g. product.name, and requires the API effect to cover that column.
- access defaults to the element's single mode. Otherwise specify ["user_write"] for
  input, ["user_read"] for display, both for editable prefilled data, [] for internal state.
- Supply dtype for local, ambiguous or calculated values. Omit it for direct typed fields.
- derivation is ONLY a calculation from an API output. It requires api and result dtype.
  Only aggregate a complete collection. Never use derivation on input or local state.
  For UI-only confirmations, visibility and feedback use dtype and optional constraints
  such as ["must match password"]. Omit api, db and derivation for local state.
- For missing evidence put ONE unresolved object next to element_obligations, never
  inside an element. Include explanation and optional user_read, user_write and
  api_mapping arrays of missing names. Omit unresolved if all values have sources.
When repair.draft exists return only corrections in the same schema. The compiler
merges element records by ID, validates the whole proposal and derives aggregate flow.
"""


def _merge_unresolved(target, value, eid=None):
    """Keep element-specific gaps as explicit, owner-labelled issues on the leaf."""
    if not isinstance(value, dict):
        raise ValueError("unresolved must be an object")
    if not value:
        return
    explanation = value.get("explanation")
    if not isinstance(explanation, str) or not explanation.strip():
        raise ValueError("unresolved needs a concrete explanation")
    for key, names in value.items():
        if key == "explanation":
            continue
        if (key not in {"user_read", "user_write", "api_mapping"} or not isinstance(names, list)
                or any(not isinstance(name, str) or not name.strip() for name in names)):
            raise ValueError(f"unresolved.{key}: use arrays of variable or field names")
        target.setdefault(key, []).extend(names)
    if eid:
        explanation = f"{eid}: {explanation}"
    target["explanation"] = "\n".join(filter(None, (target.get("explanation"), explanation)))


def _root_array(schema):
    if not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    return kind == "array" or (isinstance(kind, list) and "array" in kind and set(kind) <= {"array", "null"})


def root_array_examples(apis):
    """One real wire path per root array, shared by first attempts and repairs."""
    examples = []
    for aid, api in apis.items():
        for direction, key in (("input", "request"), ("output", "response")):
            schema = api.get(key) or {}
            if not _root_array(schema):
                continue
            root = f"{aid}.{direction}"
            item = schema.get("items")
            fields = item.get("properties") if isinstance(item, dict) else None
            examples.append(f"{root}[].{next(iter(fields))}" if fields else root)
    return examples


def canonical_binding(mapping, apis):
    """Keep older implicit row-field paths equivalent to explicit root array paths."""
    aid, direction, path = parse_api_binding(mapping)
    key = "request" if direction == "input" else "response"
    schema = apis.get(aid, {}).get(key) or {}
    if path and not path.startswith("[]") and _root_array(schema):
        return f"{aid}.{direction}[].{path}"
    return mapping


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
        if framework.get("application_rules"):
            self.ui_primitives["application_rules"] = framework["application_rules"]
        if framework.get("app_shell"):
            self.ui_primitives["app_shell"] = dict(framework["app_shell"])
        # Only data bindings change in this phase. Element ownership is fixed.
        self.element_owners = {}
        for owner, ids in self.ui_primitives["requirements"].items():
            for eid in ids:
                self.element_owners.setdefault(eid, set()).add(owner)

    def propagate(self, arc_dir, *, batch_size=1, final_checks=True):
        """Propagate obligations for all requirements with retry."""
        if self.console:
            self.console.show("UI Obligation Propagator | Phase 2: Obligation Propagation",
                            f"Processing {len(self.tree.leaves)} leaf requirements")

        proposals = design_proposals(self.tree, batch_size, self._batch)
        for idx, (rid, proposed) in enumerate(proposals, 1):
            set_debug_call_context(stage="design_frontend", step="ui_bindings", requirement_ids=(rid,))
            requirement = self.tree.requirements[rid]

            if self.console:
                self.console.show(f"Obligation Propagator | {idx}/{len(self.tree.leaves)} | {rid}",
                                f"Analyzing: {requirement['name']}")

            element_ids = self.framework["requirements"].get(rid, [])

            if not element_ids:
                if self.console:
                    self.console.show(f"Obligation Propagator | SKIP | {rid}",
                                    "No UI elements assigned")
                if arc_dir:
                    save_json(arc_dir / "ui_primitives_intermediate.json", self.ui_primitives)
                    debug = get_debug_session()
                    if debug:
                        debug.checkpoint(f"[design_frontend] UI bindings {rid}",
                                         stage="design_frontend", requirement_id=rid,
                                         phase="ui_bindings", status="SKIPPED")
                continue

            try:
                obligation_analysis = self._accept_batched(rid, element_ids, proposed) if proposed is not None else None
                if obligation_analysis is None:
                    obligation_analysis = self._analyze_with_retry(rid, element_ids, initial=proposed)
            except Exception as error:
                obligation_analysis = {"element_obligations": {}, "status": "FAILED",
                                       "diagnostics": [str(error)], "repair_attempts": 0}

            # Fill element data fields
            self._apply_analysis(obligation_analysis)
            # Store obligation analysis
            self.ui_primitives["obligations"][rid] = obligation_analysis

            if arc_dir:
                save_json(arc_dir / "ui_primitives_intermediate.json", self.ui_primitives)
                debug = get_debug_session()
                if debug:
                    debug.checkpoint(f"[design_frontend] UI bindings {rid}",
                                     stage="design_frontend", requirement_id=rid,
                                     phase="ui_bindings")

        if final_checks:
            self.ui_primitives = repair_design(
                self.ui_primitives, (rid for rid in self.tree.leaves if self.ui_primitives["requirements"].get(rid)),
                self._issues, self._repair, limit=MAX_DESIGN_REPAIRS, console=self.console, label="UI bindings")
        refresh_ui_flows(self.ui_primitives, self.backend)
        if not final_checks:
            self.ui_primitives["analysis_issues"] = [
                {"requirement": rid, "type": "obligation_analysis_failed", "diagnostics": row.get("diagnostics", [])}
                for rid, row in self.ui_primitives["obligations"].items() if row.get("status") == "FAILED"]
            return self.ui_primitives
        verification = self._verify_obligations()
        self.ui_primitives["obligation_verification"] = verification
        self.ui_primitives["analysis_issues"] = [
            item for item in verification["issues"] if item["type"] == "obligation_analysis_failed"]
        if self.console:
            self.console.show("UI Obligation Propagator | Complete",
                              f"Analyzed {len(self.ui_primitives['obligations'])} requirements")

        return self.ui_primitives

    def _issues(self, ui):
        issues = {}
        for rid in self.tree.leaves:
            analysis = ui["obligations"].get(rid)
            if analysis is None:
                issues[rid] = [{"requirement": rid, "type": "missing_ui_analysis"}]
                continue
            if analysis.get("status") == "FAILED":
                issues[rid] = [{"requirement": rid, "type": "obligation_analysis_failed",
                                "diagnostics": analysis["diagnostics"], "repair_attempts": analysis["repair_attempts"]}]
                continue
            if analysis.get("unresolved"):
                issues[rid] = [{"requirement": rid, "type": "unresolved_bindings",
                                "details": analysis["unresolved"]}]
            # Inspect the final merged UI once per owner, after other consumers
            # have had a chance to bind shared controls.
            for eid in ui["requirements"].get(rid, []):
                element = ui["elements"].get(eid, {})
                if element.get("created_by", rid) != rid or element.get("type") not in ("input", "textarea", "select"):
                    continue
                props = element.get("prop", {})
                if ("user_write" in element.get("mode", []) and not element.get("user_write")
                        and not any(props.get(k) is True for k in ("disabled", "readOnly", "readonly"))):
                    issues.setdefault(rid, []).append({"type": "missing_input_binding", "requirement": rid,
                                                       "element": eid, "expected": "user_write"})
        return issues

    def _repair(self, ui, rid, issues, feedback):
        set_debug_call_context(stage="design_frontend", step="ui_bindings_repair", requirement_ids=(rid,))
        worker = copy(self)
        worker.ui_primitives = ui
        ids = ui["requirements"][rid]
        payload = worker._binding_input(rid, ids, final=True)
        payload["backend_implementation"] = repair_sources(payload["backend_implementation"])
        payload.update(previous_issues=issues, correction=feedback,
                       instruction="Preserve accepted variables, derivations and mappings. Resolve only "
                                   "supported gaps and leave unsupported items explicitly unresolved.")
        proposal = self.model.generate_json(OBLIGATION_ANALYSIS_PROMPT, payload)
        analysis = self._expand_analysis(proposal, payload["ui_elements"], payload["backend_apis"])
        if analysis["unresolved"]:
            raise ValueError("Still unresolved: " + json.dumps(analysis["unresolved"], ensure_ascii=False))
        elements = dict(ui["elements"])
        for eid, binding in analysis["element_obligations"].items():
            if any(item not in binding["data"] for item in elements[eid].get("data", [])):
                raise ValueError(f"Preserve existing data declarations on {eid}")
            elements[eid] = {**elements[eid], **binding}
        if not any(elements[eid].get("data") and elements[eid] != ui["elements"][eid] for eid in ids):
            raise ValueError("Provide evidence for the missing binding. Empty or unchanged data cannot resolve it.")
        return {**ui, "elements": elements, "obligations": {**ui["obligations"], rid: analysis}}

    def _batch(self, members):
        tasks = {}
        for rid in members:
            ids = self.framework["requirements"].get(rid)
            if ids:
                tasks[rid] = compact_source(self._binding_input(rid, ids))
        return request_proposals(
            self.model, OBLIGATION_ANALYSIS_PROMPT + "Bind a shared element once in the first leaf that needs "
            "it. Later leaves may omit unchanged bindings. Preserve earlier mappings when extending it.\n",
            self.tree, tasks, shared_fields=("database_schema", "backend_apis", "backend_implementation", "ui_elements"),
            text_limit=140_000,
        )

    def _accept_batched(self, rid, ids, proposal):
        # Prior members may already have bound shared elements. Check against
        # their committed records and preserve their fields and variables.
        elements = {eid: self.ui_primitives["elements"][eid] for eid in ids if eid in self.ui_primitives["elements"]}
        try:
            analysis = self._expand_analysis(proposal, elements, self._get_related_apis(rid))
        except (ValueError, TypeError, KeyError, AttributeError):
            return None
        if analysis["unresolved"]:
            return None
        # Do not silently accept a blank answer for a data-bearing leaf.
        if not analysis["element_obligations"] and any(
                element.get("mode") and not element.get("data") for element in elements.values()):
            return None
        return analysis

    def _binding_input(self, rid, element_ids, *, final=False):
        elements = self.ui_primitives["elements"]
        ui_elements = {eid: elements[eid] for eid in element_ids if eid in elements}

        backend_apis = self._get_related_apis(rid)
        payload = {**self.tree.design_source(rid), **rule_context(self.ui_primitives, rid),
                   "ui_elements": ui_elements, "backend_apis": backend_apis}
        if examples := root_array_examples(backend_apis):
            payload["root_array_examples"] = examples
        if final:
            payload["database_schema"] = field_evidence(
                self.schema, *(api.get("data_obligation") for api in backend_apis.values()))
            payload["ui_elements"] = {
                eid: {key: value for key, value in element.items() if key not in {"component", "created_by", "id"}}
                for eid, element in ui_elements.items()}
            payload["backend_apis"] = {
                aid: {key: value for key, value in api.items() if key not in {"id", "type", "callees"}}
                for aid, api in backend_apis.items()}
        else:
            payload["database_schema"] = self._get_relevant_schema(backend_apis)
        payload["related_consumers"] = frontend_consumers(
            self.tree, self.ui_primitives, {}, rid, element_owners=self.element_owners)
        if final:
            payload["related_consumers"] = repair_consumers(payload["related_consumers"])
        implementations = self.backend.get("implementations", {})
        payload["backend_implementation"] = {aid: implementations.get(aid, {}) for aid in backend_apis}
        if inherited := self.backend.get("inherited_obligations", {}).get(rid):
            payload["inherited_obligations"] = inherited
        if rid in self.backend.get("step_obligations", {}):
            payload["step_db_obligations"] = self.backend["step_obligations"][rid]
        return payload

    def _draft_feedback(self, proposal, elements, apis, errors=None):
        """Only target known elements. A missing correction leaves the invalid record in place."""
        if not isinstance(proposal, dict) or proposal.keys() - {"element_obligations", "unresolved"}:
            return {}
        records = proposal.get("element_obligations")
        if not isinstance(records, dict) or not records or records.keys() - elements.keys():
            return {}
        if errors is None:
            errors = []
            # Report independent errors together without changing the acceptance validator.
            for eid, record in records.items():
                try:
                    self._expand_analysis({"element_obligations": {eid: record}}, elements, apis)
                except ValueError as error:
                    errors.append({"element": eid, "error": str(error)})
            try:
                _merge_unresolved({}, proposal.get("unresolved", {}))
            except ValueError as error:
                errors.append({"error": str(error)})
        if not errors:
            return {}
        return {"repair": {"draft": proposal, "errors": errors,
                "instruction": "Return element_obligations with complete data for changed IDs only. "
                               "Omitted IDs keep their draft records. Correct every error. Keep unsupported "
                               "gaps in unresolved. Send unresolved:{} only when all gaps have evidence."}}

    def _analyze_with_retry(self, rid, element_ids, max_repairs=MAX_DESIGN_REPAIRS, *, initial=None):
        """Analyze with retry on validation failure."""
        payload = self._binding_input(rid, element_ids)
        ui_elements = payload["ui_elements"]
        backend_apis = payload["backend_apis"]
        feedback = self._draft_feedback(initial, ui_elements, backend_apis)
        pending = None
        for attempt in range(max_repairs + 1):
            draft = feedback.get("repair", {}).get("draft")
            proposed = None
            try:
                proposed = self.model.generate_json(OBLIGATION_ANALYSIS_PROMPT, {**payload, **feedback})
                if draft:
                    if (not isinstance(proposed, dict) or not isinstance(proposed.get("element_obligations"), dict)
                            or proposed.keys() - {"element_obligations", "unresolved"}
                            or proposed["element_obligations"].keys() - ui_elements.keys()):
                        raise ValueError("Correct only assigned IDs in element_obligations and optional unresolved.")
                    proposed = {**draft, **proposed, "element_obligations": {
                        **draft["element_obligations"], **proposed["element_obligations"]}}
                analysis = self._expand_analysis(proposed, ui_elements, backend_apis)
                if pending is not None:
                    # Do not let an empty retry erase valid bindings or open questions.
                    for eid, old in pending["element_obligations"].items():
                        analysis["element_obligations"].setdefault(eid, old)
                    if analysis["element_obligations"] == pending["element_obligations"]:
                        return pending
                    return analysis
                if not analysis["unresolved"] or attempt == max_repairs:
                    return analysis
                # Reconsider missing paths once within the existing repair budget.
                pending = analysis
                errors = [{"type": "unresolved_bindings", "details": analysis["unresolved"],
                           "instruction": "Check existing API sources, local state and derivations. "
                                          "Keep unsupported items unresolved and retain all valid bindings."}]
            except ModelRequestError as error:
                if pending is not None:
                    return pending
                if not error.retryable:
                    raise
                errors = [{"type": "model_request", "error": str(error)}]
            except (ValueError, IncompleteModelStreamError) as error:
                if pending is not None:
                    return pending
                if isinstance(error, json.JSONDecodeError) and proposed is None:
                    proposed = error.doc
                errors = [{"type": "invalid_obligation_analysis", "error": str(error)}]

            if attempt < max_repairs:
                correction = self._draft_feedback(proposed, ui_elements, backend_apis, errors if pending else None)
                if correction:
                    feedback = correction
                    errors = correction["repair"]["errors"]
                elif draft:
                    feedback = self._draft_feedback(draft, ui_elements, backend_apis, errors)
                else:
                    feedback = proposal_feedback(attempt + 1, errors, proposed, prior=feedback,
                        target={"artifact": "ui_data_bindings", "requirement_id": rid},
                        response_contract="Return element_obligations for the entire current proposal and optional "
                                          "unresolved entries. Each included element needs its complete data array. "
                                          "Omit unchanged elements. Preserve accepted bindings for other consumers.")
            if self.console:
                self.console.show(f"Obligation Propagator | {rid} | Proposal rejected",
                                  f"Repair rounds used: {attempt}/{max_repairs}\n"
                                  + json.dumps(errors, ensure_ascii=False))

        return pending or {"element_obligations": {}, "status": "FAILED", "diagnostics": errors,
                "repair_attempts": max_repairs}

    def _expand_analysis(self, analysis, ui_elements, backend_apis):
        """Resolve wire types and expand variable bindings into the persisted obligation shape."""
        if not isinstance(analysis, dict):
            raise ValueError("Obligation analysis must be an object")
        if unknown := analysis.keys() - {"element_obligations", "unresolved"}:
            raise ValueError(f"Unknown obligation fields: {sorted(unknown)}")
        proposed = analysis.get("element_obligations")
        if not isinstance(proposed, dict):
            raise ValueError("element_obligations must be an object")
        unresolved = {}
        _merge_unresolved(unresolved, analysis.get("unresolved", {}))
        obligations = {}
        for eid, record in proposed.items():
            if eid not in ui_elements:
                raise ValueError(f"{eid}: use an assigned UI element ID")
            if not isinstance(record, dict):
                raise ValueError(f"{eid}: obligation must be an object")
            if unknown := record.keys() - {"data", "api_mapping", "db_mapping", "user_read", "user_write", "unresolved"}:
                raise ValueError(f"{eid}: unknown binding fields {sorted(unknown)}")
            if "unresolved" in record:
                _merge_unresolved(unresolved, record["unresolved"], eid)
                if record["unresolved"] and len(record) == 1:
                    continue
            declared = record.get("data")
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
            for index, item in enumerate(declared):
                if not isinstance(item, dict) or not isinstance(item.get("var"), str) or not item["var"].strip():
                    raise ValueError(f"{eid}: every data entry needs a variable name")
                if unknown := item.keys() - set(DATA_KEYS):
                    raise ValueError(f"{eid}.data[{index}]: unknown data keys {sorted(unknown)}. {DATA_RULE}")
                var = item["var"]
                if var in variables:
                    raise ValueError(f"{eid}: variable {var} is declared more than once. Keep the accepted "
                                     "binding and use a distinct var for each additional source.")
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
                derivation = item.get("derivation")
                if derivation is not None and (not isinstance(derivation, str) or not derivation.strip()
                        or not isinstance(dtype, str) or not dtype.strip() or not mapping):
                    raise ValueError(f"{eid}.{var}: derivation needs an output api path, calculation and result dtype. "
                                     "Use dtype and constraints for UI-only state, without derivation.")
                if dtype is not None and (not isinstance(dtype, str) or not dtype.strip()):
                    raise ValueError(f"{eid}.{var}: dtype must be a nonempty string")
                nullable = False
                if mapping is not None:
                    if not isinstance(mapping, str):
                        raise ValueError(f"{eid}.{var}: api must be a contract field path")
                    api_id, direction, _ = parse_api_binding(mapping)
                    if api_id not in backend_apis:
                        raise ValueError(f"{eid}.{var}: invalid API binding {mapping!r}; use the supplied API "
                                         "ID and its input/output field path")
                    obligation["api_mapping"][var] = canonical_binding(mapping, backend_apis)
                    schemas = self._api_field_schemas(mapping, backend_apis)
                    if not schemas:
                        examples = root_array_examples({api_id: backend_apis[api_id]})
                        hint = f" Root array examples: {', '.join(examples)}." if examples else ""
                        raise ValueError(f"{eid}.{var}: unknown contract path {mapping!r}.{hint} "
                                         "Use a real wire field or report unresolved.")
                    if derivation and direction != "output":
                        raise ValueError(f"{eid}.{var}: only API outputs support derivation. "
                                         "Use constraints for input rules.")
                    wire_types = set()
                    for schema in schemas:
                        types = schema.get("type")
                        for value in types if isinstance(types, list) else [types]:
                            if isinstance(value, str):
                                wire_types.add(value)
                    nullable = "null" in wire_types
                    wire_types.discard("null")
                    if len(wire_types) == 1 and not derivation:
                        dtype = next(iter(wire_types))
                db_field = item.get("db", old_db_mapping.get(var))
                if db_field is not None:
                    if not isinstance(db_field, str):
                        raise ValueError(f"{eid}.{var}: db must be an Entity.field path")
                    entity, _, field = db_field.partition(".")
                    if field not in self.schema.get("entities", {}).get(entity, {}).get("fields", {}):
                        raise ValueError(f"{eid}.{var}: unknown database field {db_field!r}")
                    if not mapping:
                        raise ValueError(f"{eid}.{var}: DB field needs a supporting API field")
                    effects = backend_apis[api_id].get("data_obligation", {})
                    if db_field not in effects.get("read", []) + effects.get("write", []):
                        raise ValueError(f"{eid}.{var}: {db_field} outside {api_id} effects; omit unsupported db mapping")
                    obligation["db_mapping"][var] = db_field
                if not dtype:
                    raise ValueError(f"{eid}.{var}: supply dtype for a local or ambiguous value")
                obligation["data"].append({"var": var, "dtype": dtype, "constraints": constraints,
                                           **({"nullable": True} if nullable and not derivation else {}),
                                           **({"derivation": derivation} if derivation else {})})
            for names in (old_mapping, old_db_mapping, *legacy_access.values()):
                if any(not isinstance(name, str) or name not in variables for name in names):
                    raise ValueError(f"{eid}: mappings and user access must refer to declared variables")
            previous = ui_elements[eid]
            for key in ("user_read", "user_write"):
                lost = set(previous.get(key, [])) - set(obligation[key])
                if lost:
                    raise ValueError(f"{eid}: preserve previously accepted {key} variables {sorted(lost)}")
            for key in ("api_mapping", "db_mapping"):
                for var, path in previous.get(key, {}).items():
                    expected = canonical_binding(path, backend_apis) if key == "api_mapping" else path
                    if obligation[key].get(var) != expected:
                        raise ValueError(f"{eid}: preserve accepted shared binding {var} -> {path}. "
                                         "For another source append a binding with a distinct var and its access.")
            obligations[eid] = obligation
        return {"element_obligations": obligations, "unresolved": unresolved}

    @staticmethod
    def _summarize_flow(elements, backend_apis):
        calls = {aid: {"input_vars": set(), "output_vars": set()} for aid in backend_apis}
        for element in elements:
            for var, mapping in element.get("api_mapping", {}).items():
                api_id, direction, _ = parse_api_binding(mapping)
                if api_id in calls and direction in ("input", "output"):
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
    def _api_field_schemas(mapping, backend_apis):
        api_id, direction, path = parse_api_binding(mapping)
        if not api_id:
            return []
        contract = backend_apis.get(api_id, {}).get("request" if direction == "input" else "response")
        resolve = UIObligationPropagator._schemas_at_path
        if not path or path == "[]" or path.startswith("[]."):
            arrays = [s for s in resolve(contract, []) if _root_array(s)]
            if not path:
                return arrays
            rest = path.split(".")[1:]
            return [field for array in arrays for field in resolve(array.get("items"), rest)]
        return list(resolve(contract, path.split(".")))

    def _apply_analysis(self, analysis):
        """Apply bindings for assigned elements."""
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
        api_ids = set(self.backend.get("requirements", {}).get(rid, []))
        for eid in self.ui_primitives["requirements"].get(rid, []):
            element = self.ui_primitives["elements"].get(eid, {})
            api_ids.update(parse_api_binding(mapping)[0] for mapping in element.get("api_mapping", {}).values())
        return {aid: self.backend["apis"][aid] for aid in sorted(api_ids) if aid in self.backend["apis"]}

    def _get_relevant_schema(self, backend_apis):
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
        """Check construction and propagation only, without asserting runtime behavior."""
        issues = [issue for group in self._issues(self.ui_primitives).values() for issue in group]
        total = len(self.tree.leaves)
        passed = total - len({item["requirement"] for item in issues})
        return {"status": "PARTIAL" if issues else "GREEN", "scope": "design_propagation",
                "all_satisfied": not issues, "issues": issues, "satisfied_count": passed,
                "total_count": total, "satisfaction_rate": passed / total if total else 0.0}
