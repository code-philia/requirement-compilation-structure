"""Backend API Primitive definition and obligation validation."""

import json
from infrastructure.shared.agent import AgentTool

PRIMITIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "Stable primitive ID (e.g., 'API-search-trains')"},
        "signature": {"type": "string", "description": "API signature: method and path (e.g., 'GET /api/trains/search')"},
        "description": {"type": "string", "description": "What this API does"},
        "input": {"type": "object", "description": "Request/input data schema"},
        "output": {"type": "object", "description": "Response/output data schema"},
        "read": {"type": "array", "items": {"type": "string"}, "description": "DB fields to read (table.field format)"},
        "write": {"type": "array", "items": {"type": "string"}, "description": "DB fields to write (table.field format)"},
        "precondition": {"type": "string", "description": "Conditions that must be true before execution"},
        "postcondition": {"type": "string", "description": "Conditions that must be true after execution"},
        "callers": {"type": "array", "items": {"type": "string"}, "description": "Who calls this API (frontend pages/components or other APIs)"},
        "callees": {"type": "array", "items": {"type": "string"}, "description": "What this API calls (other API IDs or external services)"},
        "reason": {"type": "string", "description": "Why this API is needed and how it fulfills requirement obligations"}
    },
    "required": ["id", "signature", "description", "read", "write", "reason"],
    "additionalProperties": False
}


def validate_obligation_field(field: str, schema: dict) -> None:
    """Validate a single obligation field has table.field format and exists in schema."""
    parts = field.split(".")
    if len(parts) != 2:
        raise ValueError(f"Obligation field must be table.field format, got: {field}")
    table, column = parts
    if table not in schema["entities"]:
        raise ValueError(f"Unknown table in obligation: {table}")
    if column not in schema["entities"][table]["fields"]:
        raise ValueError(f"Unknown field in obligation: {table}.{column}")


def validate_obligations(primitives: list[dict], schema: dict) -> None:
    """Validate all obligation fields exist in schema."""
    for api in primitives:
        for field in api.get("read", []):
            validate_obligation_field(field, schema)
        for field in api.get("write", []):
            validate_obligation_field(field, schema)


def check_obligation_conservation(
    requirement_obligation: dict,
    step_obligations: dict,
    primitives: list[dict]
) -> dict:
    """Check if API primitives satisfy obligation conservation rule.

    Returns:
        {
            "satisfied": bool,
            "requirement_check": {"read": {...}, "write": {...}},
            "step_checks": {step_id: {"read": {...}, "write": {...}}}
        }
    """
    # Aggregate API obligations
    api_read = set()
    api_write = set()
    for api in primitives:
        api_read.update(api.get("read", []))
        api_write.update(api.get("write", []))

    # Check requirement-level conservation
    req_read = set(requirement_obligation.get("read", []))
    req_write = set(requirement_obligation.get("write", []))

    req_check = {
        "read": {
            "required": sorted(req_read),
            "provided": sorted(api_read),
            "missing": sorted(req_read - api_read),
            "extra": sorted(api_read - req_read),
            "satisfied": req_read == api_read
        },
        "write": {
            "required": sorted(req_write),
            "provided": sorted(api_write),
            "missing": sorted(req_write - api_write),
            "extra": sorted(api_write - req_write),
            "satisfied": req_write == api_write
        }
    }

    # Check step-level conservation
    step_checks = {}
    for step_id, step_obl in step_obligations.items():
        step_read = set(step_obl.get("read", []))
        step_write = set(step_obl.get("write", []))

        # For step-level, we only check that step obligations are subset of API obligations
        # (APIs may aggregate multiple steps)
        step_checks[step_id] = {
            "read": {
                "required": sorted(step_read),
                "covered": sorted(step_read & api_read),
                "missing": sorted(step_read - api_read),
                "satisfied": step_read <= api_read
            },
            "write": {
                "required": sorted(step_write),
                "covered": sorted(step_write & api_write),
                "missing": sorted(step_write - api_write),
                "satisfied": step_write <= api_write
            }
        }

    all_satisfied = (
        req_check["read"]["satisfied"] and
        req_check["write"]["satisfied"] and
        all(check["read"]["satisfied"] and check["write"]["satisfied"]
            for check in step_checks.values())
    )

    return {
        "satisfied": all_satisfied,
        "requirement_check": req_check,
        "step_checks": step_checks
    }


