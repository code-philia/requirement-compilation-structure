"""Generate UI data obligations with retries for malformed proposals."""

import json
from copy import copy, deepcopy

from .responsibilities import SCOPE_RULE, rule_context
from infrastructure.stages.obligations import UI_RULES, field_evidence
from infrastructure.stages.frontend.backend_api_sources import repair_sources
from infrastructure.stages.frontend.primitive_links import frontend_consumers, refresh_ui_flows, repair_consumers
from infrastructure.stages.frontend.ui_primitives import parse_api_binding
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.shared.agent.final_design import repair_design
from infrastructure.shared.agent.design_repairs import MAX_DESIGN_REPAIRS, proposal_feedback
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
from infrastructure.utils.files import save_json

# Obligation Analysis Prompt
DATA_KEYS = ("var", "api", "db", "access", "constraints", "dtype", "derivation")
DATA_RULE = ("Allowed data entry keys: " + ", ".join(DATA_KEYS) +
             ". Nullability comes from the contract. Do not copy nullable into data entries.")


OBLIGATION_ANALYSIS_PROMPT = UI_RULES + SCOPE_RULE + """Bind the assigned UI elements to data needed by the requirement and its scenarios.
Read requirement_description and the ordered Given/When/Then in scenarios first.
Use ui_elements, backend_apis and database_schema to realize the required behavior.
Cover user-entered values, displayed results and state that must survive navigation or
refresh. Trace user inputs to actual request fields and persisted displays to actual
response fields. The API primitive owns database reads and writes. Preserve the source
meaning of identifiers, codes and values along this path.
Bind each editable input, textarea and select on its own element, including local
filters and editable prefilled values. Map input to user_write, display to user_read,
and collections to array bindings where appropriate. Every required value needs a binding or a concrete
unresolved item. A binding may include db as Entity.field when the supplied schema and
API obligations establish that exact source or destination.

Use local variables for genuinely local state or UI-derived values, such as a row number
computed from list order. A derived value based on persisted data still needs its source
API binding. For a derived value set api to the real source path,
derivation to the calculation and dtype to the resulting type. Example for a complete
unpaginated list: {"var":"draftCount","api":"api-list.output.items[].status",
"derivation":"count draft rows","dtype":"integer"}. A client-side filter may use
local state without a request field. Check completeness before local aggregation.
Report missing sources as unresolved. Do not invent response fields or silently
substitute constants. Omit a binding only for static decoration or existing data.
Omit elements whose accepted bindings already support this requirement. For a changed
element, return its complete binding list including bindings needed by related_consumers.
Each var is unique within one element. Keep accepted var-to-API and var-to-DB
pairs unchanged. If another flow populates the same display from a different API,
add a separate, distinctly named user_read variable for the new source. Keep both
bindings and use the source appropriate to each flow. Report unsupported paths as unresolved.

Return a JSON object with only nonempty element records:
{
  "element_obligations": {
    "UI-LOGIN-IDENTIFIER": {"data":[{"var":"identifier","api":"api-login.input.identifier","db":"user.username"}]},
    "UI-LOGIN-ERROR": {"data":[{"var":"error","dtype":"string","access":["user_read"]}]}
  }
}

""" + DATA_RULE + """
Each variable gives var and, when bound to an API, api in the form API_ID.input.path
or API_ID.output.path. Supply dtype for local and derived values or when the API contract
does not specify a single type. Add constraints only for source-backed UI validation.
When the element has one mode the compiler uses it. Add access on variables whose
direction differs from that mode or whose element has zero or two modes. Use [] for
an internal variable. Never clear a binding used by an earlier consumer.

Report unresolved semantic requirements as optional
"unresolved":{"user_read":["variable"],"user_write":["variable"],"api_mapping":["variable.field"],"explanation":"..."}.
The compiler derives requirement-level flow from bindings and API obligations.
When retrying, return the complete corrected bindings.
"""


