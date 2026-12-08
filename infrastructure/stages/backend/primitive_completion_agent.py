"""Completion Stage Agent: Complete primitives with Request/Response/Precondition/Postcondition."""

import json
from infrastructure.shared.agent import BaseAgent, AgentTool
from infrastructure.shared.models.text import TextModel


PRIMITIVE_COMPLETION_PROMPT = """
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

## Example

**Declaration Stage Output** (what you receive):
```json
{
  "id": "api-auth-login",
  "type": "api",
  "signature": "POST /api/auth/login",
  "data_obligation": {
    "read": ["user.username", "user.password_hash"],
    "write": ["session.token", "session.user_id"]
  },
  "callees": ["db-user-find-by-username", "db-session-create"]
}
```

**Completion Stage Output** (what you produce):
```json
{
  "id": "api-auth-login",
  "type": "api",
  "signature": "POST /api/auth/login",
  "data_obligation": {...},
  "callees": [...],
  "request": {
    "type": "object",
    "properties": {
      "username": {"type": "string"},
      "password": {"type": "string"}
    },
    "required": ["username", "password"]
  },
  "response": {
    "type": "object",
    "properties": {
      "token": {"type": "string"},
      "user": {"type": "object"}
    }
  },
  "precondition": "User exists and password matches",
  "postcondition": "Session created with valid token"
}
```

## Rules

1. **Schema Consistency**: Request/Response schemas must align with data obligations
2. **Completeness**: All primitives from Declaration Stage must be completed
3. **Type Safety**: Use JSON schema types (string, number, boolean, object, array)

## Tools

Use `complete_primitive` for each primitive.

Call `finish_completion` when all primitives are completed.
"""


class PrimitiveCompletionAgent(BaseAgent):
    """Agent for Completion Stage: Complete primitives with details."""

    def __init__(self, requirement_id: str, requirement: dict, schema: dict,
                 declared_primitives: list, images: list = None,
                 model: TextModel = None, **options):
        super().__init__(model=model, **options)
        self.requirement_id = requirement_id
        self.requirement = requirement
        self.schema = schema
        self.declared_primitives = declared_primitives
        self.images = images or []

        self.completed_primitives = []
        self.finished = False

    def build_system_prompt(self) -> str:
        return PRIMITIVE_COMPLETION_PROMPT

    def build_user_prompt(self, task: dict) -> str:
        """Build Completion Stage task prompt."""
        # Extract step details
        steps_detail = []
        for step in self.requirement.get("steps", []):
            steps_detail.append({
                "id": step["id"],
                "scenario": step.get("scenario", {}).get("name", ""),
                "Given": step.get("Given", ""),
                "When": step.get("When", ""),
                "Then": step.get("Then", "")
            })

        # Build schema inventory
        schema_inventory = {}
        for name, entity in self.schema["entities"].items():
            fields_detail = {}
            for field_name, field_def in entity["fields"].items():
                fields_detail[field_name] = {
                    "type": field_def["type"],
                    "nullable": field_def["nullable"]
                }
            schema_inventory[name] = {
                "description": entity["description"],
                "fields": fields_detail
            }

        prompt = {
            "task": "Complete primitives with Request/Response and Pre/Post conditions",
            "requirement": {
                "id": self.requirement_id,
                "name": self.requirement.get("name", ""),
                "steps": steps_detail
            },
            "database_schema": schema_inventory,
            "declared_primitives": self.declared_primitives,
            "instructions": [
                "1. For each Declaration Stage primitive, add:",
                "   - Request/Input schema (JSON schema format)",
                "   - Response/Output schema",
                "   - Precondition (what must be true before)",
                "   - Postcondition (what changes after)",
                "2. Ensure schemas match data obligations",
                "3. Call finish_completion when all primitives are completed"
            ]
        }
        if matrix := self.requirement.get("authorization_matrix"):
            prompt["authorization_matrix"] = matrix
            prompt["instructions"].append(
                "For each API (not DB helpers), supply authorization. Use kind=matrix plus canonical resource "
                "and action when the API accesses a protected resource. Domain-specific actions come from the "
                "catalog, not just the HTTP verb. Use kind=public or kind=session only with a source-backed "
                "reason, for example a login entry point or the current session query."
            )

        return json.dumps(prompt, ensure_ascii=False, indent=2)

    def build_tools(self) -> list[AgentTool]:
        """Build tools for completing primitives."""
        tools = []
        matrix = self.requirement.get("authorization_matrix", {})
        resources = {entry["id"] for entry in matrix.get("resources", [])}
        actions = {entry["id"] for entry in matrix.get("actions", [])}

        # complete_primitive
        def complete_handler(
            primitive_id: str,
            request_schema: dict,
            response_schema: dict,
            precondition: str,
            postcondition: str,
            authorization: dict | None = None,
        ):
            """Complete a primitive with Request/Response and conditions."""
            # Find the Declaration Stage primitive
            phase1_prim = next(
                (p for p in self.declared_primitives if p["id"] == primitive_id),
                None
            )

            if not phase1_prim:
                return {"status": "error", "message": f"Primitive {primitive_id} not found in Declaration Stage"}

            # Create completed primitive
            completed = {
                **phase1_prim,
                "request" if phase1_prim["type"] == "api" else "input": request_schema,
                "response" if phase1_prim["type"] == "api" else "output": response_schema,
                "precondition": precondition,
                "postcondition": postcondition
            }
            if matrix and phase1_prim["type"] == "api":
                if not isinstance(authorization, dict):
                    raise ValueError("Supply authorization for this API")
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

            for index, entry in enumerate(self.completed_primitives):
                if entry["id"] == primitive_id:
                    self.completed_primitives[index] = completed
                    break
            else:
                self.completed_primitives.append(completed)
            return {"status": "completed", "primitive_id": primitive_id}

        tools.append(AgentTool(
            name="complete_primitive",
            description="Complete a primitive with Request/Response schemas and Pre/Post conditions",
            parameters={
                "type": "object",
                "properties": {
                    "primitive_id": {"type": "string", "description": "Primitive ID from Declaration Stage"},
                    "request_schema": {"type": "object", "description": "Request/Input schema (JSON schema)"},
                    "response_schema": {"type": "object", "description": "Response/Output schema (JSON schema)"},
                    "precondition": {"type": "string", "description": "Precondition description"},
                    "postcondition": {"type": "string", "description": "Postcondition description"},
                    **({"authorization": {"type": "object", "description": "API authorization classification",
                                          "properties": {"kind": {"type": "string", "enum": ["matrix", "session", "public"]},
                                                         "resource": {"type": "string"}, "action": {"type": "string"},
                                                         "reason": {"type": "string"}},
                                          "required": ["kind"], "additionalProperties": False}} if matrix else {})
                },
                "required": ["primitive_id", "request_schema", "response_schema", "precondition", "postcondition"],
                "additionalProperties": False
            },
            handler=complete_handler
        ))

        # finish_completion
        def finish_handler():
            """Signal Completion Stage completion."""
            missing = {p["id"] for p in self.declared_primitives} - {p["id"] for p in self.completed_primitives}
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

        return tools

    def get_completed_primitives(self) -> list:
        """Get all completed primitives."""
        return self.completed_primitives
