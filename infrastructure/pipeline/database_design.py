"""Build the initial database design and refine it against each requirement."""

import hashlib
import json
from difflib import get_close_matches
from pathlib import Path
import re

from infrastructure.stages.obligations import DATA_RULES, EVIDENCE_RULES
from infrastructure.config import load_compiler_config
from infrastructure.shared.agent import AgentTool
from infrastructure.debug import get_debug_session, set_debug_call_context
from infrastructure.stages.database.design_agent import DatabaseDesignAgent, SCHEMA_RULES, schema_issues
from infrastructure.shared.project.authentication import contract, schema_entities, database_auth_context
from infrastructure.stages.database.obligations.records import check_symbols, normalize_record, normalize_inference
from infrastructure.stages.database.insert_ir import InsertIR, RULES as INSERT_RULES, STRING, STRINGS
from infrastructure.stages.obligations import schema_context
from infrastructure.stages.requirements.data import source_data_records
from infrastructure.stages.requirements.images import input_file, attach_images, requirement_image_records
from infrastructure.stages.requirements.batches import leaf_batches, module_outline, share_context
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


def er_sources(input_dir):
    """Locate source files without interpreting Mermaid semantics."""
    root = Path(input_dir).resolve()
    conventional = [root / "reference/er/model.mmd", root / "er/model.mmd", root / "model.mmd"]
    paths = [path for path in conventional if path.is_file()]
    if not paths:
        paths = sorted(path for folder in ("reference/er", "er")
                       for path in (root / folder).rglob("*.mmd") if path.is_file())
    return {path.relative_to(root).as_posix(): input_file(root, path.relative_to(root).as_posix()).read_text(encoding="utf-8-sig")
        for path in paths}


