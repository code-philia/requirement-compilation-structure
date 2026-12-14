"""Declaration Stage Agent: Declare primitives with signatures and obligations."""

import json
from copy import deepcopy
import re
from .primitive_links import LINK_INSTRUCTION, ROUTE_RULES, check_host_route
from .design_evidence import visual_tools
from infrastructure.stages.obligations import BACKEND_RULES, schema_context, schema_inventory
from infrastructure.shared.agent import BaseAgent, AgentTool
from infrastructure.shared.models.text import TextModel
from infrastructure.stages.database.obligations.records import check_symbols


PRIMITIVE_DECLARATION_PROMPT = """
# PRIMITIVE DECLARATION: DECLARE BACKEND PRIMITIVES

Your task is to declare API and DB Access primitives with signatures and data obligations.

## Input

You receive:
- Requirement description (name, steps with Given/When/Then)
- Database schema (tables, fields, types)
- Data obligations (fields that must be read/written)
- Step effects when reviewed. If absent use requirement effects and the source steps.

## Output

For each requirement, declare:

### 1. API Primitives
Each API primitive must have:
- **signature**: HTTP method and path (e.g., "POST /api/auth/login")
- **data_obligation**:
  - `read`: List of fields to read (e.g., ["user.username", "user.password_hash"])
  - `write`: List of fields to write (e.g., ["session.token", "session.user_id"])
- **callees**: List of DB Access primitive IDs this API calls

### 2. DB Access Primitives
Each DB Access primitive must have:
- **signature**: Function signature (e.g., "findUserByUsername(username: string)")
- **data_obligation**:
  - `read`: Database fields to read
  - `write`: Database fields to write
- **callers**: List of API primitive IDs that call this

## Rules

1. **Obligation Conservation**:
   - REQ.obligation must be covered by the APIs. Preserve source-backed effects required by other consumers of a reused API.
   - API.obligation = ∪ (DBAccess.obligation) for all callees

2. **Naming**:
   - API IDs: `api-{domain}-{action}` (e.g., `api-auth-login`)
   - DB Access IDs: `db-{entity}-{action}` (e.g., `db-user-find-by-username`)

3. **Completeness**:
   - Cover every persistent effect of When/Then. Given is context. UI-only steps need no API.
   - Every required field must appear in obligations

4. **Field Format**:
   - Use dot notation: `{table}.{field}` (e.g., `user.username`)
   - Only reference fields that exist in schema

## Tools

Use `declare_api_primitive` and `declare_db_access_primitive` to create primitives.
Before declaring a route that may already exist, look it up by method and path using
`search_backend_primitives` when available. If the contract already serves the same
behavior, use `reuse_backend_primitive` with the returned owner and ID.

Batch independent lookups in one response. Once the evidence is sufficient,
submit related declarations together with `finish_declaration` last in that response.
"""


