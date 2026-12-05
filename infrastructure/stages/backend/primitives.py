"""Backend API Primitive definition and obligation validation."""

import json
from infrastructure.shared.agent import AgentTool

PRIMITIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "Stable primitive ID (e.g., 'api-search-trains' or 'db-get-train')"},
        "primitive_type": {"type": "string", "enum": ["api", "db_access"], "description": "Type: 'api' for HTTP endpoints, 'db_access' for database operations"},
        "signature": {"type": "string", "description": "API signature (method+path) or DB operation name"},
        "description": {"type": "string", "description": "What this primitive does"},
        "input": {"type": "object", "description": "Request/input data schema"},
        "output": {"type": "object", "description": "Response/output data schema"},
        "read": {"type": "array", "items": {"type": "string"}, "description": "DB fields to read (table.field format)"},
        "write": {"type": "array", "items": {"type": "string"}, "description": "DB fields to write (table.field format)"},
        "precondition": {"type": "string", "description": "Conditions that must be true before execution"},
        "postcondition": {"type": "string", "description": "Conditions that must be true after execution"},
        "callers": {"type": "array", "items": {"type": "string"}, "description": "Primitive IDs that call this (e.g., 'ui-login-page', 'api-auth-login')"},
        "callees": {"type": "array", "items": {"type": "string"}, "description": "Primitive IDs this calls (e.g., 'db-get-user', 'api-send-email')"},
        "reason": {"type": "string", "description": "Why this primitive is needed and how it fulfills requirement obligations"}
    },
    "required": ["id", "primitive_type", "signature", "description", "read", "write", "reason"],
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


def verify_layer_obligations(primitives: list[dict]) -> dict:
    """Verify that API obligations equal the union of their DB Access callees' obligations.

    For each API primitive, verify:
    - API.read = ⋃(DBAccess.read for all callees)
    - API.write = ⋃(DBAccess.write for all callees)

    Returns:
        {
            "satisfied": bool,
            "api_checks": {api_id: {"read": {...}, "write": {...}}}
        }
    """
    # Index primitives by ID and type
    primitives_by_id = {p["id"]: p for p in primitives}
    apis = [p for p in primitives if p.get("primitive_type") == "api"]

    api_checks = {}
    all_satisfied = True

    for api in apis:
        api_id = api["id"]
        api_read = set(api.get("read", []))
        api_write = set(api.get("write", []))
        callees = api.get("callees", [])

        # Aggregate obligations from DB Access callees
        db_read = set()
        db_write = set()
        for callee_id in callees:
            callee = primitives_by_id.get(callee_id)
            if callee and callee.get("primitive_type") == "db_access":
                db_read.update(callee.get("read", []))
                db_write.update(callee.get("write", []))

        # Verify API obligations match DB Access obligations
        read_check = {
            "api_obligation": sorted(api_read),
            "db_access_aggregate": sorted(db_read),
            "missing_in_api": sorted(db_read - api_read),
            "missing_in_db": sorted(api_read - db_read),
            "satisfied": api_read == db_read
        }

        write_check = {
            "api_obligation": sorted(api_write),
            "db_access_aggregate": sorted(db_write),
            "missing_in_api": sorted(db_write - api_write),
            "missing_in_db": sorted(api_write - db_write),
            "satisfied": api_write == db_write
        }

        api_checks[api_id] = {
            "read": read_check,
            "write": write_check,
            "callees": callees
        }

        if not (read_check["satisfied"] and write_check["satisfied"]):
            all_satisfied = False

    return {
        "satisfied": all_satisfied,
        "api_checks": api_checks
    }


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
            "step_checks": {step_id: {"read": {...}, "write": {...}}},
            "layer_check": {"satisfied": bool, "api_checks": {...}}
        }
    """
    # Aggregate API-level obligations (only from API primitives)
    api_read = set()
    api_write = set()
    for primitive in primitives:
        if primitive.get("primitive_type") == "api":
            api_read.update(primitive.get("read", []))
            api_write.update(primitive.get("write", []))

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

    # Check layer-wise obligation conservation (API → DB Access)
    layer_check = verify_layer_obligations(primitives)

    all_satisfied = (
        req_check["read"]["satisfied"] and
        req_check["write"]["satisfied"] and
        all(check["read"]["satisfied"] and check["write"]["satisfied"]
            for check in step_checks.values()) and
        layer_check["satisfied"]
    )

    return {
        "satisfied": all_satisfied,
        "requirement_check": req_check,
        "step_checks": step_checks,
        "layer_check": layer_check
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

    def upsert(self, id: str, primitive_type: str, signature: str, description: str,
               read: list, write: list, reason: str, input: dict = None, output: dict = None,
               precondition: str = "", postcondition: str = "",
               callers: list = None, callees: list = None) -> dict:
        """Create or update a primitive (API or DB Access)."""
        if primitive_type not in ("api", "db_access"):
            raise ValueError(f"primitive_type must be 'api' or 'db_access', got: {primitive_type}")

        primitive = {
            "id": id,
            "primitive_type": primitive_type,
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
        return {"saved": id, "type": primitive_type, "signature": signature}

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
            tool("upsert_primitive",
                 "Define or update one backend primitive (API or DB Access) with its type, signature, I/O, obligations and reason.",
                 {
                     "id": {**STRING, "description": "Stable primitive ID (e.g., 'api-search-trains' or 'db-get-train')"},
                     "primitive_type": {**STRING, "description": "Type: 'api' for HTTP endpoints, 'db_access' for database operations"},
                     "signature": {**STRING, "description": "API signature (method+path like 'GET /api/trains') or DB operation name (like 'getUserByUsername')"},
                     "description": {**STRING, "description": "What this primitive does"},
                     "read": {**STRINGS, "description": "DB fields to read (table.field format)"},
                     "write": {**STRINGS, "description": "DB fields to write (table.field format)"},
                     "reason": {**STRING, "description": "Why this primitive is needed and how it fulfills obligations"},
                     "input": {**OBJECT, "description": "Request data schema (optional)"},
                     "output": {**OBJECT, "description": "Response data schema (optional)"},
                     "precondition": {**STRING, "description": "Pre-execution conditions (optional)"},
                     "postcondition": {**STRING, "description": "Post-execution conditions (optional)"},
                     "callers": {**STRINGS, "description": "Primitive IDs that call this (e.g., 'ui-login-page', 'api-auth-login')"},
                     "callees": {**STRINGS, "description": "Primitive IDs this calls (e.g., 'db-get-user', 'api-send-email')"}
                 },
                 self.upsert),

            tool("read_primitives",
                 "Read defined primitives. Pass empty list to read all.",
                 {"ids": {**STRINGS, "description": "Primitive IDs to read, or [] for all"}},
                 self.read_primitives),

            tool("remove_primitive",
                 "Remove a primitive and record the reason.",
                 {"id": STRING, "reason": STRING},
                 self.remove),

            tool("verify_obligation_conservation",
                 "Verify that defined primitives satisfy obligation conservation rule. Returns detailed report.",
                 {},
                 lambda: self.verify_obligations())
        ]