PAIR_PROMPT = """
For this two-requirement request, the format above describes ONE value in the result.
Apply the binding rules independently to each entry in requirements. Both entries
use the shared ancestor_context and database_schema. Within each entry use only
its own steps, ui_elements and backend_apis. Return one JSON object keyed by the
two exact requirement IDs. Each value is a complete binding proposal in the format
above. Preserve unresolved items separately for each requirement.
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
        if framework.get("application_rules"):
            self.ui_primitives["application_rules"] = framework["application_rules"]
        if framework.get("app_shell"):
            self.ui_primitives["app_shell"] = dict(framework["app_shell"])
        # Only data bindings change in this phase. Element ownership is fixed.
        self.element_owners = {}
        for owner, ids in self.ui_primitives["requirements"].items():
            for eid in ids:
                self.element_owners.setdefault(eid, set()).add(owner)

    def propagate(self, arc_dir, *, batch_size=1):
        """Propagate obligations for all requirements with retry."""
        if self.console:
            self.console.show("UI Obligation Propagator | Phase 2: Obligation Propagation",
                            f"Processing {len(self.tree.leaves)} leaf requirements")

        pending = {}
        stats = {"pairs": 0, "accepted_leaves": 0, "fallback_leaves": 0}
        if batch_size == 2:
            self.ui_primitives["binding_batches"] = stats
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

            # Only proposals are paired. Publish and checkpoint in the original leaf order.
            if batch_size == 2 and not pending and idx < len(self.tree.leaves):
                other = self.tree.leaves[idx]
                try:
                    if self._can_pair(rid, other):
                        pending = self._paired_proposals(rid, other, stats)
                except (TypeError, KeyError, ValueError, AttributeError) as error:
                    # Never let speculative preparation of the next leaf fail this one.
                    pending = {rid: None, other: None}
                    if self.console:
                        self.console.show("UI binding fallback", str(error))
            try:
                obligation_analysis = pending.pop(rid, None)
                if obligation_analysis is None:
                    obligation_analysis = self._analyze_with_retry(rid, element_ids)
            except Exception as error:
                obligation_analysis = {"element_obligations": {}, "status": "FAILED",
                                       "diagnostics": [str(error)], "repair_attempts": 0}

            # Fill element data fields
            self._apply_analysis(obligation_analysis)
            # Store obligation analysis
            self.ui_primitives["obligations"][rid] = obligation_analysis

            if arc_dir and idx % 10 == 0:
                save_json(arc_dir / "ui_primitives_intermediate.json", self.ui_primitives)

        self.ui_primitives = repair_design(
            self.ui_primitives, (rid for rid in self.tree.leaves if self.ui_primitives["requirements"].get(rid)),
            self._issues, self._repair, limit=MAX_DESIGN_REPAIRS, console=self.console, label="UI bindings")
        refresh_ui_flows(self.ui_primitives, self.backend)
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

    def _can_pair(self, first, second):
        # Adjacent leaves are in topological order. Any dependency path with an
        # intermediate leaf would have placed that leaf between these two.
        tree = self.tree
        if (tree.parents.get(first) != tree.parents.get(second) or first in tree.leaf_dependencies[second]
                or len(tree.own_steps[first]) + len(tree.own_steps[second]) > 6
                or self.framework.get("validation", {}).get("errors")
                or any(rid in self.framework.get("proposal_failures", {}) for rid in (first, second))
                or any(rid not in self.backend["requirements"] for rid in (first, second))):
            return False
        assigned = self.framework["requirements"]
        left, right = assigned[first], assigned.get(second, [])
        if not left or not right or len(left) + len(right) > 24 or not set(left).isdisjoint(right):
            return False
        apis = self.backend["requirements"]
        api_ids = set(apis[first]) | set(apis[second])
        if not set(apis[first]).isdisjoint(apis[second]) or api_ids - self.backend["apis"].keys():
            return False
        for issue in self.backend.get("diagnostics", []):
            if issue.get("requirement") in (first, second) or issue.get("api_id") in api_ids:
                return False
        elements = self.ui_primitives["elements"]
        binding_keys = ("data", "user_read", "user_write", "api_mapping", "db_mapping")
        for ids in (left, right):
            if any(eid not in elements or any(elements[eid].get(key) for key in binding_keys) for eid in ids):
                return False
            if not any(elements[eid].get("mode") for eid in ids):
                return False
        return True

    def _paired_proposals(self, first, second, stats):
        """Attempt once. Invalid members use the normal single-leaf path and budget."""
        requests = {rid: self._binding_input(rid, self.framework["requirements"][rid], shared=True)
                    for rid in (first, second)}
        payload = {"database_schema": {"entities": self.schema.get("entities", {})},
                   "ancestor_context": self.tree.ancestor_context(first), "requirements": requests}
        if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 40_000:
            return {}
        stats["pairs"] += 1
        accepted = dict.fromkeys(requests)
        if self.console:
            self.console.show(f"Obligation Propagator | {first} + {second}", "Proposing independent bindings")
        try:
            result = self.model.generate_json(OBLIGATION_ANALYSIS_PROMPT + PAIR_PROMPT, payload)
        except (ValueError, ModelRequestError, IncompleteModelStreamError) as error:
            if self.console:
                self.console.show("UI binding fallback", str(error))
            result = None
        if isinstance(result, dict) and result.keys() <= requests.keys():
            for rid, task in requests.items():
                try:
                    if rid not in result:
                        raise ValueError("No proposal for this requirement")
                    analysis = self._expand_analysis(result[rid], task["ui_elements"], task["backend_apis"])
                    if not self._covers_pair_member(task, analysis):
                        raise ValueError("Unresolved bindings or incomplete access/API coverage")
                    accepted[rid] = analysis
                except (ValueError, TypeError, KeyError) as error:
                    if self.console:
                        self.console.show(f"UI binding fallback | {rid}", str(error))
        elif result is not None and self.console:
            self.console.show("UI binding fallback", "Unexpected requirement IDs or response format")
        count = sum(item is not None for item in accepted.values())
        stats["accepted_leaves"] += count
        stats["fallback_leaves"] += len(accepted) - count
        return accepted

    @staticmethod
    def _covers_pair_member(task, analysis):
        """Prefer a fresh individual proposal over accepting possible omissions."""
        if analysis["unresolved"]:
            return False
        bindings = analysis["element_obligations"]
        for eid, element in task["ui_elements"].items():
            if any(not bindings.get(eid, {}).get(mode) for mode in element.get("mode", [])):
                return False
        mapped = {parse_api_binding(path)[0] for item in bindings.values() for path in item["api_mapping"].values()}
        return task["backend_apis"].keys() <= mapped

    def _binding_input(self, rid, element_ids, *, shared=False, final=False):
        elements = self.ui_primitives["elements"]
        ui_elements = {eid: elements[eid] for eid in element_ids if eid in elements}

        backend_apis = self._get_related_apis(rid)
        payload = {**self.tree.design_source(rid), **rule_context(self.ui_primitives, rid),
                   "ui_elements": ui_elements, "backend_apis": backend_apis}
        if final:
            payload["database_schema"] = field_evidence(
                self.schema, *(api.get("data_obligation") for api in backend_apis.values()))
            payload["ui_elements"] = {
                eid: {key: value for key, value in element.items() if key not in {"component", "created_by", "id"}}
                for eid, element in ui_elements.items()}
            payload["backend_apis"] = {
                aid: {key: value for key, value in api.items() if key not in {"id", "type", "callees"}}
                for aid, api in backend_apis.items()}
        elif shared:
            del payload["ancestor_context"]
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

    def _analyze_with_retry(self, rid, element_ids, max_repairs=MAX_DESIGN_REPAIRS):
        """Analyze with retry on validation failure."""
        payload = self._binding_input(rid, element_ids)
        ui_elements = payload["ui_elements"]
        backend_apis = payload["backend_apis"]
        feedback = {}
        pending = None
        for attempt in range(max_repairs + 1):
            proposed = None
            try:
                proposed = self.model.generate_json(OBLIGATION_ANALYSIS_PROMPT, {**payload, **feedback})
                analysis = self._expand_analysis(proposed, ui_elements, backend_apis)
                if pending is not None:
                    # Do not let an empty retry erase valid bindings or open questions.
                    for eid, old in pending["element_obligations"].items():
                        analysis["element_obligations"].setdefault(eid, old)
                    if not analysis["unresolved"] and analysis["element_obligations"] == pending["element_obligations"]:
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
        unresolved = analysis.get("unresolved", {})
        if not isinstance(proposed, dict) or not isinstance(unresolved, dict):
            raise ValueError("element_obligations and unresolved must be objects")

        if unresolved:
            if not isinstance(unresolved.get("explanation"), str) or not unresolved["explanation"].strip():
                raise ValueError("unresolved needs a concrete explanation")
            for key, values in unresolved.items():
                if key != "explanation" and (key not in {"user_read", "user_write", "api_mapping"}
                        or not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values)):
                    raise ValueError(f"unresolved.{key}: use arrays of variable or field names")
        obligations = {}
        for eid, record in proposed.items():
            if eid not in ui_elements:
                raise ValueError(f"{eid}: use an assigned UI element ID")
            if not isinstance(record, dict):
                raise ValueError(f"{eid}: obligation must be an object")
            if unknown := record.keys() - {"data", "api_mapping", "db_mapping", "user_read", "user_write"}:
                raise ValueError(f"{eid}: unknown binding fields {sorted(unknown)}")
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
                    raise ValueError(f"{eid}.{var}: derivation needs a source api path, calculation and result dtype")
                if dtype is not None and (not isinstance(dtype, str) or not dtype.strip()):
                    raise ValueError(f"{eid}.{var}: dtype must be a nonempty string")
                nullable = False
                if mapping is not None:
                    if not isinstance(mapping, str):
                        raise ValueError(f"{eid}.{var}: api must be a contract field path")
                    api_id, _, _ = parse_api_binding(mapping)
                    if api_id not in backend_apis:
                        raise ValueError(f"{eid}.{var}: invalid API binding {mapping!r}; use the supplied API "
                                         "ID and its input/output field path")
                    obligation["api_mapping"][var] = mapping
                    schemas = self._api_field_schemas(mapping, backend_apis)
                    if not schemas:
                        raise ValueError(f"{eid}.{var}: unknown contract path {mapping!r}. Use [] for array "
                                         "items, bind a real source for derived values or report unresolved.")
                    if derivation and parse_api_binding(mapping)[1] != "output":
                        raise ValueError(f"{eid}.{var}: derive displayed values from an API output")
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
                    if obligation[key].get(var) != path:
                        raise ValueError(f"{eid}: preserve accepted shared binding {var} -> {path}. "
                                         "For another source append a binding with a distinct var and its access.")
            obligations[eid] = obligation
        return {"element_obligations": obligations, "unresolved": unresolved}

    @staticmethod
    def _summarize_flow(elements, backend_apis):
        calls = {aid: {"input_vars": set(), "output_vars": set()} for aid in backend_apis}
        for element in elements:
            for var, mapping in element.get("api_mapping", {}).items():
                api_id, direction, path = parse_api_binding(mapping)
                if api_id in calls and direction in ("input", "output") and path:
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
        return list(UIObligationPropagator._schemas_at_path(contract, path.split(".")))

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
