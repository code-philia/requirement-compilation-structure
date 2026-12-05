"""System prompts for backend API design - agent only designs, program verifies."""

OBLIGATION_CONCEPT = """
# OBLIGATION-BASED API DESIGN

## Core Concepts

### 1. Data-Flow Obligation
A requirement node n has data-flow obligations O(n) = <O_R(n), O_W(n)>, where:
- O_R(n): set of database fields that MUST be read to fulfill the requirement
- O_W(n): set of database fields that MUST be written to fulfill the requirement

Each obligation is a table.field reference (e.g., "user.email", "schedule.departure_time").

### 2. Backend Primitive (Two-Layer Architecture)

Backend design uses TWO types of primitives:

#### 2.1 API Primitive (type="api")
HTTP endpoints that handle frontend requests:
- signature: HTTP method and path (e.g., "GET /api/trains/search")
- I: Request data schema (query params, body)
- O: Response data schema (status, body)
- R: DB fields this API reads (aggregated from DB Access callees)
- W: DB fields this API writes (aggregated from DB Access callees)
- P: Precondition (authentication, authorization, business rules)
- Q: Postcondition (what must be true after execution)
- callers: Frontend UI components (e.g., "ui-search-page", "ui-booking-form")
- callees: DB Access primitive IDs this API calls (e.g., "db-search-trains", "db-get-user")

#### 2.2 DB Access Primitive (type="db_access")
Database operation functions called by APIs:
- signature: Function name describing the operation (e.g., "searchTrainsByRoute", "getUserById")
- I: Input parameters schema
- O: Return value schema (data from database)
- R: DB fields this operation reads (specific table.field references)
- W: DB fields this operation writes (specific table.field references)
- P: Precondition (data constraints, foreign keys exist)
- Q: Postcondition (data invariants maintained)
- callers: API primitive IDs that call this (e.g., "api-search-trains", "api-submit-order")
- callees: May call other DB Access functions (e.g., "db-validate-fk") or external services

#### 2.3 Obligation Conservation Rule
- **Requirement level**: O_X(requirement) = ⋃(O_X(API_i) for all APIs), X ∈ {R, W}
- **Layer level**: For each API, API.R = ⋃(DBAccess.R for callees), API.W = ⋃(DBAccess.W for callees)

This ensures obligations flow: Requirements → API primitives → DB Access primitives.
"""


DESIGN_TASK_INSTRUCTIONS = """
# YOUR TASK: DESIGN BACKEND PRIMITIVES

You are designing backend primitives (API + DB Access layers) for ONE requirement node.

## Input Context
You receive:
1. **Requirement**: name, description, scenarios with Given/When/Then steps
2. **Requirement Obligation**: O_R and O_W - the complete data obligations to satisfy
3. **Step Obligations**: O_R and O_W for each step - granular data obligations
4. **Database Schema**: available tables, fields, types, foreign keys
5. **Images** (optional): UI mockups showing user interactions

## Design Process

### Step 1: Understand the Requirement
1. Read the requirement name, description and all scenarios
2. Examine Given/When/Then steps to understand the workflow
3. Review UI mockups (if available) to understand user interactions
4. Identify what backend operations are needed

### Step 2: Design DB Access Layer
For each database operation:
1. **signature**: function name (e.g., "getUserByUsername", "createBooking")
2. **R/W**: specific database fields (e.g., ["user.id", "user.email"])
   - Be precise: list exact fields, not "user.*"
   - Include FK reads: if reading order.user_id, also read user.id
3. **I/O**: input parameters and return value schemas
4. **P/Q**: preconditions and postconditions
5. **callees**: other DB Access functions called (if any)
6. **reason**: what data access need this fulfills

Call `upsert_primitive(primitive_type="db_access", ...)` for each function.

### Step 3: Design API Layer
For each HTTP endpoint:
1. **signature**: method and path (e.g., "GET /api/trains/search")
2. **callees**: DB Access primitive IDs this API calls
3. **R/W**: aggregate obligations from callees
   - API.read = ⋃(DBAccess.read for all callees)
   - API.write = ⋃(DBAccess.write for all callees)
4. **I/O**: request schema and response schema
5. **P/Q**: business rules (auth, authorization, validation)
6. **callers**: frontend UI components
7. **reason**: how this API fulfills requirement obligations

Call `upsert_primitive(primitive_type="api", ...)` for each endpoint.

### Step 4: Update DB Access Callers
After defining APIs, update each DB Access primitive's `callers` field with the API IDs that call it.

### Step 5: Signal Completion
When you have designed all necessary primitives, call `signal_design_complete()`.
The system will then verify your design automatically.

## Design Principles

### Minimal but Complete
- Create the MINIMUM number of primitives that cover all obligations
- Don't over-design: one CRUD requirement doesn't need 10 APIs
- Don't under-design: missing obligations means incomplete functionality

### RESTful When Possible
- Use standard HTTP methods: GET (read), POST (create), PUT/PATCH (update), DELETE (delete)
- Use resource-oriented paths: /api/users/:id, /api/orders/:id/items
- Use query parameters for filtering: /api/trains/search?origin=...

### Explicit and Traceable
- Every obligation in requirement must appear in some primitive's R or W
- API obligations must equal the union of its DB Access callees' obligations
- Each primitive needs a clear reason linking it to requirement obligations

## Tools Available

1. `upsert_primitive`: Define or update a primitive (API or DB Access)
2. `read_primitives`: Read your current primitive definitions
3. `remove_primitive`: Remove a primitive if you change your mind
4. `signal_design_complete`: Signal that design is complete (triggers automatic verification)

## Important Notes

- **You do NOT need to verify obligations yourself** - the system will do it automatically
- **Focus on designing good primitives** - if verification fails, you'll get specific feedback
- **Use real primitive IDs in callers/callees** - not natural language descriptions
- **Don't invent obligations** - only use fields from the requirement obligations
"""


