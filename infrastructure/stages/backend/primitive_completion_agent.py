"""Completion Stage Agent: Complete primitives with Request/Response/Precondition/Postcondition."""

import inspect
import json
from copy import deepcopy
from dataclasses import replace
from .primitive_links import CONTRACT_FIELDS, LINK_INSTRUCTION, reference_local_contracts
from .design_evidence import design_requirement, visual_tools, check_required
from infrastructure.stages.obligations import BACKEND_RULES, schema_context, schema_inventory
from infrastructure.shared.agent import BaseAgent, AgentTool
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel


WIRE_COVERAGE = """
Trace each operation from caller to callee and back. Specify path, query and body
placement, required values and server defaults. Make results usable by later actions by
including stable identifiers, editable values, option keys and labels, totals or
continuation data when needed. Keep list, detail and mutation results compatible.
Preserve scope and validation. Describe rejection outcomes and unchanged state in the
conditions. Keep internal fields private. Preserve signatures, obligations and consumers.
"""

PRIMITIVE_COMPLETION_PROMPT = WIRE_COVERAGE + """
# PRIMITIVE COMPLETION: COMPLETE BACKEND PRIMITIVES

Your task is to add Request/Response schemas and Pre/Post conditions to primitives declared in Declaration Stage.

## Input

You receive:
- Requirement description and steps
- Database schema
- **Declaration Stage primitives** with signatures and data obligations (already declared)

## Output

For each primitive from Declaration Stage, add:

### For API Primitives:
- **request**: Request body schema (JSON schema format)
- **response**: Response body schema
- **precondition**: Conditions that must be true before execution
- **postcondition**: State changes after successful execution

### For DB Access Primitives:
- **input**: Input parameters schema
- **output**: Return value schema
- **precondition**: Database state requirements
- **postcondition**: Database state changes

## Rules

1. **Wire and effect consistency**: Request/Response schemas must align with data
   obligations, preconditions and postconditions. Requests expose the inputs the client
   needs. Responses expose results required by the UI and later actions.
2. **Completeness**: Complete every declared primitive. Specify source-backed validation,
   authorization, success results and relevant rejection/error outcomes. Keep routes,
   caller/callee links and accepted consumers consistent.
3. **Types and boundaries**: Use JSON Schema types. Distinguish omitted, null, blank,
   defaulted and server-generated values where the evidence distinguishes them.
4. **Cross-stage links**: Use supplied UI bindings and triggers as a completeness signal,
   without changing their design. If an API cannot represent a required field or result,
   identify the primitive and missing wire field instead of silently dropping it.
5. Use read_field_image when visible controls or states clarify which fields the caller
   needs. Wait for the image result before submitting that contract.

## Tools

For a new contract, call `complete_primitive` with top-level arguments like
{"primitive_id":"db-example","request_schema":{},"response_schema":{},
 "precondition":"Input is valid.","postcondition":"Returns the matching record."}.
Each schema must be closed before the next top-level argument. If a schema is complex,
send `primitive_id` and one contract field at a time. The tool saves a draft and returns
the missing fields until the contract is complete. Keep tool arguments as a JSON object.
For a deeply nested list, first save its item schema in a separate call, then reference it.
{"primitive_id":"db-list","schema_defs":{"Row":{"type":"object","properties":{"id":{"type":"integer"}},"required":["id"]}}}
{"primitive_id":"db-list","response_schema":{"type":"object","properties":{"items":{"type":"array","items":{"$ref":"#/$defs/Row"}},"total":{"type":"integer"}},"required":["items","total"]}}
Only use saved definitions of this primitive. For a root array use type=array and items directly.
For an unchanged existing contract, call `reuse_primitive_contract` with the local declaration
ID. It copies the stored fields exactly. For an intentional change, update the existing
contract with source evidence using `update_related_primitive`.

Call `finish_completion` when all primitives are completed.
"""