class PrimitiveDeclarationAgent(BaseAgent):
    """Agent for Declaration Stage: Declare primitives with signatures and obligations."""

    def __init__(self, requirement_id: str, requirement: dict, schema: dict,
                 images: list = None, model: TextModel = None, links=None, **options):
        super().__init__(model=model, **options)
        # The external registry is stable during a declaration. With no prior
        # primitives, every cross-requirement search would return an empty list.
        self.links = links if links and any(links.iter_recall_records()) else None
        self.primitive_references = links.references(requirement_id) if links else []
        self.requirement_id = requirement_id
        self.requirement = requirement
        self.schema = schema
        self.images = images or []

        self.api_primitives = []
        self.db_primitives = []
        self.finished = False
        self.repairing = False

    def _declare(self, primitives, primitive):
        identity, signature = primitive["id"], primitive["signature"]
        if not isinstance(identity, str) or not identity.strip():
            raise ValueError("A primitive ID must be a nonempty string")
        if not isinstance(signature, str) or not signature.strip():
            raise ValueError(f"{identity}: supply a nonempty signature")
        if primitive["type"] == "api":
            if not re.fullmatch(r"[A-Z]+\s+/(?!/)[^\s\\#]*", signature.strip()):
                raise ValueError(f"{identity}: API signature must contain an HTTP method and full path")
            check_host_route(signature)
        refs = primitive["callees"] if primitive["type"] == "api" else primitive["callers"]
        if not isinstance(refs, list) or any(not isinstance(ref, str) or not ref.strip() for ref in refs):
            raise ValueError(f"{identity}: caller/callee references must be an array of primitive IDs")
        check_symbols([primitive["data_obligation"]], self.schema)
        for index, previous in enumerate(primitives):
            if previous["id"] == primitive["id"]:
                primitives[index] = primitive
                return {"status": "updated", "primitive_id": primitive["id"]}
        primitives.append(primitive)
        return {"status": "declared", "primitive_id": primitive["id"]}

    def build_system_prompt(self) -> str:
        return BACKEND_RULES + PRIMITIVE_DECLARATION_PROMPT + ROUTE_RULES + (
            LINK_INSTRUCTION if self.links else
            "\nNo prior primitives are available for lookup. Declare the required primitives directly."
        )

    def build_user_prompt(self, task: dict) -> str:
        """Build Declaration Stage task prompt."""
        # Extract step details
        steps_detail = []
        step_obligations = self.requirement.get("step_db_obligations", {})

        for step in self.requirement.get("steps", []):
            step_id = step["id"]
            step_obl = step_obligations.get(step_id, {})

            steps_detail.append({
                "id": step_id,
                "scenario": step.get("scenario", {}).get("name", ""),
                "Given": step.get("Given", ""),
                "When": step.get("When", ""),
                "Then": step.get("Then", ""),
                **({"references": step["references"]} if step.get("references") else {}),
                **({"obligation": step_obl} if step_id in step_obligations else {}),
            })

        req_obligation = self.requirement.get("db_obligation", {})
        prompt = {
            **schema_context("database_schema", schema_inventory(self.schema, self.requirement)),
            "task": "Declare API and DB Access primitives with signatures and obligations",
            "requirement": {
                "id": self.requirement_id,
                "name": self.requirement.get("name", ""),
                "description": self.requirement.get("description", ""),
                "steps": steps_detail
            },
            "requirement_obligation": {
                "read": req_obligation.get("read", []),
                "write": req_obligation.get("write", [])
            },
            **({"db_assumptions": self.requirement["db_assumptions"]} if self.requirement.get("db_assumptions") else {}),
            "inherited_obligations": self.requirement.get("inherited_obligations", {}),
            "instructions": [
                "1. Analyze each step (Given/When/Then) and its obligations",
                "2. Declare API primitives with HTTP method + path",
                "3. Declare DB Access primitives with function signatures",
                "4. Ensure obligation conservation holds",
                "5. Call finish_declaration when done"
            ]
        }

        if self.requirement.get("final_repair"):
            prompt["final_repair"] = self.requirement["final_repair"]
        if self.images:
            prompt["visual_references"] = [{"reference": item["reference"], "name": item.get("name", "")}
                                           for item in self.images]
        if self.links:
            prompt["related_design"] = self.links.context(
                self.requirement_id, self.get_primitives(), include_instruction=False)
        return json.dumps(prompt, ensure_ascii=False, separators=(",", ":"))

    def build_tools(self) -> list[AgentTool]:
        """Build tools for declaring primitives."""
        tools = []

        # declare_api_primitive
        def declare_api_handler(
            primitive_id: str,
            signature: str,
            read_fields: list,
            write_fields: list,
            callees: list
        ):
            """Declare an API primitive."""
            primitive = {
                "id": primitive_id,
                "type": "api",
                "signature": signature,
                "data_obligation": {
                    "read": read_fields,
                    "write": write_fields
                },
                "callees": callees
            }
            return self._declare(self.api_primitives, primitive)

        tools.append(AgentTool(
            name="declare_api_primitive",
            description="Declare an API primitive with signature and data obligations",
            parameters={
                "type": "object",
                "properties": {
                    "primitive_id": {"type": "string", "description": "Primitive ID (e.g., 'api-auth-login')"},
                    "signature": {"type": "string", "description": "HTTP method and path (e.g., 'POST /api/auth/login')"},
                    "read_fields": {"type": "array", "items": {"type": "string"}, "description": "Fields to read (e.g., ['user.username'])"},
                    "write_fields": {"type": "array", "items": {"type": "string"}, "description": "Fields to write"},
                    "callees": {"type": "array", "items": {"type": "string"}, "description": "DB Access primitive IDs this API calls"}
                },
                "required": ["primitive_id", "signature", "read_fields", "write_fields", "callees"],
                "additionalProperties": False
            },
            handler=declare_api_handler
        ))

        # declare_db_access_primitive
        def declare_db_handler(
            primitive_id: str,
            signature: str,
            read_fields: list,
            write_fields: list,
            callers: list
        ):
            """Declare a DB Access primitive."""
            primitive = {
                "id": primitive_id,
                "type": "db_access",
                "signature": signature,
                "data_obligation": {
                    "read": read_fields,
                    "write": write_fields
                },
                "callers": callers
            }
            return self._declare(self.db_primitives, primitive)

        tools.append(AgentTool(
            name="declare_db_access_primitive",
            description="Declare a DB Access primitive with signature and data obligations",
            parameters={
                "type": "object",
                "properties": {
                    "primitive_id": {"type": "string", "description": "Primitive ID (e.g., 'db-user-find')"},
                    "signature": {"type": "string", "description": "Function signature (e.g., 'findUserByUsername(username: string)')"},
                    "read_fields": {"type": "array", "items": {"type": "string"}, "description": "Database fields to read"},
                    "write_fields": {"type": "array", "items": {"type": "string"}, "description": "Database fields to write"},
                    "callers": {"type": "array", "items": {"type": "string"}, "description": "API primitive IDs that call this"}
                },
                "required": ["primitive_id", "signature", "read_fields", "write_fields", "callers"],
                "additionalProperties": False
            },
            handler=declare_db_handler
        ))

        # finish_declaration
        def finish_handler(remove_primitive_ids: list[str] | None = None):
            """Signal Declaration Stage completion."""
            if remove_primitive_ids:
                if not self.repairing:
                    raise ValueError("Primitive removal is available during repair only")
                available = {primitive["id"] for primitive in self.get_primitives()}
                if not isinstance(remove_primitive_ids, list) or any(
                    not isinstance(pid, str) or pid not in available for pid in remove_primitive_ids
                ):
                    raise ValueError("remove_primitive_ids must be an array of existing primitive IDs")
                for collection in (self.api_primitives, self.db_primitives):
                    collection[:] = [p for p in collection if p["id"] not in remove_primitive_ids]
            self.finished = True
            return {
                "status": "declaration_complete",
                "api_primitives_count": len(self.api_primitives),
                "db_primitives_count": len(self.db_primitives)
            }

        tools.append(AgentTool(
            name="finish_declaration",
            description="Signal that Declaration Stage declaration is complete",
            parameters={
                "type": "object",
                "properties": {"remove_primitive_ids": {"type": "array", "items": {"type": "string"},
                                                        "description": "Optional IDs to remove during obligation repair"}},
                "additionalProperties": False
            },
            handler=finish_handler
        ))

        if self.links:
            tools.extend(self.links.tools(self.requirement_id, references=self.primitive_references))

            def reuse(requirement_id, primitive_id):
                if requirement_id == self.requirement_id:
                    raise ValueError("The primitive already belongs to the current requirement. Use its local ID.")
                self.links.locate(requirement_id, primitive_id)
                available = {p["id"]: p for p in self.links.design["requirements"].get(requirement_id, {}).get("primitives", [])}
                pending, imported = [primitive_id], set()
                while pending:
                    pid = pending.pop()
                    if pid in imported:
                        continue
                    if pid not in available:
                        raise ValueError(f"Missing callee {pid} in source requirement")
                    imported.add(pid)
                    pending.extend(available[pid].get("callees", []))
                self.links.confirm(self.primitive_references, self.requirement_id, requirement_id,
                                   primitive_id, "reuse", "Reuse the existing primitive in this requirement.")
                for pid in sorted(imported):
                    primitive = deepcopy(available[pid])
                    collection = self.api_primitives if primitive["type"] == "api" else self.db_primitives
                    self._declare(collection, primitive)
                return {"status": "reused", "primitive_ids": sorted(imported)}

            tools.append(AgentTool("reuse_backend_primitive", "Use the external result's target fields. Copies the "
                "primitive and its callees into the current declaration and returns the imported IDs.",
                {"type": "object", "properties": {
                    "requirement_id": {"type": "string", "description": "Owner from target.requirement_id."},
                    "primitive_id": {"type": "string", "description": "ID from target.primitive_id."}},
                 "required": ["requirement_id", "primitive_id"], "additionalProperties": False}, reuse))
        return tools + visual_tools(self)

    def get_primitives(self) -> list:
        """Get all declared primitives."""
        return self.api_primitives + self.db_primitives
