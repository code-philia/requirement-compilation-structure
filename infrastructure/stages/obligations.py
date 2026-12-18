"""Shared vocabulary for tasks that construct or consume design obligations."""

DATA_RULES = """
An obligation is a source-backed effect required to satisfy a requirement. Preserve it
when decomposing or reusing a primitive. Database read/write are separate sets of
canonical table.field symbols. Read means existing values needed for lookup, filtering,
joins, authorization, validation, display or derivation. Write means persisted effects
of insert, update or delete. Include both when both occur. Cover possible specified branches.
A generated key is written. Returning it on creation alone adds no read. Reloading
it does. Hard deletion removes all persisted fields, soft deletion changes flags.
Rejection or cancellation has no writes unless specified. UI state, request fields,
test setup and seed rows alone imply no database effect. A reference may require
reading a prior result without repeating the producer's writes. Explicit [] means
reviewed and empty. Missing evidence is unknown. Never invent effects to pass a check.
"""

BACKEND_RULES = DATA_RULES + """
For each direction the union of API effects must cover direct requirement effects, including
all its steps. Keep additional effects justified by other consumers or implementation
needs. Each API's effects must equal the union of its DB access callees. A field
read internally need not be exposed on the wire. Preserve existing consumer contracts.
An API design is a behavior inventory, not only a write inventory. Trace the full
description, every Given/When/Then, source-backed data actions and applicable rules.
Declare an API for each distinct server behavior needed by the user flow, including
initial display, option lookup, search, filter, sort, pagination, detail and refresh
reads when the source requires server data. Empty-write APIs are valid. Local filtering,
presentation, navigation and transient state need no API unless source evidence requires
server-backed behavior. Do not make one API per control or step when an accepted API
already supports the operation. Preserve identity and scope between list, detail, update
and subsequent reads.
Trace server behavior from initial display through action and subsequent reads. Preserve
record identity, ownership, filters and status across producers and consumers. Read-only
operations and distinct outcomes sharing fields still need coverage. Local presentation,
navigation and observations of existing state alone require no server operation.
"""

UI_RULES = DATA_RULES + """
UI user_write means the user enters a value, user_read means the user sees it.
A search input may cause only a DB read. Trigger read/write name UI state variables,
not DB fields. Trigger control obligations are the API IDs called by ordered actions.
Keep input/output paths consistent with the contract. Preserve earlier consumers.
Close each observable flow. For every required step trace the reachable page or state,
the control or mount event, ordered trigger actions, request fields, result/error state
and user-visible outcome. Each user input reaches its relevant trigger and request field.
Each required server result reaches displayed or otherwise observable state. Page entry,
refresh and explicit reload use a read action when source-backed data must be fetched.
Include actions from description and relevant screenshot states when supported by source
evidence. Do not turn a visual hint alone into hidden business logic.
For each in-scope action trace entry, input, event, local or server effect and visible
result. Check the reverse path too by identifying where each displayed value comes from
and how users reach that state. Preserve selected identity and scope across views. Keep
local values local. Express only this phase's part of the flow in its allowed output.
"""

EVIDENCE_RULES = """
Resolve evidence in this order: explicit source requirements and scenarios, canonical
schema constraints and source data values, accepted contracts and pre/postconditions,
inferred obligations, then current implementation. Preserve exact spelling, codes,
units and enum literals across layers. Flag conflicts explicitly rather than copying
a lower-priority mistake. A shared guard or provider may fulfill an inherited effect
once. Preserve the business outcome without duplicating checks at every call site.
"""

BACKEND_RULES += EVIDENCE_RULES + """
Declare direct effects on API and DB access primitives. The host tracks
inherited_obligations separately. Do not redeclare guard-only reads as business
callees. Keep direct reads even when a guard uses the same field.
Cover source actions even when they share field sets. Preserve distinct filters,
ordering, state transitions and negative outcomes in the applicable contracts.
For write APIs compare omitted, null and blank inputs separately with defaults,
server-generated fields, uniqueness scope and rejection behavior. Include source or
explicit assumption for inferred constraints in preconditions. Keep response fields,
error codes and postconditions consistent across existing consumers.
"""
UI_RULES += EVIDENCE_RULES + """
Treat explicit UI component types and `role=...` annotations in requirements or
scenarios as binding contracts. Preserve the named control's accessible role, exact
name, state, and interaction. A visual resemblance or a component library name does
not establish the rendered role. Match screenshots for appearance and layout, using
the written requirement for explicit types and behavior when evidence conflicts.
Apply this contract to the work of the current phase and retain it in repairs.
Distinguish explicit constants, screenshot samples and runtime values. Screenshots
show visible structure, labels, controls and states. They can reveal a likely capability
or missing state, but pixels alone do not establish hidden business rules, persistence,
server behavior or an API contract. Corroborate behavior with requirement prose,
scenarios, source data or accepted contracts. Screenshots guide layout, never freeze
business values from examples. Use supported API bindings and derivations. Report
missing sources instead of inventing values. Match input
constraints to API required fields, defaults and nullability, accounting for values
supplied by the system. Read-only acceptance tests clarify observable behavior.
Record conflicting sources and impact. Never silently change tests or treat running
code as a new business rule.
"""


def field_evidence(schema, *effects):
    """Only expand columns participating in this task. Keep enum values verbatim."""
    fields = {field for effect in effects for mode in ("read", "write")
              for field in (effect or {}).get(mode, [])}
    result = {}
    for field in sorted(fields):
        table, _, name = field.partition(".")
        column = schema.get("entities", {}).get(table, {}).get("fields", {}).get(name, {})
        result[field] = {k: column[k] for k in ("type", "nullable", "description", "constraints",
                                                  "default", "unique", "primary_key", "references", "enum")
                         if k in column and column[k] is not None}
    return result


def schema_context(key, entities):
    """Factor repeated field metadata for prompts only. Missing facts must stay unknown."""
    columns = [column for table in entities.values() for column in table["fields"].values()]
    # Only factor explicit values common enough to offset the legend. Never
    # infer metadata for partial inventories, or factor business defaults.
    candidates = {"nullable": False, "unique": False, "primary_key": False,
                  "references": None, "constraints": []}
    counts = {name: sum(type(col[name]) is type(value) and col[name] == value for col in columns)
              for name, value in candidates.items() if all(name in col for col in columns)}
    defaults = {name: candidates[name] for name, count in counts.items() if count >= 4}
    if sum(counts[name] for name in defaults) < 20:
        return {key: entities}

    def compact(column):
        return {k: v for k, v in column.items()
                if k not in defaults or type(v) is not type(defaults[k]) or v != defaults[k]}

    return {
        "field_metadata_defaults": defaults,
        "schema_encoding": f"Each {key} field inherits field_metadata_defaults unless overridden. "
                           "These describe column metadata only, never default data values.",
        key: {name: {**table, "fields": {field: compact(column) for field, column in table["fields"].items()}}
              for name, table in entities.items()},
    }


def schema_inventory(schema, requirement, primitives=()):
    """Keep the full name/type inventory for discovery and enrich obligation fields."""
    relevant = field_evidence(schema, requirement.get("db_obligation", requirement.get("obligation")),
                              *requirement.get("inherited_obligations", {}).values(),
                              *(p.get("data_obligation") for p in primitives))
    return {name: {"description": table.get("description", ""),
                   **({"unique_constraints": table["unique_constraints"]} if table.get("unique_constraints") else {}),
                   "fields": {
        field: relevant.get(f"{name}.{field}", {k: col[k] for k in ("type", "nullable", "references") if k in col})
        for field, col in table["fields"].items()}} for name, table in schema["entities"].items()}
