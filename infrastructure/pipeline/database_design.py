"""Build the initial database design and refine it against each requirement."""

import hashlib
import json
from pathlib import Path

from infrastructure.shared.agent import AgentTool
from infrastructure.shared.project.git import checkpoint
from infrastructure.stages.database.design_agent import DatabaseDesignAgent, SCHEMA_RULES, schema_issues
from infrastructure.stages.database.obligations.records import check_symbols, normalize_record
from infrastructure.stages.database.insert_ir import InsertIR, RULES as INSERT_RULES, STRING, STRINGS
from infrastructure.stages.requirements.images import input_file, attach_images
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


def er_sources(input_dir):
    """Locate source files without interpreting Mermaid semantics."""
    root = Path(input_dir).resolve()
    conventional = [root / "reference/er/model.mmd", root / "er/model.mmd", root / "model.mmd"]
    paths = [path for path in conventional if path.is_file()]
    if not paths:
        paths = sorted(root.rglob("*.mmd"))
    if not paths:
        raise ValueError("Database design needs er/model.mmd or reference/er/model.mmd")
    return {path.relative_to(root).as_posix(): input_file(root, path.relative_to(root).as_posix()).read_text(encoding="utf-8-sig")
        for path in paths}


def source_fingerprint(sources):
    return hashlib.sha256(json.dumps(sources, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


AUTHORIZATION_FIELDS = {
    "required": {"type": "boolean", "description": "Whether this requirement needs authentication, authorization or scoped ownership checks."},
    "subject_mapping": {**STRING, "description": "Trusted session subject/account and organization membership resolution, with canonical tables/fields and relationships. Never trust client-supplied identity."},
    "role_mapping": {**STRING, "description": "How source role IDs map to persisted role IDs/memberships, including any source-defined inheritance or administrator semantics."},
    "resource_action_mapping": {**STRING, "description": "Source resource/action IDs for ALL described actions and their runtime keys, including list/read, create, update, delete and workflow actions when required."},
    "scope_mapping": {**STRING, "description": "Meaning and enforcement of each applicable scope: owner/unit/descendants/assignee/all, source precedence and allow/deny/default behavior. Name canonical predicate fields and hierarchy dependencies."},
    "policy_resolution": {**STRING, "description": "Single authoritative runtime policy source and resolution algorithm. State whether source policies are seeded into existing canonical tables or loaded as immutable policy evidence, and how roles/resources/actions/effects are joined. Do not rely on an uninitialized parallel policy table."},
    "enforcement_entry": {**STRING, "description": "Shared authorization module/function to reuse or implement, with concrete backend file hint, trusted inputs and decision/scope output. Reuse the SAME entry for requirements sharing one policy model; a planned location is not proof of implemented code."},
    "policy_refs": {**STRINGS, "description": "Applicable policy.csv rows (p, role, resource, action, scope, effect) and other precise source references. Preserve source IDs/effects; explain explicit normalization in the mappings."},
    "startup_rows": {**STRINGS, "description": "Existing insertion-IR IDs establishing roles, memberships, policy grants and organization hierarchy required by this resolver. Empty only when no persisted startup prerequisite is needed, explained in policy_resolution."},
}

WORKFLOW_FIELDS = {
    "processes": {"type": "array", "items": {"type": "object", "properties": {
        "id": {**STRING, "description": "Stable source process ID, shared across requirements."},
        "source_refs": STRINGS,
        "persistence": {**STRINGS, "description": "Canonical table.field mappings for instance, active tasks/branches, participant snapshots, decisions and version/idempotency; explain reused business tables."},
        "nodes": {**STRINGS, "description": "Per node: stable ID, kind, participants resolver, all/any approval rule, rejection and empty-participant behavior. Do not infer approval from a status label."},
        "edges": {**STRINGS, "description": "Per edge: ID, source/target IDs, condition and priority/default; per parallel split: matching join and activated-branch completion rule."},
        "enforcement_entry": {**STRING, "description": "Shared backend module/function planned location, trusted inputs, result, atomic state/side-effect updates and retry/concurrency semantics; not proof of implementation."},
        "startup_rows": {**STRINGS, "description": "Insertion IR IDs for required participants, memberships, definitions and initial instances, if any."},
        "decision": {**STRING, "description": "Initial/terminal states, this requirement's actions and persistence decisions; explicit assumptions where source is incomplete."},
    }, "required": ["id", "source_refs", "persistence", "nodes", "edges", "enforcement_entry", "startup_rows", "decision"], "additionalProperties": False}},
}

REVIEW_FIELDS = {
    "requirement_id": {**STRING, "description": "Exact requirement ID."},
    "entities": {**STRINGS, "description": "Canonical tables supporting this requirement, including startup-only tables when relevant."},
    "rows": {**STRINGS, "description": "IR row IDs satisfying startup prerequisites."},
    "uses_request_session": {"type": "boolean", "description": "True if any action uses the shared request session guard, including session restore or logout. False for login-only, anonymous or UI-only behavior."},
    "read": {**STRINGS, "description": "Canonical reads for handlers and their actual callees: include login, authorization, and business reads. The compiler separately adds the shared request guard reads."},
    "write": {**STRINGS, "description": "All table.field symbols the production backend inserts, updates or deletes for this requirement, including through other modules."},
    "reason": {**STRING, "description": "Feature-level design. State what is persisted (and where), computed, externally supplied, or kept only in UI state, plus how startup prerequisites are met."},
    "assumptions": {**STRINGS, "description": "Values or relationships inferred from evidence. Empty when directly supported."},
    "data_actions": {**STRINGS, "description": "Concise business actions affecting persisted data, startup state or authorization, with requirement/step reference. Exclude navigation, layout and other UI-only actions."},
    "business_prerequisites": {**STRINGS, "description": "Short action -> eligible data and scope -> startup IR IDs or source-backed producer action. Include required selectors and positive paths across modules. Keep unsupported assumptions explicit."},
    "authorization": {"type": "object", "properties": AUTHORIZATION_FIELDS,
        "required": list(AUTHORIZATION_FIELDS), "additionalProperties": False,
        "description": "Executable authorization handoff, not just field effects. For a public requirement use required=false, empty mappings/references/rows and explain why in policy_resolution."},
    "workflow": {"type": "object", "properties": WORKFLOW_FIELDS,
        "required": list(WORKFLOW_FIELDS), "additionalProperties": False,
        "description": "Optional workflow design handoff. Empty processes only after review finds no workflow; absent means legacy/unreviewed, never proof of no workflow."},
}


def validate_review(schema, rid, review):
    if not {"read", "write"} <= review.keys():
        raise ValueError(f"{rid}: missing database design obligation; rerun build_database")
    obligation = normalize_record(review)
    try:
        check_symbols([obligation], schema)
    except ValueError as error:
        raise ValueError(f"{rid}: {error}") from error
    tables = {symbol.split(".", 1)[0] for mode in ("read", "write") for symbol in obligation[mode]}
    if tables - set(review["entities"]) or set(review["entities"]) - schema["entities"].keys():
        raise ValueError(f"{rid}: entities must include the obligation tables and use canonical names")
    if not review["reason"].strip():
        raise ValueError(f"{rid}: describe the persistence and derivation decisions")
    return obligation


def save_review(inserts, requirement_id, **review):
    previous = inserts.document["requirement_reviews"].get(requirement_id, {})
    review.setdefault("data_actions", previous.get("data_actions", []))
    review.setdefault("business_prerequisites", previous.get("business_prerequisites", []))
    if "workflow" not in review and "workflow" in previous:
        review["workflow"] = previous["workflow"]
    review["rows"] = list(dict.fromkeys([*review["rows"], *review.get("authorization", {}).get("startup_rows", [])]))
    workflow_rows = [row for process in review.get("workflow", {}).get("processes", []) for row in process.get("startup_rows", [])]
    review["rows"] = list(dict.fromkeys([*review["rows"], *workflow_rows]))
    missing = set(review["rows"]) - inserts.document["rows"].keys()
    if missing:
        raise ValueError(f"{requirement_id}: unknown startup IR row IDs {sorted(missing)}")
    obligation = validate_review(inserts.schema, requirement_id, review)
    inserts.document["requirement_reviews"][requirement_id] = {**review, **obligation}
    inserts.save()


def set_request_session_reads(schema, read):
    effects = normalize_record({"read": read, "write": []})
    check_symbols([effects], schema)
    schema["request_session_read"] = effects["read"]


def sync_requirement_support(schema, inserts):
    if "request_session_read" in schema:
        set_request_session_reads(schema, schema["request_session_read"])
    support = {}
    for rid, review in inserts.document["requirement_reviews"].items():
        obligation = validate_review(schema, rid, review)
        session_reads = schema.get("request_session_read", []) if review.get("uses_request_session") else []
        entities = sorted(set(review["entities"]) | {symbol.split(".", 1)[0] for symbol in session_reads})
        obligation["read"] = sorted(set(obligation["read"]) | set(session_reads))
        support[rid] = {"entities": entities, "reason": review["reason"],
            "startup_rows": review["rows"], "obligation": obligation,
            "authorization": review.get("authorization", {}),
            "data_actions": review.get("data_actions", [])}
        if review.get("business_prerequisites"):
            support[rid]["business_prerequisites"] = review["business_prerequisites"]
        if "workflow" in review:
            support[rid]["workflow"] = review["workflow"]
        if "uses_request_session" in review:
            support[rid]["uses_request_session"] = review["uses_request_session"]
    schema["requirement_support"] = support


class DatabasePlanAgent(DatabaseDesignAgent):
    """One shared design context, with an explicit sequential review cursor."""

    def __init__(self, schema, sources, inserts, nodes, tests, visuals, authorization_by_requirement=None, workflow_by_requirement=None, stored=None, **options):
        super().__init__(schema, sources, **options)
        self.inserts, self.nodes, self.tests, self.visuals = inserts, nodes, tests, visuals
        self.stored = stored or {}
        self.authorization_by_requirement = authorization_by_requirement or {}
        self.workflow_by_requirement = workflow_by_requirement or {}
        self.cursor = 0
        self.initialized = False
        self.completion_tool_name = "finish_initial_plan"

    def build_system_prompt(self):
        return SCHEMA_RULES + INSERT_RULES + """
First build an initial schema and insertion IR from ER and root data. Call
finish_initial_plan, then use the returned current requirement, including its
matching external specs. For each requirement, review missing durable state
and test prerequisites separately.
Record data_actions from the current requirement's text, scenarios and cited evidence:
which actions actually read/write persistent data, depend on initial data or enforce
authorization. Include behavior described inside a broad requirement even if it is
named alongside menus or described mostly through screenshots. Distinguish a visible
control from reliable evidence of its persistence or permission semantics. Leave
menu/page/action ownership, URLs and rendering to backend preparation and frontend.
Keep data actions and their effects tied to the reviewed requirement. Parent nodes
can retain evidence, but source-backed persistent behavior needed by a leaf must
be represented in the actual leaf review; do not assume reviewing the parent is enough.
Determine what must survive requests/reloads
and what can be derived, externally supplied, or kept in UI state. Record those
choices in reason so backend and frontend follow the same design. Repair the schema
and IR as needed. Declare the complete production backend read/write obligation for
this requirement as exact table.field symbols, including credential checks, authorization,
FK lookups, predicates, joins, uniqueness checks and effects of shared modules.
For each required selector or stateful action, follow the positive path from a fresh
installation. Record business_prerequisites: which eligible rows/values are needed
(active state, authorized scope and relationship filters) and their source-backed
startup IR rows or earlier user action that creates them. List actual startup row IDs
in rows. Check consistency across related data, such as history and current balances
when both are persisted. Distinguish source dictionaries/defaults from business data
earned through earlier actions. A table existing or containing an ineligible row does
not satisfy a required choice. Keep valid business rejection rules. Never seed an
operation's expected outcome. After visiting all leaves, revisit a consumer review if
a later producer changes its prerequisites. For uncertain facts record assumptions
and use a source-backed preparation path where available.
At finish_initial_plan record request_session_read ONCE: exact canonical fields read by
the shared per-request session guard (including session predicates, account validity,
returned principal and CSRF state). Use [] when it reads no database. Follow the template's
request_session_read reference when using its unmodified storage/projection, or map to
the planned canonical schema. Keep login credential verification and session creation,
business role/organization policy and feature data OUT of this shared baseline.
For each review set uses_request_session when any action invokes the shared guard.
The compiler unions the same baseline into every such leaf's obligation; do not infer
a separate projection for each leaf. Keep any independent handler reads in read even
if they overlap the baseline. Login-only/API-public/UI-only actions do not inherit it.
AUTHORIZATION HANDOFF
Read the current authorization_evidence and the initial authorization catalog/model,
policy.csv policies and hierarchy. Source p rows express role, resource, action, scope
and effect; they are required behavior, not optional examples. For every protected
requirement record authorization: trusted subject/session and membership resolution,
source-to-runtime role/resource/action mapping, scope predicates/hierarchy, policy
resolution, one shared enforcement_entry, precise policy_refs and startup_rows IR IDs.
Cover every action in this requirement's description.text and scenarios, not only CRUD
names or tested actions. Resolve policy/prose scope differences explicitly using source
evidence. Preserve source deny/default and administrator semantics; never grant roles
merely to make a scenario pass. All requirements sharing a policy model must reuse the
same authoritative resolver and key mappings, rather than inventing a second table or
local role-name guard. Choose its concrete module/function hint once and reuse it.
If the resolver queries persisted policies, create the actual grants, roles, memberships
and hierarchy IR rows now, with consistent keys and FKs. Do not mark an existing source
grant as 'configure later'. If the resolver reads immutable source policy instead,
specify exactly how that evidence reaches runtime; no fallback to an empty policy table.
Include action-specific scope/policy reads in the review. A shared policy entry may
branch by action/scope: charge hierarchy reads only where those reads actually run.
Exclude startup writes. List supporting IR IDs in authorization.startup_rows and rows.
For public requirements explicitly record required=false with empty mappings/refs/rows.
Parent context identifies the containing module. Review ALL actions in the current
node's own text and scenarios; never assume an action belongs to a parent or sibling
just because its name resembles another module. Pure UI actions need no DB effects.
List fields actually changed by inserts/updates; for deletes include fields removed
by the operation (including required cascades). Keep SELECT projections narrow;
include fields needed for the result and all supporting reads. Exclude startup,
test setup and test-only observations. Return [] for a mode with no database effects.
Backend API/module effects must match exactly; never use a bare table or wildcard.
Use read_requirement_visuals if the current test needs more concrete data evidence.
Call record_database_review once per requirement even when no change is needed.
It returns the next requirement. After traversal you may revise an earlier review by ID.
Do not simulate a traversal in a single summary.
WORKFLOW HANDOFF
For workflow requirements record workflow.processes, reusing the same process IDs,
persistence model and shared enforcement_entry across leaves. Review the source BPMN,
text, scenarios and tests together. Default to forward linear execution; conditional
(exclusive choice with priority/default) and parallel (fork/join of activated branches)
are separate node kinds and may coexist. Approval all/any is PER TASK, not per process.
Record participant resolution from trusted identity/membership and snapshot participants
on activation; one decision per participant/task. All means all eligible participants
approve; any means one approves. Specify rejection and zero-participant behavior
separately, never silently bypass approval. Preserve source-specific behavior and record
assumptions rather than silently converting unsupported constructs.
Allocate all necessary durable instances, tasks, decisions, join progress and concurrency
fields now, with exact obligation reads/writes and required insertion IR rows. Reuse
business tables when sufficient. Cover atomic side effects, idempotency and restart.
The backend cannot add schema or startup data. Read earlier reviews before choosing a
second representation for a shared process. No workflow requirement: processes may be
empty; absent workflow on old reviews is unknown, not a negative assertion.
Resolve data gaps while reviewing the requirement. If a test expects a pre-existing
record, add or update its IR row and required related rows now, filling unobserved
values with the smallest consistent assumptions. Record those assumptions with the
review and cite the test and related schema/requirement as evidence. A test that
creates its own records needs no startup row for those records. Never write SQL during
design. Once traversal finishes, call finish_database_plan.
"""

    def build_tools(self):
        tools = [tool for tool in super().build_tools() if tool.name != "finish_schema"]
        empty = {"type": "object", "properties": {}, "additionalProperties": False}
        return [*tools, *self.inserts.tools(),
            AgentTool("read_requirement_visuals", "Read screenshot evidence for one requirement when needed to resolve specific prerequisites. The compressed screenshots arrive as images in the next message.",
                {"type": "object", "properties": {"requirement_id": STRING}, "required": ["requirement_id"],
                    "additionalProperties": False}, self.read_visuals),
            AgentTool("finish_initial_plan", "Record the shared per-request session reads and start the requirement traversal.",
                {"type": "object", "properties": {"request_session_read": STRINGS},
                    "required": ["request_session_read"], "additionalProperties": False}, self.finish_initial_plan),
            AgentTool("record_database_review", "Record the current requirement decision and advance to the next node.",
                {"type": "object", "properties": REVIEW_FIELDS, "required": [key for key in REVIEW_FIELDS if key not in {"workflow", "business_prerequisites"}], "additionalProperties": False},
                self.record_review),
            AgentTool("finish_database_plan", "Validate both designs after every requirement has been reviewed.",
                {"type": "object", "properties": {"summary": STRING}, "required": ["summary"], "additionalProperties": False},
                self.finish_database_plan)]

    def read_visuals(self, requirement_id):
        if not self.initialized:
            raise ValueError("Finish the initial plan before reading requirement-specific visual evidence")
        evidence = self.visuals.get(requirement_id, {})
        self.pending_images.extend(attach_images(self.stored, [{"reference": ref} for ref in evidence]))
        return {"visual_evidence": evidence}

    def current_requirement(self):
        if self.cursor == len(self.nodes):
            return {"next_action": "Call finish_database_plan"}
        node = self.nodes[self.cursor]
        return {"position": self.cursor + 1, "total": len(self.nodes), "requirement": node,
            "authorization_evidence": self.authorization_by_requirement.get(node["id"], {}),
            "workflow_evidence": self.workflow_by_requirement.get(node["id"], {}),
            "source_tests": self.tests.get(node["id"], [])}

    def finish_initial_plan(self, request_session_read):
        if not self.initialized:
            self.ensure_complete()
            self.inserts.validate()
            set_request_session_reads(self.schema, request_session_read)
            self.persist()
            self.initialized = True
            self.completion_tool_name = "record_database_review"
        return self.current_requirement()

    def record_review(self, requirement_id, **review):
        revising = self.cursor == len(self.nodes) and requirement_id in self.inserts.document["requirement_reviews"]
        current = self.cursor < len(self.nodes) and self.nodes[self.cursor]["id"] == requirement_id
        if self.completed is not None or not self.initialized or not (current or revising):
            raise ValueError("Review the current cursor requirement after finishing the initial plan")
        save_review(self.inserts, requirement_id, **review)
        if not revising:
            self.cursor += 1
        if self.cursor == len(self.nodes):
            self.completion_tool_name = "finish_database_plan"
        return self.current_requirement()

    def finish_database_plan(self, summary):
        if not self.initialized or self.cursor != len(self.nodes):
            return self.current_requirement()
        self.ensure_complete()
        self.inserts.validate()
        sync_requirement_support(self.schema, self.inserts)
        self.persist()
        self.completed = {"summary": summary}
        return {"status": "COMPLETE", "reviewed": self.cursor}


def build_er_schema(input_dir, arc_dir, pause=False, max_turns=40):
    sources = er_sources(input_dir)
    raw = read_artifact(arc_dir, "requirements.json")
    from infrastructure.shared.project.authentication import contract
    from infrastructure.stages.backend.evidence import compile_evidence, scoped_evidence
    from infrastructure.stages.frontend.source_tests import ROOT, SourceTests

    nodes = []
    def visit(node, parent=None):
        nodes.append({key: value for key, value in node.items()
            if key != "children" and not (key == "data" and isinstance(value, list))} | {"parent": parent})
        for child in node.get("children", []) or []:
            visit(child, node["id"])
    visit(raw)

    source_tests = SourceTests(input_dir, arc_dir.parent, [node["id"] for node in nodes])
    tests = {}
    for rid, paths in source_tests.bindings.items():
        if paths:
            tests[rid] = [
                {"path": relative, "content": input_file(input_dir, relative).read_text(encoding="utf-8-sig")}
                for relative in ("tests/" + path.removeprefix(ROOT + "/") for path in paths)]
    visual_path = arc_dir / "compressed_images.json"
    stored = read_artifact(arc_dir, visual_path.name) if visual_path.is_file() else {}
    analyzed = {ref: {key: value for key, value in item.items() if key != "data"} for ref, item in stored.items() if isinstance(item, dict)}
    visuals = {}
    for node in nodes:
        description = node.get("description", {})
        if isinstance(description, dict):
            refs = [item.get("reference") for item in description.get("ui", []) if isinstance(item, dict)]
            visuals[node["id"]] = {ref: analyzed[ref] for ref in refs if ref in analyzed}
    evidence = compile_evidence(raw, input_dir)
    design_input = {"template_auth": contract(arc_dir.parent), "source_data": raw.get("data", []),
        "authorization": evidence.get("authorization", {}), "processes": evidence.get("processes", {})}
    signature = source_fingerprint({"version": "schema_insert_ir_v9_business_prerequisites", "evidence": design_input,
        "requirements": nodes, "test_files": source_tests.files, "er": sources, "visuals": visuals})
    save_json(arc_dir / "backend_evidence.json", evidence)
    schema_path, ir_path = arc_dir / "db_schema.json", arc_dir / "db_insert_ir.json"
    if schema_path.is_file() and ir_path.is_file():
        previous = read_artifact(arc_dir, schema_path.name)
        design = previous.get("er_design", {})
        if design.get("startup_sha256") == signature and design.get("status") == "GREEN" and not schema_issues(previous):
            saved = InsertIR(arc_dir, previous, raw, read_artifact(arc_dir, ir_path.name))
            if set(saved.document["requirement_reviews"]) == {node["id"] for node in nodes}:
                saved.validate()
                sync_requirement_support(previous, saved)
                save_json(arc_dir / "db_requirement_support.json", previous["requirement_support"])
                return previous

    schema = {"entities": {}, "requirements": {}, "decisions": [],
        "er_design": {"mode": "agent", "identity_model": "source_driven",
            "source_sha256": source_fingerprint(sources), "sources": list(sources),
            "startup_sha256": signature, "status": "BUILDING"}}
    save_json(schema_path, schema)
    inserts = InsertIR(arc_dir, schema, raw)
    inserts.save()
    DemoConsole(pause).show("Database | Schema and insertion IR", f"Review {len(nodes)} requirement nodes before generating SQL.")
    authorization_by_requirement = {}
    workflow_by_requirement = {}
    for node in nodes:
        scoped = scoped_evidence(evidence, node["id"])
        workflow_by_requirement[node["id"]] = scoped.get("processes", {})
        authorization = scoped.get("authorization", {})
        authorization_by_requirement[node["id"]] = {
            key: authorization[key] for key in ("policies", "hierarchy") if key in authorization}
    agent = DatabasePlanAgent(schema, sources, inserts, nodes, tests, visuals,
        authorization_by_requirement=authorization_by_requirement, workflow_by_requirement=workflow_by_requirement,
        stored=stored, persist=lambda: save_json(schema_path, schema))
    result = agent.run({"task": "Build initial schema and insertion IR, then review each requirement's data actions.", **design_input},
        max_turns=max_turns + 5 * len(nodes))
    save_json(arc_dir / "db_requirement_support.json", schema["requirement_support"])
    schema["er_design"].update(status="GREEN", summary=result["summary"])
    save_json(schema_path, schema)
    checkpoint(arc_dir.parent, task="Database design", action="Publish schema and reviewed insertion IR", status="GREEN",
        details={"entities": list(schema["entities"]), "reviewed": len(nodes), "insert_rows": len(inserts.document["rows"])})
    return schema
