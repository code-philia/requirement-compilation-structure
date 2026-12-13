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
For each direction the union of API effects must cover the requirement, including
all its steps. Keep additional effects justified by other consumers or implementation
needs. Each API's effects must equal the union of its DB access callees. A field
read internally need not be exposed on the wire. Preserve existing consumer contracts.
"""

UI_RULES = DATA_RULES + """
UI user_write means the user enters a value, user_read means the user sees it.
A search input may cause only a DB read. Trigger read/write name UI state variables,
not DB fields. Trigger control obligations are the API IDs called by ordered actions.
Keep input/output paths consistent with the contract. Preserve earlier consumers.
"""
