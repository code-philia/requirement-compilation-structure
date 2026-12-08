"""Build the initial database design and refine it against each requirement."""

import hashlib
import json
from pathlib import Path

from infrastructure.shared.agent import AgentTool
from infrastructure.shared.debugging_integration import get_debug_session
from infrastructure.stages.database.design_agent import DatabaseDesignAgent, SCHEMA_RULES, schema_issues
from infrastructure.stages.database.fixed_auth import FIXED_AUTH_ENTITIES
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


def collect_requirement_nodes(raw):
    """Flatten requirement tree into list of nodes."""
    nodes = []
    def visit(node, parent=None):
        nodes.append({key: value for key, value in node.items()
            if key != "children" and not (key == "data" and isinstance(value, list))} | {"parent": parent})
        for child in node.get("children", []) or []:
            visit(child, node["id"])
    visit(raw)
    return nodes


def identify_top_modules(raw):
    """Get top-level modules (ROOT's direct children)."""
    return raw.get("children", [])


def collect_module_descendants(module):
    """Collect module and all its descendants as flat list."""
    result = [module]
    for child in module.get("children", []):
        result.extend(collect_module_descendants(child))
    return result


class BaselineSchemaAgent(DatabaseDesignAgent):
    """Build baseline schema from ER sources and fixed auth."""

    def __init__(self, schema, sources, root_data, inserts, **options):
        super().__init__(schema, sources, mode="er", **options)
        self.root_data = root_data
        self.inserts = inserts

    def build_system_prompt(self):
        return SCHEMA_RULES + INSERT_RULES + """
BASELINE SCHEMA CONSTRUCTION

Convert ALL entities from ER sources to schema. Create insertion IR for root SEED data.

Steps:
1. Convert every entity in ER sources using upsert_entity
2. Map user_ref fields to user.id FK references
3. Add created_at, updated_at to all entities
4. For each root SEED data entry, create insertion IR row using upsert_row
5. Call finish_schema when complete

Fixed auth entities (user, user_role, user_session) are injected automatically.
Root SEED data MUST be mapped to insertion IR - this is critical for validation.
"""

    def build_user_prompt(self, input):
        prompt = super().build_user_prompt(input)
        prompt["fixed_auth_entities"] = list(FIXED_AUTH_ENTITIES.keys())
        prompt["root_seed_data"] = self.root_data
        return prompt

    def build_tools(self):
        base_tools = super().build_tools()
        return [*base_tools, *self.inserts.tools()]


def build_baseline_schema(sources, root_data, raw, arc_dir):
    """Build baseline schema from ER and inject fixed auth."""
    schema = {
        "entities": {},
        "requirements": {},
        "decisions": [],
        "er_design": {
            "mode": "three_phase",
            "phase": "baseline",
            "source_sha256": source_fingerprint(sources),
            "sources": list(sources)
        }
    }

    # Inject fixed auth entities
    for name, entity in FIXED_AUTH_ENTITIES.items():
        schema["entities"][name] = entity

    # Create InsertIR for root data
    inserts = InsertIR(arc_dir, schema, raw)

    agent = BaselineSchemaAgent(
        schema=schema,
        sources=sources,
        root_data=root_data,
        inserts=inserts,
        persist=lambda: (save_json(arc_dir / "db_schema.json", schema), inserts.save())
    )

    result = agent.run({
        "task": "Convert all ER entities to schema, create insertion IR for root SEED data"
    }, max_turns=30)

    if schema_issues(schema):
        raise ValueError(f"Baseline schema has issues: {schema_issues(schema)}")

    inserts.validate()
    schema["er_design"]["baseline_summary"] = result.get("summary", "")
    return schema, inserts