class BackendPrimitives:
    """Manager for backend API primitives with obligation tracking."""

    def __init__(self, requirement_id: str, requirement_obligation: dict,
                 step_obligations: dict, schema: dict):
        self.requirement_id = requirement_id
        self.requirement_obligation = requirement_obligation
        self.step_obligations = step_obligations
        self.schema = schema
        self.primitives = {}

    def upsert(self, id: str, signature: str, description: str, read: list, write: list,
               reason: str, input: dict = None, output: dict = None,
               precondition: str = "", postcondition: str = "",
               callers: list = None, callees: list = None) -> dict:
        """Create or update an API primitive."""
        primitive = {
            "id": id,
            "signature": signature,
            "description": description,
            "input": input or {},
            "output": output or {},
            "read": read,
            "write": write,
            "precondition": precondition,
            "postcondition": postcondition,
            "callers": callers or [],
            "callees": callees or [],
            "reason": reason
        }

        # Validate obligation fields
        for field in read:
            validate_obligation_field(field, self.schema)
        for field in write:
            validate_obligation_field(field, self.schema)

        self.primitives[id] = primitive
        return {"saved": id, "signature": signature}

    def read_primitives(self, ids: list = None) -> dict:
        """Read defined primitives."""
        if ids is None:
            return {"primitives": list(self.primitives.values())}
        return {"primitives": [self.primitives[id] for id in ids if id in self.primitives]}

    def remove(self, id: str, reason: str) -> dict:
        """Remove a primitive."""
        if id not in self.primitives or not reason.strip():
            raise ValueError("Supply an existing primitive ID and removal reason")
        del self.primitives[id]
        return {"removed": id}

    def verify_obligations(self) -> dict:
        """Verify obligation conservation and return detailed report."""
        result = check_obligation_conservation(
            self.requirement_obligation,
            self.step_obligations,
            list(self.primitives.values())
        )
        return result

    def tools(self) -> list:
        """Return agent tools for primitive management."""
        def tool(name, description, properties, handler):
            return AgentTool(name, description, {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False
            }, handler)

        STRING = {"type": "string"}
        STRINGS = {"type": "array", "items": STRING}
        OBJECT = {"type": "object"}

        return [
            tool("upsert_api_primitive",
                 "Define or update one backend API primitive with its signature, I/O, obligations and reason.",
                 {
                     "id": {**STRING, "description": "Stable primitive ID"},
                     "signature": {**STRING, "description": "API signature: method and path (e.g., 'GET /api/trains/search')"},
                     "description": {**STRING, "description": "What this API does"},
                     "read": {**STRINGS, "description": "DB fields to read (table.field format)"},
                     "write": {**STRINGS, "description": "DB fields to write (table.field format)"},
                     "reason": {**STRING, "description": "Why this API is needed and how it fulfills obligations"},
                     "input": {**OBJECT, "description": "Request data schema (optional)"},
                     "output": {**OBJECT, "description": "Response data schema (optional)"},
                     "precondition": {**STRING, "description": "Pre-execution conditions (optional)"},
                     "postcondition": {**STRING, "description": "Post-execution conditions (optional)"},
                     "callers": {**STRINGS, "description": "Who calls this API (optional)"},
                     "callees": {**STRINGS, "description": "What this API calls (optional)"}
                 },
                 self.upsert),

            tool("read_api_primitives",
                 "Read defined API primitives. Pass empty list to read all.",
                 {"ids": {**STRINGS, "description": "Primitive IDs to read, or [] for all"}},
                 self.read_primitives),

            tool("remove_api_primitive",
                 "Remove a primitive and record the reason.",
                 {"id": STRING, "reason": STRING},
                 self.remove),

            tool("verify_obligation_conservation",
                 "Verify that defined APIs satisfy obligation conservation rule. Returns detailed report.",
                 {},
                 lambda: self.verify_obligations())
        ]