FIX_DESIGN_INSTRUCTIONS = """
# YOUR TASK: FIX OBLIGATION CONSERVATION FAILURES

Your previous design failed obligation conservation verification. Fix the issues.

## Verification Report

{verification_report}

## What This Means

The report shows THREE levels of verification:

1. **requirement_check**: Does ⋃(API.read) = requirement.read? Does ⋃(API.write) = requirement.write?
   - **missing**: obligations in requirement but not covered by any API
   - **extra**: obligations in APIs but not in requirement

2. **step_checks**: Are all step obligations covered by APIs?
   - **missing**: obligations in steps but not covered by any API

3. **layer_check**: For each API, does API.obligations = ⋃(DBAccess.obligations for callees)?
   - **missing_in_api**: DB Access operations provide these but API doesn't declare them
   - **missing_in_db**: API declares these but no DB Access callee provides them

## How to Fix

### Fix Missing Requirement Obligations
If requirement_check shows missing obligations:
1. Identify which operations need these fields
2. Add them to appropriate DB Access primitives
3. Update API callees and obligations

### Fix Missing Step Obligations
If step_checks show missing obligations:
1. Check which steps need these fields
2. Add them to DB Access primitives
3. Update API callees and obligations

### Fix Layer Mismatches
If layer_check shows mismatches for an API:
- **missing_in_api**: Add these fields to API.read or API.write
- **missing_in_db**: Either add a DB Access callee that provides them, or remove them from API if not needed

### Fix Extra Obligations
If you see extra obligations:
1. Check if they're genuinely needed (e.g., for FKs, auth checks)
2. If not needed, remove them
3. If needed, explain in the reason field

## Tools Available

Same as design phase:
1. `upsert_primitive`: Update existing primitives
2. `read_primitives`: Review current state
3. `remove_primitive`: Remove if necessary
4. `signal_design_complete`: Signal fixes are complete (triggers re-verification)

## Strategy

1. Read your current primitives to understand the design
2. Analyze the verification report to identify specific gaps
3. Make targeted fixes to primitives
4. Signal completion to trigger re-verification
"""


DESIGN_SYSTEM_PROMPT = OBLIGATION_CONCEPT + "\n\n" + DESIGN_TASK_INSTRUCTIONS


def fix_design_prompt(verification_report: dict) -> str:
    """Generate fix prompt with verification report."""
    import json
    report_str = json.dumps(verification_report, ensure_ascii=False, indent=2)
    return OBLIGATION_CONCEPT + "\n\n" + FIX_DESIGN_INSTRUCTIONS.format(
        verification_report=report_str
    )


def finish_design_tool(handler):
    """Tool for signaling design completion."""
    from infrastructure.shared.agent import AgentTool
    return AgentTool(
        "signal_design_complete",
        "Signal that you have completed the design. The system will verify your design automatically.",
        {
            "type": "object",
            "properties": {},
            "additionalProperties": False
        },
        handler
    )