class SchemaRefinementAgent(DatabaseDesignAgent):
    """Refine schema based on a batch of requirements (one module)."""

    def __init__(self, schema, sources, batch_nodes, visuals, tests, stored, **options):
        super().__init__(schema, sources, mode="er", **options)
        self.batch_nodes = batch_nodes
        self.visuals = visuals
        self.tests = tests
        self.stored = stored
        self.pending_images = []

    def build_system_prompt(self):
        return SCHEMA_RULES + f"""
SCHEMA REFINEMENT - MODULE BATCH

Reviewing {len(self.batch_nodes)} requirements from one module to refine schema.

Analyze:
1. Requirements descriptions and scenarios
2. ER references in requirements
3. Test expectations
4. Current schema coverage

Identify gaps:
- Missing entities (new business concepts)
- Missing fields in existing entities
- Missing relationships/FKs
- Missing constraints

ONLY add what is clearly needed by these requirements.
Do NOT remove existing entities/fields.
Call finish_schema when done reviewing this batch.
"""

    def build_user_prompt(self, input):
        prompt = super().build_user_prompt(input)
        prompt["batch_requirements"] = [
            {
                "id": n["id"],
                "name": n.get("name"),
                "type": n.get("type"),
                "description": n.get("description", {}),
                "scenarios": n.get("scenarios", [])
            }
            for n in self.batch_nodes
        ]
        return prompt

    def build_tools(self):
        base_tools = [t for t in super().build_tools() if t.name in ("retrieve_entity", "upsert_entity", "finish_schema")]

        return [
            *base_tools,
            AgentTool(
                "read_requirement_visuals",
                "Read screenshot evidence for specific requirement",
                {"type": "object", "properties": {"requirement_id": STRING},
                 "required": ["requirement_id"], "additionalProperties": False},
                self.read_visuals
            )
        ]

    def read_visuals(self, requirement_id):
        evidence = self.visuals.get(requirement_id, {})
        self.pending_images.extend(attach_images(self.stored, [{"reference": ref} for ref in evidence]))
        return {"visual_evidence": evidence}


def refine_schema_by_modules(schema, sources, raw, visuals, tests, stored, arc_dir):
    """Refine schema by processing each top-level module."""
    modules = identify_top_modules(raw)

    console = DemoConsole(False)
    console.show("Schema Refinement", f"Processing {len(modules)} top-level modules")

    for idx, module in enumerate(modules, 1):
        module_name = module.get("name", module["id"])
        batch_nodes = collect_module_descendants(module)

        console.show(f"Module {idx}/{len(modules)}: {module_name}",
                    f"Reviewing {len(batch_nodes)} requirements")

        agent = SchemaRefinementAgent(
            schema=schema,
            sources=sources,
            batch_nodes=batch_nodes,
            visuals=visuals,
            tests=tests,
            stored=stored,
            persist=lambda: save_json(arc_dir / "db_schema.json", schema)
        )

        agent.run({
            "task": f"Review module '{module_name}' requirements and refine schema if needed"
        }, max_turns=10 + len(batch_nodes))

    schema["er_design"]["phase"] = "refined"
    return schema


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


class ObligationRecordingAgent(DatabaseDesignAgent):
    """Record obligations for a batch of requirements with locked schema."""

    def __init__(self, schema, sources, batch_nodes, visuals, tests, stored, inserts,
                 authorization_by_requirement, workflow_by_requirement, **options):
        super().__init__(schema, sources, mode="obligation", **options)
        self.batch_nodes = batch_nodes
        self.visuals = visuals
        self.tests = tests
        self.stored = stored
        self.inserts = inserts
        self.authorization_by_requirement = authorization_by_requirement
        self.workflow_by_requirement = workflow_by_requirement
        self.pending_images = []
        self.cursor = 0

    def build_system_prompt(self):
        return SCHEMA_RULES + INSERT_RULES + f"""
OBLIGATION RECORDING - SCHEMA LOCKED

Schema is LOCKED. Record read/write obligations for {len(self.batch_nodes)} requirements.

For each requirement:
1. Analyze description, scenarios, tests
2. Identify table.field symbols READ (existing values needed)
3. Identify table.field symbols WRITTEN (created/updated/deleted)
4. Record authorization if applicable
5. Record workflow if applicable
6. Identify required startup data rows

Use ONLY existing schema entities: {list(self.schema['entities'].keys())}

If requirement needs data not in schema, record in assumptions.
Call record_database_review for each requirement.
After all requirements, call finish_batch_obligations.
"""

    def build_user_prompt(self, input):
        prompt = super().build_user_prompt(input)
        if self.cursor < len(self.batch_nodes):
            node = self.batch_nodes[self.cursor]
            prompt["current_requirement"] = {
                "id": node["id"],
                "name": node.get("name"),
                "description": node.get("description", {}),
                "scenarios": node.get("scenarios", []),
                "authorization_evidence": self.authorization_by_requirement.get(node["id"], {}),
                "workflow_evidence": self.workflow_by_requirement.get(node["id"], {}),
                "source_tests": self.tests.get(node["id"], [])
            }
            prompt["progress"] = f"{self.cursor + 1}/{len(self.batch_nodes)}"
        return prompt

    def build_tools(self):
        return [
            AgentTool(
                "retrieve_entity",
                "Get entity definition from locked schema",
                {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "string"}}},
                 "required": ["names"], "additionalProperties": False},
                self.retrieve_entity
            ),
            AgentTool(
                "read_requirement_visuals",
                "Read screenshots for specific requirement",
                {"type": "object", "properties": {"requirement_id": STRING},
                 "required": ["requirement_id"], "additionalProperties": False},
                self.read_visuals
            ),
            *self.inserts.tools(),
            AgentTool(
                "record_database_review",
                "Record obligation for current requirement",
                {"type": "object", "properties": REVIEW_FIELDS,
                 "required": ["requirement_id", "entities", "read", "write", "rows", "reason"],
                 "additionalProperties": False},
                self.record_review
            ),
            AgentTool(
                "finish_batch_obligations",
                "Complete obligation recording for this batch",
                {"type": "object", "properties": {"summary": STRING},
                 "required": ["summary"], "additionalProperties": False},
                self.finish_batch
            )
        ]

    def read_visuals(self, requirement_id):
        evidence = self.visuals.get(requirement_id, {})
        self.pending_images.extend(attach_images(self.stored, [{"reference": ref} for ref in evidence]))
        return {"visual_evidence": evidence}

    def record_review(self, requirement_id, **review):
        if self.cursor >= len(self.batch_nodes):
            raise ValueError("All requirements in batch already recorded")
        current = self.batch_nodes[self.cursor]
        if current["id"] != requirement_id:
            raise ValueError(f"Expected {current['id']}, got {requirement_id}")

        save_review(self.inserts, requirement_id, **review)
        self.cursor += 1

        if self.cursor < len(self.batch_nodes):
            return {"recorded": requirement_id, "next": self.batch_nodes[self.cursor]["id"]}
        else:
            return {"recorded": requirement_id, "next": "call finish_batch_obligations"}

    def finish_batch(self, summary):
        if self.cursor != len(self.batch_nodes):
            raise ValueError(f"Only recorded {self.cursor}/{len(self.batch_nodes)}")
        self.completed = {"summary": summary, "recorded": self.cursor}
        return self.completed