COMPLETION_PROPOSAL = WIRE_COVERAGE + """Complete the declared backend primitives for the supplied requirement.
Return {"completions":[{"primitive_id":"id from declaration","request_schema":{},
"response_schema":{},"precondition":"condition before execution","postcondition":"successful outcome"}]}.
Use JSON Schema for request/response, or input/output for DB-access primitives, using the
same request_schema and response_schema keys. Capture the full wire contract and its
source-backed constraints. Preconditions and postconditions must cover the required
state, effects, errors and business rules that belong to the primitive. Preserve the
declaration's signature, callees and read/write obligations. Emit only the new fields.
Use one entry per supplied ID. Do not repeat the schema
inventory, declaration, plan, or compiler validation in your output.
"""

AUTHORIZATION_INSTRUCTION = (
    "For each API (not DB helpers), supply authorization. Use kind=matrix plus canonical resource "
    "and action when the API accesses a protected resource. Domain-specific actions come from the "
    "catalog, not just the HTTP verb. Use kind=public or kind=session only with a source-backed "
    "reason, for example a login entry point or the current session query."
)


def expand_schema(schema, definitions):
    """Inline only standalone draft schemas. Never rewrite enum, const or example values."""
    if not isinstance(schema, dict) or "$defs" in schema:
        return schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        part = definitions.get(ref.removeprefix("#/$defs/"))
        if part is None or len(schema) != 1 or '"$ref"' in json.dumps(part):
            raise ValueError(f"{ref}: use one saved standalone schema without nested references")
        return deepcopy(part)
    result = dict(schema)
    for key in ("properties", "patternProperties"):
        if isinstance(schema.get(key), dict):
            result[key] = {k: expand_schema(v, definitions) for k, v in schema[key].items()}
    for key in ("items", "additionalProperties", "not", "if", "then", "else", "contains"):
        if key in schema:
            result[key] = expand_schema(schema[key], definitions)
    for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
        if isinstance(schema.get(key), list):
            result[key] = [expand_schema(v, definitions) for v in schema[key]]
    return result