def source_fingerprint(sources):
    return hashlib.sha256(json.dumps(sources, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def collect_requirement_nodes(raw):
    """Flatten requirement tree into list of nodes."""
    nodes = []
    def visit(node, parent=None):
        nodes.append({key: value for key, value in node.items()
            if key != "children" and not (key == "data" and parent is None and isinstance(value, list))} | {"parent": parent})
        for child in node.get("children", []) or []:
            visit(child, node["id"])
    visit(raw)
    return nodes


def identify_top_modules(raw):
    """Get top-level modules (ROOT's direct children)."""
    return raw.get("children") or [raw]


class BaselineSchemaAgent(DatabaseDesignAgent):
    """Build baseline schema from ER sources and any enabled login module."""

    def __init__(self, schema, sources, root_data, authentication, **options):
        super().__init__(schema, sources, mode="er", **options)
        self.root_data = root_data
        self.authentication = authentication

    def build_system_prompt(self):
        return SCHEMA_RULES + """
BASELINE SCHEMA CONSTRUCTION

Convert ALL entities from ER sources to schema. Use startup data as evidence of table and column semantics.

Steps:
1. Convert every entity in ER sources using upsert_entity
2. Resolve identity foreign keys against the source ER and the enabled login module, if any
3. Add created_at, updated_at to all entities
4. Call finish_schema when complete

The template_auth input describes the predefined login module. When enabled, its
identity, role and session entities are already present. Integrate the source ER
with those entities. When disabled, design identity storage only if the source requires it.
Source data is mapped to the final locked schema in a separate phase.
"""

    def build_user_prompt(self, input):
        prompt = super().build_user_prompt(input)
        prompt["template_auth"] = database_auth_context(self.authentication, baseline=True)
        prompt["root_seed_data"] = self.root_data
        return prompt

def build_baseline_schema(sources, root_data, arc_dir, authentication):
    """Build the baseline from ER and optionally include predefined login."""
    schema = {
        "entities": schema_entities() if authentication["enabled"] else {},
        "requirements": {},
        "decisions": [],
        "er_design": {
            "mode": "three_phase",
            "phase": "baseline",
            "source_sha256": source_fingerprint(sources),
            "sources": list(sources)
        }
    }

    if not sources:
        schema["er_design"]["baseline_summary"] = "No ER supplied. Design persistence from module requirements."
        return schema

    agent = BaselineSchemaAgent(
        schema=schema,
        sources=sources,
        root_data=root_data,
        authentication=authentication,
        persist=lambda: save_json(arc_dir / "db_schema.json", schema),
    )

    result = agent.run({
        "task": "Convert all ER entities to schema and account for startup data facts"
    }, max_turns=load_compiler_config().agent_max_turns)

    if schema_issues(schema):
        raise ValueError(f"Baseline schema has issues: {schema_issues(schema)}")

    schema["er_design"]["baseline_summary"] = result.get("summary", "")
    return schema


def locked_database_input(schema, inserts):
    """Send a small startup snapshot inline. Larger IRs remain queryable by ID or table."""
    prompt = schema_context("entities", schema["entities"])
    rows = inserts.document["rows"]
    if len(json.dumps(rows, ensure_ascii=False, separators=(",", ":"))) <= 4096:
        prompt["startup_rows"] = rows
    return prompt


class StartupDataAgent(DatabaseDesignAgent):
    """Map source data facts to insertion rows after schema refinement."""

    completion_tool_name = "finish_startup_data"
    repair_response_contract = (
        "Use upsert_insert_row with a complete record for each affected IR row ID. Leave other rows saved. "
        "Use remove_insert_row or classify_data_source for a source-backed correction that requires it."
    )

    def __init__(self, schema, inserts, **options):
        super().__init__(schema, {}, mode="startup data", **options)
        self.inserts = inserts

    def build_system_prompt(self):
        return INSERT_RULES + """
Map the supplied startup data evidence to the locked schema.
For root_description, include every explicitly provided initial account or record.
If no initial content is specified, finish without inserting anything. Evidence can be prose,
structured records, or observed partial fields. Resolve entity and field aliases by
meaning against the complete definitions in entities. Preserve business values and provenance.
Use startup_rows when supplied or read_insert_rows for missing details. Reuse existing
compatible rows. Emit only schema-bound insertion rows for the supplied sources.
Scenario-specific prerequisites are reviewed later.
When a source has bootstrap_user_id, the login module already creates that identity.
Use the supplied ID for profile foreign keys and seed only the remaining business data.
If an input describes data created by a scenario or derived later, record that
lifecycle instead of preloading it. Batch independent edits and call finish_startup_data
last in the same response once every source is resolved.
"""

    def build_user_prompt(self, input):
        return {**input, **locked_database_input(self.schema, self.inserts)}

    def build_tools(self):
        return [
            *self.inserts.tools(allow_source_classification=True),
            AgentTool("finish_startup_data", "Validate startup data coverage and save the insertion IR.",
                      {"type": "object", "properties": {}, "additionalProperties": False}, self.finish_startup_data),
        ]

    def finish_startup_data(self):
        self.inserts.validate()
        self.inserts.save()
        self.completed = {"rows": len(self.inserts.document["rows"])}
        return self.completed


def map_startup_data(schema, inserts):
    missing = inserts.missing_sources()
    if not missing and not inserts.root_description:
        inserts.validate()
        return
    agent = StartupDataAgent(schema, inserts, persist=inserts.save)
    agent.run({"task": "Map source data to the locked database schema",
               "startup_evidence": inserts.startup_context(),
               "root_description": inserts.root_description,
               "source_data": [inserts.seed_sources[key] for key in sorted(missing)]},
              max_turns=load_compiler_config().agent_max_turns)


class SchemaRefinementAgent(DatabaseDesignAgent):
    """Refine schema based on a batch of requirements (one module)."""

    allow_empty_schema = True

    def __init__(self, schema, sources, batch_nodes, visuals, stored, **options):
        super().__init__(schema, sources, mode="er", **options)
        self.batch_nodes = batch_nodes
        self.visuals = visuals
        self.stored = stored
        self.pending_images = []

    def build_system_prompt(self):
        return SCHEMA_RULES + f"""
SCHEMA REFINEMENT - MODULE BATCH

Reviewing {len(self.batch_nodes)} leaves from one module. The module_outline provides
inherited context only. Reuse shared entities and cite the applicable leaf IDs in
source_refs. Do not produce separate records for parent nodes.
If er_sources is empty, construct the schema incrementally from global rules, startup
facts and this module. Reuse existing canonical tables across modules. Without a
login starter, design any required credentials, sessions and ownership from source.
A purely presentational module may finish without introducing any entities.

Trace each leaf from initial display through actions to what another view or a later
visit must retrieve. If controls, option sources or state transitions depend on referenced
screenshots, use read_requirement_visuals for those leaves before finalizing. Model the
underlying identities, relationships, scope and durable changes. Derive display-only
values from their inputs and keep transient form state out of storage.

Analyze:
1. All supplied requirement descriptions and scenario steps
2. ER references and source data attached to those requirements
3. Existing canonical schema coverage and cross-module relationships
4. Source-backed identities, scopes, statuses and lifecycle transitions

Identify gaps:
- Missing entities (new business concepts)
- Missing fields in existing entities
- Missing relationships/FKs
- Missing constraints

ONLY add what is clearly needed by these requirements.
Do NOT remove existing entities/fields.
Before finish_schema check each leaf's description as well as its scenarios. Include
fields for source-backed filters, ordering, state transitions and persisted results
even when the example uses only one path. Review defaults, compound uniqueness and FK scope.
Explain changed assumptions, conflicts and affected relationships in reason with exact
requirement or ER source_refs. Check existing constraints in entities before changing them.
Call finish_schema when done reviewing this batch.
"""

    def build_user_prompt(self, input):
        prompt = super().build_user_prompt(input)
        prompt["batch_requirements"] = {
            node["id"]: {key: node[key] for key in ("description", "scenarios") if node.get(key)}
            for node in self.batch_nodes
        }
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


def refine_schema_by_modules(schema, sources, raw, visuals, stored, arc_dir, *, root_facts, authentication):
    """Refine schema by processing each top-level module."""
    tree = RequirementTree(raw)
    settings = load_compiler_config()
    console = DemoConsole(False)
    for members in leaf_batches(tree, settings.requirement_batch_size):
        batch_nodes = [tree.raw[rid] for rid in members]
        console.show("Schema Refinement | Batch", ", ".join(members))
        set_debug_call_context(stage="build_database", step="schema_refinement", requirement_ids=tuple(members))
        agent = SchemaRefinementAgent(
            schema=schema,
            sources=sources,
            batch_nodes=batch_nodes,
            visuals=visuals,
            stored=stored,
            persist=lambda: save_json(arc_dir / "db_schema.json", schema)
        )

        try:
            agent.run({
                "module_outline": module_outline(tree, members),
                "template_auth": {"enabled": authentication["enabled"]},
                "root_seed_data": root_facts if not sources else [],
                "task": "Refine the shared schema for the supplied leaves."
            }, max_turns=settings.agent_max_turns)
        except Exception as error:
            schema.setdefault("design_failures", []).append({"requirements": members, "error": str(error)})
        save_json(arc_dir / "db_schema.json", schema)
        debug = get_debug_session()
        if debug:
            debug.checkpoint("[build_database] Schema refinement batch",
                             stage="build_database", requirement_ids=members,
                             phase="schema_refinement")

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
    "step_obligations": {"type": "object", "description": "Exact step ID -> local DB effects. Use {} for no steps.",
        "additionalProperties": {"type": "object", "properties": {"read": STRINGS, "write": STRINGS},
                                 "required": ["read", "write"], "additionalProperties": False}},
    "requirement_id": {**STRING, "description": "Exact requirement ID."},
    "entities": {**STRINGS, "description": "Canonical tables supporting this requirement, including startup-only tables when relevant."},
    "rows": {**STRINGS, "description": "IR row IDs satisfying startup prerequisites."},
    "uses_request_session": {"type": "boolean", "description": "True if any action uses the shared request session guard, including session restore or logout. False for login-only, anonymous or UI-only behavior."},
    "read": {**STRINGS, "description": "Canonical reads for handlers and their actual callees: include login, authorization, and business reads. Only the supplied request_session_read fields are inherited when uses_request_session is true."},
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


def expand_review(review):
    """Reconstruct the same canonical leaf from both single and grouped reviews."""
    if not isinstance(review.get("step_obligations"), dict):
        raise ValueError("step_obligations must map exact step IDs to read and write arrays")
    effects = normalize_record(review)
    for step in review["step_obligations"].values():
        local = normalize_record(step)
        for mode in ("read", "write"):
            effects[mode].extend(local[mode])
    tables = {field.split(".", 1)[0] for fields in effects.values() for field in fields}
    entities = review.get("entities", [])
    if not isinstance(entities, list):
        raise ValueError("entities must be an array of supporting tables")
    return {**review, **effects, "entities": sorted(tables.union(entities))}


def save_review(inserts, requirement_id, **review):
    previous = inserts.document["requirement_reviews"].get(requirement_id, {})
    steps = review.get("step_obligations", previous.get("step_obligations"))
    if requirement_id not in inserts.step_ids:
        raise ValueError(f"Unknown requirement ID {requirement_id}")
    if not isinstance(review.get("uses_request_session"), bool):
        raise ValueError(f"{requirement_id}: uses_request_session must be a boolean")
    ids = inserts.step_ids[requirement_id]
    inference = normalize_inference({"requirement": review, "steps": {} if steps is None and not ids else steps}, ids)
    review["step_obligations"] = inference["steps"]
    review.setdefault("data_actions", previous.get("data_actions", []))
    review.setdefault("business_prerequisites", previous.get("business_prerequisites", []))
    if "workflow" not in review and "workflow" in previous:
        review["workflow"] = previous["workflow"]
    sections = [review.get("authorization", {}), *review.get("workflow", {}).get("processes", [])]
    requested = list(dict.fromkeys([*review["rows"], *(row for section in sections
                                                      for row in section.get("startup_rows", []))]))
    rows = inserts.document["rows"]
    contextual_sources = {ref for key in requested if key in rows for ref in rows[key]["source_refs"]
                          if ref in inserts.source_ids and ref in rows}
    aliases = {}
    unknown = {}
    for key in requested:
        if key in rows:
            continue
        mapped = [rid for rid, row in rows.items() if key in inserts.source_ids and key in row["source_refs"]]
        if len(mapped) == 1:
            aliases[key] = mapped[0]
            continue
        # Correct a duplicated/dropped character only when provenance of an already
        # selected row identifies one exact source ID from the same reference family.
        canonical = re.sub(r"(.)\1+", r"\1", key)
        nearby = [rid for rid in contextual_sources if key.startswith("DATA-") and rid.startswith("DATA-")
                  and abs(len(rid) - len(key)) <= 2 and re.sub(r"(.)\1+", r"\1", rid) == canonical]
        if len(nearby) == 1:
            aliases[key] = nearby[0]
        else:
            unknown[key] = mapped or get_close_matches(key, sorted(rows), n=3, cutoff=0.8)
    if unknown:
        raise ValueError(f"{requirement_id}: unresolved startup references and suggested canonical IR IDs: {unknown}. "
                         "Use read_insert_rows to confirm the row ID and keep existing declarations.")
    review["rows"] = list(dict.fromkeys(aliases.get(key, key) for key in requested))
    for section in sections:
        if "startup_rows" in section:
            section["startup_rows"] = list(dict.fromkeys(aliases.get(key, key) for key in section["startup_rows"]))
    obligation = validate_review(inserts.schema, requirement_id, review)
    inserts.document["requirement_reviews"][requirement_id] = {**review, **obligation}
    if aliases:
        inserts.document["changes"].append({"requirement": requirement_id, "normalized_startup_refs": aliases})
    inserts.save()
    return aliases


def set_request_session_reads(schema, read):
    effects = normalize_record({"read": read, "write": []})
    check_symbols([effects], schema)
    schema["request_session_read"] = effects["read"]


class ObligationRecordingAgent(DatabaseDesignAgent):
    """Submit one leaf review with its complete locked schema and current startup evidence."""

    completion_tool_name = "record_database_review"
    repair_response_contract = (
        "Use the insertion IR tools for necessary startup corrections. Submit a complete "
        "record_database_review for current_requirement, including every step ID."
    )

    def __init__(self, schema, node, visuals, stored, inserts,
                 authorization_by_requirement, workflow_by_requirement, *, batch=(), **options):
        super().__init__(schema, {}, mode="obligation", **options)
        self.node = node
        self.nodes = {item["id"]: item for item in (batch or [node])}
        if len(self.nodes) > 1:
            self.completion_tool_name = "record_database_reviews"
            self.repair_response_contract = (
                "Submit reviews keyed by remaining leaf IDs. Keep saved reviews and supply every step ID."
            )
        self.visuals = visuals
        self.stored = stored
        self.inserts = inserts
        # IR edits replace whole records. A shallow snapshot detects edits and
        # allows invalid changes to be rolled back if repair runs out of turns.
        self.initial_rows = dict(inserts.document["rows"])
        self.initial_changes = len(inserts.document["changes"])
        self.authorization_by_requirement = authorization_by_requirement
        self.workflow_by_requirement = workflow_by_requirement

    def build_system_prompt(self):
        scope = ("Analyze only the leaf IDs in requirements. The module outline provides parent rules. "
                 "Use one record_database_reviews call keyed by leaf ID. Omit the requirement_id inside each value. "
                 "Merge shared evidence with each leaf's own entries. Reuse startup rows by ID. "
                 "On repair submit only missing leaves."
                 if len(self.nodes) > 1 else "Analyze only current_requirement. "
                 "Submit record_database_review directly.")
        return DATA_RULES + EVIDENCE_RULES + INSERT_RULES + f"""
OBLIGATION RECORDING - SCHEMA LOCKED

Use the full locked schema in entities. {scope}
The host unions steps into the leaf. In leaf read/write give only additional
effects outside steps. Use [] when there are none. Include only supporting
tables not inferable from those fields (e.g. startup-only) in entities.
Give a concise reason per leaf without repeating field lists or steps.
If startup_rows is present, it contains the current startup IR rows at task start.
Use read_insert_rows for missing details or after changing rows. Request relevant
screenshots with read_requirement_visuals in a preceding turn if needed.

Provide step_obligations for EVERY supplied step ID, including pure observations with
no DB access. Assign actual effects of the action and its resulting display, excluding
Given setup. The final stored requirement includes the union of steps plus effects
required by the description outside the scenarios. In data_actions name distinct business
operations with their source, including description-only reads and actions sharing
fields. Distinguish initial loads, option lookups, scoped changes and fresh reads from
observations of already available data. Preserve the record identity and scope needed
by later consumers. Explain persistence decisions in reason. Mark uses_request_session
explicitly. The compiler adds only these shared guard reads at requirement scope:
{self.schema.get("request_session_read", [])}. If empty, include all required session
and identity lookups directly in step and requirement reads.
Do not copy inherited guard reads into step or handler lists. Preserve independent
business effects on the same columns, e.g. login, logout or a role lookup.
In reason distinguish navigation-only behavior, local derivations (name inputs),
and persistent actions (identify the effect and its source). Use existing_ir_rows
for rows, allowed_root_seed_ids for insert source_refs. Never duplicate bootstrap users.
A .description ID refers only to explicit initial content in the root requirement.
Record the applicable authorization and workflow evidence. If a required effect has
no canonical field, describe the gap in assumptions and reason. Keep all supported effects.
Never record a guessed field or a seed as a runtime write.
The review tool validates startup data and saves each valid review. Batch any needed IR edits before
that call in the same response when their inputs are already known.
"""

    def requirement_input(self, node):
        return {"id": node["id"], "name": node.get("name"), "description": node.get("description", {}),
                "scenarios": node.get("scenarios", []), "source_data": node.get("data"),
                "authorization_evidence": self.authorization_by_requirement.get(node["id"], {}),
                "workflow_evidence": self.workflow_by_requirement.get(node["id"], {})}

    def build_user_prompt(self, input):
        shared = {**locked_database_input(self.schema, self.inserts), **input,
                  "startup_evidence": self.inserts.startup_context()}
        if len(self.nodes) == 1:
            return {**shared, "current_requirement": self.requirement_input(self.node)}
        requirements = {}
        for rid, node in self.nodes.items():
            task = self.requirement_input(node)
            requirements[rid] = {key: value for key, value in task.items() if key not in {"id", "name"} and value}
        common = share_context(requirements, ("authorization_evidence", "workflow_evidence"))
        return {**shared, **({"shared": common} if common else {}), "requirements": requirements}

    def build_tools(self):
        required = ["read", "write", "rows", "reason", "step_obligations", "uses_request_session"]
        properties = dict(REVIEW_FIELDS)
        for mode in ("read", "write"):
            properties[mode] = {**STRINGS, "description": f"Additional {mode} fields outside steps, or []."}
        properties["entities"] = {**STRINGS, "description": "Other supporting tables, including startup tables."}
        fields = {"type": "object", "properties": properties,
                  "required": ["requirement_id", *required], "additionalProperties": False}
        if len(self.nodes) > 1:
            properties.pop("requirement_id")
            record = {"type": "object", "properties": properties,
                      "required": required, "additionalProperties": False}
            review_tool = AgentTool("record_database_reviews", "Save validated reviews keyed by leaf ID.",
                                    {"type": "object", "properties": {
                                        "reviews": {"type": "object", "additionalProperties": record}},
                                     "required": ["reviews"], "additionalProperties": False}, self.submit_reviews)
        else:
            review_tool = AgentTool("record_database_review", "Record obligation for current requirement",
                                    fields, self.submit_review)
        return [
            AgentTool(
                "read_requirement_visuals",
                "Read screenshots for specific requirement",
                {"type": "object", "properties": {"requirement_id": STRING},
                 "required": ["requirement_id"], "additionalProperties": False},
                self.read_visuals
            ),
            *self.inserts.tools(),
            review_tool,
        ]

    def read_visuals(self, requirement_id):
        evidence = self.visuals.get(requirement_id, {})
        self.pending_images.extend(attach_images(self.stored, [{"reference": ref} for ref in evidence]))
        return {"visual_evidence": evidence}

    def submit_review(self, requirement_id, **review):
        if any(item["reference"] not in self.sent_images for item in self.pending_images):
            raise ValueError("Inspect the requested screenshots before submitting the review")
        return self.record_review(requirement_id, **expand_review(review))

    def submit_reviews(self, reviews):
        if any(item["reference"] not in self.sent_images for item in self.pending_images):
            raise ValueError("Inspect the requested screenshots before submitting reviews")
        if not isinstance(reviews, dict):
            raise ValueError("reviews must be an object keyed by leaf ID")
        document = self.inserts.document
        if document["rows"] != self.initial_rows:
            self.inserts.validate()
        # Keep the latest validated IR with any reviews already checkpointed.
        self.initial_rows = dict(document["rows"])
        self.initial_changes = len(document["changes"])
        recorded, errors = [], {}
        for rid in self.nodes:
            if rid not in reviews or rid in document["requirement_reviews"]:
                continue
            try:
                save_review(self.inserts, rid, **expand_review(reviews[rid]))
                recorded.append(rid)
            except (TypeError, KeyError, ValueError, AttributeError) as error:
                errors[rid] = str(error)
        missing = [rid for rid in self.nodes if rid not in document["requirement_reviews"]]
        if missing:
            return {"status": "COVERAGE_PENDING", "recorded": recorded, "missing": missing, "errors": errors}
        self.completed = {"recorded": len(self.nodes)}
        return {"recorded": recorded}

    def record_review(self, requirement_id, **review):
        if self.node["id"] != requirement_id:
            raise ValueError(f"Expected {self.node['id']}, got {requirement_id}")
        # Mapping and stage finalization check the whole IR. Recheck it here
        # only after edits. save_review always validates the individual review.
        if self.inserts.document["rows"] != self.initial_rows:
            self.inserts.validate()
        aliases = save_review(self.inserts, requirement_id, **review)
        return {**self.finish_batch(review["reason"]), "normalized_startup_refs": aliases}

    def discard_invalid_edits(self):
        document = self.inserts.document
        if document["rows"] != self.initial_rows:
            try:
                self.inserts.validate()
            except ValueError:
                document["rows"] = self.initial_rows
                del document["changes"][self.initial_changes:]
                self.inserts.save()

    def finish_batch(self, summary):
        """Finalize locally once the leaf has been validated and persisted."""
        if self.node["id"] not in self.inserts.document["requirement_reviews"]:
            raise ValueError("No accepted database review")
        self.completed = {"recorded": 1, "summary": summary}
        return self.completed


def record_obligations_by_modules(schema, raw, visuals, stored, inserts,
                                  authorization_by_requirement, workflow_by_requirement, authentication):
    """Record reviews in document order and retry remaining work per leaf."""
    tree = RequirementTree(raw)
    console = DemoConsole(False)
    if authentication["enabled"] and "request_session_read" not in schema:
        set_request_session_reads(schema, authentication["request_session_read"])

    settings = load_compiler_config()
    for members in leaf_batches(tree, settings.requirement_batch_size):
        members = [rid for rid in members if rid not in inserts.document["requirement_reviews"]]
        set_debug_call_context(stage="build_database", step="obligation_recording", requirement_ids=tuple(members))
        if len(members) > 1:
            console.show("Obligation Recording | Batch", ", ".join(members))
            agent = ObligationRecordingAgent(schema, tree.raw[members[0]], visuals, stored, inserts,
                                             authorization_by_requirement, workflow_by_requirement,
                                             batch=[tree.raw[rid] for rid in members])
            try:
                agent.run({"module_outline": module_outline(tree, members),
                           "task": "Record database obligations for these leaves."},
                          max_turns=min(2, settings.agent_max_turns))
            except Exception as error:
                agent.discard_invalid_edits()
                console.show("Obligation Recording | Individual fallback", str(error))
            recorded = [rid for rid in members if rid in inserts.document["requirement_reviews"]]
            debug = get_debug_session()
            if debug and recorded:
                debug.checkpoint("[build_database] Batch requirement reviews",
                                 stage="build_database", requirement_ids=recorded,
                                 phase="obligation_recording")
        for rid in members:
            if rid in inserts.document["requirement_reviews"]:
                continue
            set_debug_call_context(stage="build_database", step="obligation_recording",
                                   requirement_ids=(rid,))
            console.show(f"Obligation Recording | {rid}", "Recording database effects")
            agent = ObligationRecordingAgent(schema, tree.raw[rid], visuals, stored, inserts,
                                             authorization_by_requirement, workflow_by_requirement)
            try:
                agent.run({"ancestor_context": tree.ancestor_context(rid),
                           "task": f"Record obligations for {rid}"},
                          max_turns=settings.agent_max_turns)
            except Exception as error:
                agent.discard_invalid_edits()
                schema.setdefault("design_failures", []).append({"requirement_id": rid, "error": str(error)})
            if rid in inserts.document["requirement_reviews"]:
                debug = get_debug_session()
                if debug:
                    debug.checkpoint(f"[build_database] Requirement {rid} review",
                                     stage="build_database", requirement_id=rid,
                                     phase="obligation_recording")
    return inserts


def sync_requirement_support(schema, inserts):
    if "request_session_read" in schema:
        set_request_session_reads(schema, schema["request_session_read"])
    support = {}
    for rid, review in inserts.document["requirement_reviews"].items():
        obligation = validate_review(schema, rid, review)
        steps = normalize_inference({"requirement": obligation, "steps": review.get("step_obligations", {})},
                                    inserts.step_ids[rid])["steps"]
        session_reads = schema.get("request_session_read", []) if review.get("uses_request_session") else []
        entities = sorted(set(review["entities"]) | {symbol.split(".", 1)[0] for symbol in session_reads})
        direct = dict(obligation)
        obligation["read"] = sorted(set(obligation["read"]) | set(session_reads))
        support[rid] = {"entities": entities, "reason": review["reason"],
            "startup_rows": review["rows"], "obligation": obligation,
            "direct_obligation": direct,
            "inherited_obligations": ({"request_session": {"read": session_reads, "write": []}}
                                      if review.get("uses_request_session") else {}),
            "step_obligations": steps,
            "assumptions": review.get("assumptions", []),
            "requirement_only": {mode: sorted(set(direct[mode]).difference(*(s[mode] for s in steps.values())))
                                 for mode in ("read", "write")},
            "authorization": review.get("authorization", {}),
            "data_actions": review.get("data_actions", [])}
        if review.get("business_prerequisites"):
            support[rid]["business_prerequisites"] = review["business_prerequisites"]
        if "workflow" in review:
            support[rid]["workflow"] = review["workflow"]
        if "uses_request_session" in review:
            support[rid]["uses_request_session"] = review["uses_request_session"]
    schema["requirement_support"] = support


def build_er_schema(input_dir, arc_dir, pause=False, max_turns=None):
    """Build the locked schema, map startup evidence, and record requirement obligations."""
    debug_session = get_debug_session()
    sources = er_sources(input_dir)
    raw = read_artifact(arc_dir, "requirements.json")
    from infrastructure.stages.backend.evidence import compile_evidence, scoped_evidence

    # Prepare common data
    nodes = collect_requirement_nodes(raw)

    visual_path = arc_dir / "compressed_images.json"
    stored = read_artifact(arc_dir, visual_path.name) if visual_path.is_file() else {}
    analyzed = {ref: {key: value for key, value in item.items() if key != "data"}
                for ref, item in stored.items() if isinstance(item, dict)}
    visuals = {}
    tree = RequirementTree(raw)
    for node in nodes:
        refs = [image.get("reference") for image in requirement_image_records(tree, node["id"])]
        visuals[node["id"]] = {ref: analyzed[ref] for ref in refs if ref in analyzed}

    evidence = compile_evidence(raw, input_dir)
    authentication = contract(arc_dir.parent)
    design_input = {
        "template_auth": authentication,
        "source_data": raw.get("data", []),
        "authorization": evidence.get("authorization", {}),
        "processes": evidence.get("processes", {})
    }

    # Check cache
    signature = source_fingerprint({
        "version": "schema_insert_ir_v16_optional_er",
        "evidence": design_input,
        "requirements": nodes,
        "er": sources,
        "visuals": visuals
    })
    save_json(arc_dir / "backend_evidence.json", evidence)
    schema_path, ir_path = arc_dir / "db_schema.json", arc_dir / "db_insert_ir.json"

    schema = None
    if schema_path.is_file():
        previous = read_artifact(arc_dir, schema_path.name)
        design = previous.get("er_design", {})
        if (design.get("startup_sha256") == signature and previous.get("locked")
                and not previous.get("design_failures") and not schema_issues(previous)):
            schema = previous
            document = read_artifact(arc_dir, ir_path.name) if ir_path.is_file() else None
            inserts = InsertIR(arc_dir, schema, raw, document)
            expected_reviews = set(RequirementTree(raw).leaves)
            if set(inserts.document["requirement_reviews"]) == expected_reviews and not inserts.missing_sources():
                inserts.validate()
                sync_requirement_support(schema, inserts)
                schema["er_design"]["status"] = "GREEN"
                save_json(schema_path, schema)
                save_json(arc_dir / "db_requirement_support.json", schema["requirement_support"])
                return schema

    console = DemoConsole(pause)
    console.show("Database | Schema and Startup Data Design", f"{len(nodes)} requirements, {len(identify_top_modules(raw))} modules")

    if schema is None:
        # === Phase 1: Build baseline schema ===
        console.show("Phase 1: Baseline Schema", "Convert ER evidence" if sources else "Start from requirements without ER")
        root_facts = [{**record, "properties": {key: value for key, value in record["properties"].items()
                       if key != "password"}} for record in source_data_records(raw, root_only=True)
                      if record["lifecycle"] == "SEED" and record["entity"] != "test account"]
        schema = build_baseline_schema(sources, root_facts, arc_dir, authentication)
        inserts = InsertIR(arc_dir, schema, raw)
        inserts.save()
        schema["er_design"]["startup_sha256"] = signature
        schema["er_design"]["status"] = "BUILDING"
        save_json(schema_path, schema)
        # Use debugging module checkpoint
        debug_session = get_debug_session()
        if debug_session:
            debug_session.checkpoint(
                "Baseline schema: Initialize available schema evidence",
                task="Baseline schema", action="Initialize available schema evidence",
                status="GREEN", entities=len(schema["entities"])
            )

        # === Phase 2: Refine schema by modules ===
        console.show("Phase 2: Schema Refinement", "Processing modules to complete schema")
        schema = refine_schema_by_modules(schema, sources, raw, visuals, stored, arc_dir,
                                          root_facts=root_facts, authentication=authentication)
        save_json(schema_path, schema)
        # Use debugging module checkpoint
        if debug_session:
            debug_session.checkpoint(
                "Schema refinement: Complete schema by modules",
                task="Schema refinement", action="Complete schema by modules",
                status="GREEN", entities=len(schema["entities"])
            )

        # === Phase 3: Lock schema ===
        issues = schema_issues(schema)
        schema["er_design"]["lock_review"] = {
            "issues": issues,
            "entities_without_source_refs": [name for name, entity in schema["entities"].items()
                                             if not entity.get("source_refs")],
            "constraint_changes": [i for i, entry in enumerate(schema.get("decisions", []))
                                   if {"fields", "unique_constraints"} & entry.get("previous_definition_delta", {}).keys()],
        }
        if issues:
            save_json(schema_path, schema)
            raise ValueError(f"Schema has unresolved issues: {issues}")
        schema["locked"] = True
        schema["er_design"]["phase"] = "locked"
        save_json(schema_path, schema)
        # Use debugging module checkpoint
        if debug_session:
            debug_session.checkpoint(
                "Lock schema: Lock schema for obligation recording",
                task="Lock schema", action="Lock schema for obligation recording",
                status="GREEN"
            )

    else:
        console.show("Database | Resume locked schema",
                     f"Retained {len(inserts.document['rows'])} IR rows and "
                     f"{len(inserts.document['requirement_reviews'])} completed reviews")

    console.show("Phase 4: Startup Data Mapping", "Map source data evidence into the locked schema")
    try:
        map_startup_data(schema, inserts)
    except Exception as error:
        schema.setdefault("design_failures", []).append({"phase": "startup_mapping", "error": str(error)})

    console.show("Phase 5: Obligation Recording", "Record read/write and required startup resources")

    authorization_by_requirement = {}
    workflow_by_requirement = {}
    for node in nodes:
        scoped = scoped_evidence(evidence, node["id"])
        workflow_by_requirement[node["id"]] = scoped.get("processes", {})
        authorization = scoped.get("authorization", {})
        authorization_by_requirement[node["id"]] = {
            key: authorization[key] for key in ("policies", "hierarchy") if key in authorization}

    record_obligations_by_modules(
        schema, raw, visuals, stored, inserts,
        authorization_by_requirement, workflow_by_requirement, authentication
    )

    # DatabaseBuildAgent validates the full IR when materializing startup assertions.
    if load_compiler_config().stage_end_checks:
        try:
            inserts.validate()
        except Exception as error:
            schema.setdefault("design_failures", []).append({"phase": "insert_validation", "error": str(error)})
    inserts.save()
    sync_requirement_support(schema, inserts)
    save_json(arc_dir / "db_requirement_support.json", schema["requirement_support"])

    schema["er_design"]["status"] = "PARTIAL" if schema.get("design_failures") else "GREEN"
    save_json(schema_path, schema)
    # Use debugging module checkpoint
    if debug_session:
        debug_session.checkpoint(
            "Database design: Complete three-phase database design",
            task="Database design", action="Complete three-phase database design",
            status="GREEN",
            entities=list(schema["entities"]),
            reviewed=len(inserts.document["requirement_reviews"]),
            insert_rows=len(inserts.document["rows"])
        )

    return schema