def record_obligations_by_modules(schema, raw, visuals, tests, stored, inserts,
                                  authorization_by_requirement, workflow_by_requirement, arc_dir):
    """Record obligations for all requirements, organized by module."""
    modules = identify_top_modules(raw)

    console = DemoConsole(False)
    console.show("Obligation Recording", f"Processing {len(modules)} modules")

    # Set request_session_read once before recording obligations
    # Use template default: user session reads user.id, user.username, user_role fields
    if "request_session_read" not in schema:
        set_request_session_reads(schema, [
            "user.id", "user.username", "user.is_active",
            "user_role.role", "user_role.unit"
        ])

    for idx, module in enumerate(modules, 1):
        module_name = module.get("name", module["id"])
        all_nodes = collect_module_descendants(module)
        # Only process ATOMIC requirements
        atomic_nodes = [n for n in all_nodes if n.get("type") == "ATOMIC"]

        if not atomic_nodes:
            continue

        console.show(f"Module {idx}/{len(modules)}: {module_name}",
                    f"Recording {len(atomic_nodes)} atomic requirements")

        agent = ObligationRecordingAgent(
            schema=schema,
            sources={},  # Schema locked, no need for ER sources
            batch_nodes=atomic_nodes,
            visuals=visuals,
            tests=tests,
            stored=stored,
            inserts=inserts,
            authorization_by_requirement=authorization_by_requirement,
            workflow_by_requirement=workflow_by_requirement,
            persist=lambda: None  # No schema changes
        )

        agent.run({
            "task": f"Record obligations for module '{module_name}'"
        }, max_turns=5 + len(atomic_nodes) * 3)

    return inserts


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