class PrimitiveCompletionAgent(BaseAgent):
    """Agent for Completion Stage: Complete primitives with details."""

    def __init__(self, requirement_id: str, requirement: dict, schema: dict,
                 declared_primitives: list, images: list = None,
                 model: TextModel = None, links=None, **options):
        super().__init__(model=model, **options)
        self.links = links
        self.primitive_references = links.references(requirement_id) if links else []
        self.requirement_id = requirement_id
        self.requirement = requirement
        self.schema = schema
        self.declared_primitives = declared_primitives
        self.images = images or []

        self.completed_primitives = []
        self.defer_publication = False
        self.finished = False

    def build_system_prompt(self) -> str:
        return BACKEND_RULES + PRIMITIVE_COMPLETION_PROMPT + LINK_INSTRUCTION

    def tool_error_feedback(self, call, error):
        result = super().tool_error_feedback(call, error)
        if call.function.name == "complete_primitive" and isinstance(error, (json.JSONDecodeError, TypeError)):
            result["instruction"] = (
                'Retry as a native object with primitive_id and one top-level contract field at a time. '
                'For nested lists save the item object in schema_defs first, then use {"$ref":"#/$defs/Row"} '
                'as items. Keep total inside properties and required inside its object. Keep successful calls.'
            )
        return result

    def build_user_prompt(self, task: dict, *, include_schema=True) -> dict:
        """Build Completion Stage task prompt."""
        completed = {p["id"]: p for p in self.completed_primitives}
        prompt = {
            **(schema_context("database_schema", schema_inventory(self.schema, self.requirement, self.declared_primitives))
               if include_schema else {}),
            "task": "Complete primitives with Request/Response and Pre/Post conditions",
            "requirement": design_requirement(self.requirement_id, self.requirement),
            **({"db_assumptions": self.requirement["db_assumptions"]} if self.requirement.get("db_assumptions") else {}),
            "inherited_obligations": self.requirement.get("inherited_obligations", {}),
            "declared_primitives": [completed.get(p["id"], p) for p in self.declared_primitives],
            "instructions": [
                "Complete the remaining contracts against their data obligations, then call finish_completion."
            ]
        }
        if matrix := self.requirement.get("authorization_matrix"):
            prompt["authorization_matrix"] = matrix
            prompt["instructions"].append(AUTHORIZATION_INSTRUCTION)

        if self.requirement.get("final_repair"):
            prompt["final_repair"] = self.requirement["final_repair"]
        if self.images:
            prompt["visual_references"] = [{"reference": item["reference"], "name": item.get("name", "")}
                                           for item in self.images]
        if self.links:
            related = self.links.context(self.requirement_id, self.declared_primitives, include_instruction=False)
            prompt["related_design"] = reference_local_contracts(related, prompt["declared_primitives"], "declared_primitives")
        return prompt

    def propose_completion(self, task):
        """Apply independently usable completion records with the native handlers."""
        if self.links or self.images:
            # The completion pass can see declarations from requirements designed later.
            return
        if not 1 <= len(self.declared_primitives) <= 12:
            return
        prompt = self.build_user_prompt(task)
        prompt.pop("instructions")
        instructions = BACKEND_RULES + COMPLETION_PROPOSAL
        if "authorization_matrix" in prompt:
            instructions += "\n" + AUTHORIZATION_INSTRUCTION
        try:
            proposal = self.model.generate_json(instructions, prompt)
        except ModelRequestError as error:
            if not error.retryable:
                raise
            return [{"error": str(error)}]
        except (ValueError, IncompleteModelStreamError) as error:
            rejected = {"error": str(error)}
            if isinstance(error, json.JSONDecodeError):
                rejected["rejected_proposal"] = error.doc
            return [rejected]
        return self.apply_completion_proposal(proposal)

    def apply_completion_proposal(self, proposal, *, allow_reuse=False):
        rows = proposal.get("completions") if isinstance(proposal, dict) else None
        if not isinstance(proposal, dict):
            return [{"error": "Expected a completion object"}]
        reuse = proposal.get("reuse", [])
        if allow_reuse and rows is None:
            rows = []
        allowed = {"completions", "reuse"} if allow_reuse else {"completions"}
        if (not isinstance(rows, list) or proposal.keys() - allowed or not isinstance(reuse, list)
                or any(not isinstance(pid, str) for pid in reuse)):
            return [{"error": "Invalid completion or reuse records", "rejected_proposal": proposal}]
        complete = self.tools["complete_primitive"].handler
        issues, accepted = [], set()
        for row in rows:
            try:
                if not isinstance(row, dict):
                    raise ValueError("Each completion must be an object")
                inspect.signature(complete).bind(**row)
                primitive_id = row["primitive_id"]
                if not isinstance(primitive_id, str) or primitive_id in accepted:
                    raise ValueError("Supply one completion per declared primitive ID")
                result = complete(**row)
                if result["status"] != "completed":
                    raise ValueError(result.get("message") or f"Missing contract fields: {result.get('missing_fields')}")
                accepted.add(primitive_id)
            except (TypeError, ValueError) as error:
                issues.append({"primitive_id": row.get("primitive_id") if isinstance(row, dict) else None,
                               "error": str(error), "rejected_record": row})
        for primitive_id in reuse:
            try:
                if primitive_id in accepted or "reuse_primitive_contract" not in self.tools:
                    raise ValueError("Reuse one stored contract per local primitive ID")
                result = self.tools["reuse_primitive_contract"].handler(primitive_id)
                if result["status"] != "completed":
                    raise ValueError(result["message"])
                accepted.add(primitive_id)
            except (TypeError, ValueError) as error:
                issues.append({"primitive_id": primitive_id, "error": str(error)})
        pending = sorted({primitive["id"] for primitive in self.declared_primitives}
                         - {primitive["id"] for primitive in self.completed_primitives})
        if not pending and not issues:
            self.tools["finish_completion"].handler()
            return None
        return [{"accepted_completions": self.completed_primitives,
                 "remaining_ids": pending, "diagnostics": issues,
                 "instruction": "Use complete_primitive for pending records, then finish_completion."}]

    def build_tools(self) -> list[AgentTool]:
        """Build tools for completing primitives."""
        tools = []
        matrix = self.requirement.get("authorization_matrix", {})
        resources = {entry["id"] for entry in matrix.get("resources", [])}
        actions = {entry["id"] for entry in matrix.get("actions", [])}
        drafts = {}

        # complete_primitive
        def complete_handler(
            primitive_id: str,
            request_schema: dict | None = None,
            response_schema: dict | None = None,
            precondition: str | None = None,
            postcondition: str | None = None,
            authorization: dict | None = None,
            schema_defs: dict | None = None,
        ):
            """Complete a primitive with Request/Response and conditions."""
            # Find the Declaration Stage primitive
            phase1_prim = next(
                (p for p in self.declared_primitives if p["id"] == primitive_id),
                None
            )

            if not phase1_prim:
                return {"status": "error", "message": f"Primitive {primitive_id} not found in Declaration Stage"}

            required = ["request_schema", "response_schema", "precondition", "postcondition"]
            if matrix and phase1_prim["type"] == "api":
                required.append("authorization")
            submitted = {"request_schema": request_schema, "response_schema": response_schema,
                         "precondition": precondition, "postcondition": postcondition, "authorization": authorization,
                         "schema_defs": schema_defs}
            submitted = {key: value for key, value in submitted.items() if value is not None}
            if not submitted:
                raise ValueError("Include at least one top-level contract field in addition to primitive_id.")
            for key, value in submitted.items():
                if key in {"precondition", "postcondition"}:
                    if not isinstance(value, str) or not value.strip():
                        raise ValueError(f"Supply a nonempty string for {key}.")
                elif not isinstance(value, dict):
                    raise ValueError(f"Supply a JSON object for {key}.")
                elif key.endswith("_schema") and {"precondition", "postcondition"} & value.keys():
                    raise ValueError(f"Close {key} before supplying precondition or postcondition as tool arguments.")
            draft = {**drafts.get(primitive_id, {}), **submitted}
            if schema_defs is not None:
                draft["schema_defs"] = {**drafts.get(primitive_id, {}).get("schema_defs", {}), **schema_defs}
            definitions = draft.get("schema_defs", {})
            for name, part in definitions.items():
                if not name or not isinstance(part, dict):
                    raise ValueError("schema_defs maps names to JSON Schema objects.")
                check_required(part, name)
            expanded = {}
            for key in ("request_schema", "response_schema"):
                if key in draft:
                    expanded[key] = expand_schema(draft[key], definitions)
                    check_required(expanded[key], f"{primitive_id}.{key}")
            if missing := [key for key in required if key not in draft]:
                drafts[primitive_id] = draft
                return {"status": "draft", "primitive_id": primitive_id, "missing_fields": missing}

            # Create completed primitive
            completed = {
                **phase1_prim,
                "request" if phase1_prim["type"] == "api" else "input": expanded["request_schema"],
                "response" if phase1_prim["type"] == "api" else "output": expanded["response_schema"],
                "precondition": draft["precondition"],
                "postcondition": draft["postcondition"],
            }
            if matrix and phase1_prim["type"] == "api":
                authorization = draft["authorization"]
                kind = authorization.get("kind")
                if kind == "matrix":
                    resource, action = authorization.get("resource"), authorization.get("action")
                    if not isinstance(resource, str) or resource not in resources or not isinstance(action, str) or action not in actions:
                        raise ValueError("Use a canonical matrix resource and action from the catalog")
                    completed["authorization"] = {"kind": "matrix", "resource": resource, "action": action}
                elif kind in ("public", "session") and isinstance(authorization.get("reason"), str) and authorization["reason"].strip():
                    completed["authorization"] = {"kind": kind, "reason": authorization["reason"]}
                else:
                    raise ValueError("Use kind=matrix, or supply a source-backed reason for kind=public or kind=session")

            if self.links:
                for row in self.links.matching(completed):
                    previous = row["primitive"]
                    conflicts = [key for key in CONTRACT_FIELDS if key in previous and key in completed
                                 and previous[key] != completed[key]]
                    if conflicts:
                        return {"status": "error", "message": "Existing contract differs. Preserve it or use "
                                "update_related_primitive with a source-backed reason before completing. "
                                "For unchanged behavior call reuse_primitive_contract with the local primitive ID.",
                                "requirement_id": row["requirement_id"], "primitive_id": previous["id"],
                                "conflicting_fields": sorted(conflicts)}
                if not self.defer_publication:
                    self.links.publish(completed)

            for index, entry in enumerate(self.completed_primitives):
                if entry["id"] == primitive_id:
                    self.completed_primitives[index] = completed
                    break
            else:
                self.completed_primitives.append(completed)
            drafts.pop(primitive_id, None)
            return {"status": "completed", "primitive_id": primitive_id}

        tools.append(AgentTool(
            name="complete_primitive",
            description="Submit one or more top-level contract fields for a local declaration. Returns draft and "
                        "missing_fields until all required fields are present, then returns completed on success.",
            parameters={
                "type": "object",
                "properties": {
                    "primitive_id": {"type": "string", "description": "Primitive ID from Declaration Stage"},
                    "request_schema": {"type": "object", "description": "Request/Input schema (JSON schema)"},
                    "response_schema": {"type": "object", "description": "Response/Output schema (JSON schema)"},
                    "schema_defs": {"type": "object", "description": "Optional flat map of standalone nested schemas for this ID. Reference with $ref #/$defs/Name."},
                    "precondition": {"type": "string", "description": "Precondition description"},
                    "postcondition": {"type": "string", "description": "Postcondition description"},
                    **({"authorization": {"type": "object", "description": "API authorization classification",
                                          "properties": {"kind": {"type": "string", "enum": ["matrix", "session", "public"]},
                                                         "resource": {"type": "string"}, "action": {"type": "string"},
                                                         "reason": {"type": "string"}},
                                          "required": ["kind"], "additionalProperties": False}} if matrix else {})
                },
                "required": ["primitive_id"],
                "additionalProperties": False
            },
            handler=complete_handler
        ))

        if self.links:
            def reuse_contract(primitive_id):
                declaration = next((p for p in self.declared_primitives if p["id"] == primitive_id), None)
                if declaration is None:
                    raise ValueError(f"Use a local declaration ID. Unknown primitive {primitive_id!r}.")
                is_api = declaration["type"] == "api"
                request_key, response_key = ("request", "response") if is_api else ("input", "output")
                fields = {request_key, response_key, "precondition", "postcondition"}
                if matrix and is_api:
                    fields.add("authorization")
                for row in self.links.matching(declaration):
                    primitive = row["primitive"]
                    if fields <= primitive.keys():
                        return complete_handler(primitive_id, deepcopy(primitive[request_key]),
                                                deepcopy(primitive[response_key]), primitive["precondition"],
                                                primitive["postcondition"], deepcopy(primitive.get("authorization")))
                raise ValueError(f"No complete stored contract for {primitive_id!r}. Use complete_primitive.")

            tools.append(AgentTool(
                "reuse_primitive_contract", "Copy the complete stored contract for a local declaration with the same "
                "primitive identity. Returns completed if it passes validation.",
                {"type": "object", "properties": {"primitive_id": {"type": "string", "description": "Local declaration ID."}},
                 "required": ["primitive_id"], "additionalProperties": False}, reuse_contract,
            ))

        # finish_completion
        def finish_handler():
            """Signal Completion Stage completion."""
            missing = {p["id"] for p in self.declared_primitives} - {p["id"] for p in self.completed_primitives}
            missing.update(drafts)
            if missing:
                raise ValueError(f"Complete these primitives before finishing: {', '.join(sorted(missing))}")
            self.finished = True
            return {
                "status": "completion_complete",
                "completed_count": len(self.completed_primitives),
                "total_count": len(self.declared_primitives)
            }

        tools.append(AgentTool(
            name="finish_completion",
            description="Signal that Completion Stage is complete",
            parameters={
                "type": "object",
                "properties": {},
                "additionalProperties": False
            },
            handler=finish_handler
        ))

        if self.links:
            related_tools = self.links.tools(self.requirement_id, references=self.primitive_references)
            update_tool = related_tools[-1]
            update_handler = update_tool.handler

            def update_and_refresh(**arguments):
                result = update_handler(**arguments)
                for primitive in self.completed_primitives:
                    matches = sorted(self.links.matching(primitive),
                                     key=lambda row: row["requirement_id"] != self.requirement_id)
                    if matches:
                        primitive.update(deepcopy(matches[0]["primitive"]))
                return result

            related_tools[-1] = replace(update_tool, handler=update_and_refresh)
            tools.extend(related_tools)
        return tools + visual_tools(self)

    def get_completed_primitives(self) -> list:
        """Get all completed primitives."""
        return self.completed_primitives