def build_er_schema(input_dir, arc_dir, pause=False, max_turns=40):
    """Three-phase database design: baseline → refinement → obligation recording."""
    sources = er_sources(input_dir)
    raw = read_artifact(arc_dir, "requirements.json")
    from infrastructure.shared.project.authentication import contract
    from infrastructure.stages.backend.evidence import compile_evidence, scoped_evidence
    from infrastructure.stages.frontend.source_tests import ROOT, SourceTests

    # Prepare common data
    nodes = collect_requirement_nodes(raw)
    source_tests = SourceTests(input_dir, arc_dir.parent, [node["id"] for node in nodes])
    tests = {}
    for rid, paths in source_tests.bindings.items():
        if paths:
            tests[rid] = [
                {"path": relative, "content": input_file(input_dir, relative).read_text(encoding="utf-8-sig")}
                for relative in ("tests/" + path.removeprefix(ROOT + "/") for path in paths)]

    visual_path = arc_dir / "compressed_images.json"
    stored = read_artifact(arc_dir, visual_path.name) if visual_path.is_file() else {}
    analyzed = {ref: {key: value for key, value in item.items() if key != "data"}
                for ref, item in stored.items() if isinstance(item, dict)}
    visuals = {}
    for node in nodes:
        description = node.get("description", {})
        if isinstance(description, dict):
            refs = [item.get("reference") for item in description.get("ui", []) if isinstance(item, dict)]
            visuals[node["id"]] = {ref: analyzed[ref] for ref in refs if ref in analyzed}

    evidence = compile_evidence(raw, input_dir)
    design_input = {
        "template_auth": contract(arc_dir.parent),
        "source_data": raw.get("data", []),
        "authorization": evidence.get("authorization", {}),
        "processes": evidence.get("processes", {})
    }

    # Check cache
    signature = source_fingerprint({
        "version": "schema_insert_ir_v10_three_phase",
        "evidence": design_input,
        "requirements": nodes,
        "test_files": source_tests.files,
        "er": sources,
        "visuals": visuals
    })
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

    console = DemoConsole(pause)
    console.show("Database | Three-Phase Design", f"{len(nodes)} requirements, {len(identify_top_modules(raw))} modules")

    # === Phase 1: Build baseline schema ===
    console.show("Phase 1: Baseline Schema", "Converting ER to schema + fixed auth")
    schema, inserts = build_baseline_schema(sources, raw.get("data", []), raw, arc_dir)
    schema["er_design"]["startup_sha256"] = signature
    schema["er_design"]["status"] = "BUILDING"
    save_json(schema_path, schema)
    # Use debugging module checkpoint
    debug_session = get_debug_session()
    if debug_session:
        debug_session.checkpoint(
            "Baseline schema: Convert ER and inject fixed auth",
            task="Baseline schema", action="Convert ER and inject fixed auth",
            status="GREEN", entities=len(schema["entities"])
        )

    # === Phase 2: Refine schema by modules ===
    console.show("Phase 2: Schema Refinement", "Processing modules to complete schema")
    schema = refine_schema_by_modules(schema, sources, raw, visuals, tests, stored, arc_dir)
    save_json(schema_path, schema)
    # Use debugging module checkpoint
    if debug_session:
        debug_session.checkpoint(
            "Schema refinement: Complete schema by modules",
            task="Schema refinement", action="Complete schema by modules",
            status="GREEN", entities=len(schema["entities"])
        )

    # === Phase 3: Lock schema ===
    schema["locked"] = True
    schema["er_design"]["phase"] = "locked"
    if schema_issues(schema):
        raise ValueError(f"Schema has unresolved issues: {schema_issues(schema)}")
    save_json(schema_path, schema)
    # Use debugging module checkpoint
    if debug_session:
        debug_session.checkpoint(
            "Lock schema: Lock schema for obligation recording",
            task="Lock schema", action="Lock schema for obligation recording",
            status="GREEN"
        )

    # === Phase 4: Record obligations ===
    console.show("Phase 4: Obligation Recording", "Recording read/write for all requirements")
    # Reuse inserts from baseline phase - it already contains root data IR

    authorization_by_requirement = {}
    workflow_by_requirement = {}
    for node in nodes:
        scoped = scoped_evidence(evidence, node["id"])
        workflow_by_requirement[node["id"]] = scoped.get("processes", {})
        authorization = scoped.get("authorization", {})
        authorization_by_requirement[node["id"]] = {
            key: authorization[key] for key in ("policies", "hierarchy") if key in authorization}

    record_obligations_by_modules(
        schema, raw, visuals, tests, stored, inserts,
        authorization_by_requirement, workflow_by_requirement, arc_dir
    )

    inserts.validate()
    inserts.save()
    sync_requirement_support(schema, inserts)
    save_json(arc_dir / "db_requirement_support.json", schema["requirement_support"])

    schema["er_design"]["status"] = "GREEN"
    save_json(schema_path, schema)
    # Use debugging module checkpoint
    if debug_session:
        debug_session.checkpoint(
            "Database design: Complete three-phase database design",
            task="Database design", action="Complete three-phase database design",
            status="GREEN",
            entities=list(schema["entities"]),
            reviewed=len([n for n in nodes if n.get("type") == "ATOMIC"]),
            insert_rows=len(inserts.document["rows"])
        )

    return schema
