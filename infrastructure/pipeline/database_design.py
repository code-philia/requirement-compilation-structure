"""Build the initial database design and refine it against each requirement."""

import hashlib
import json
from pathlib import Path

from infrastructure.shared.agent import AgentTool
from infrastructure.shared.project.git import checkpoint
from infrastructure.stages.database.design_agent import DatabaseDesignAgent, SCHEMA_RULES, schema_issues
from infrastructure.stages.database.obligations.records import check_symbols, normalize_record
from infrastructure.stages.database.insert_ir import InsertIR, RULES as INSERT_RULES, STRING, STRINGS
from infrastructure.stages.requirements.images import input_file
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


REVIEW_FIELDS = {
    "requirement_id": {**STRING, "description": "Exact requirement ID."},
    "entities": {**STRINGS, "description": "Canonical tables supporting this requirement, including startup-only tables when relevant."},
    "rows": {**STRINGS, "description": "IR row IDs satisfying startup prerequisites."},
    "read": {**STRINGS, "description": "All table.field symbols the production backend reads for this requirement, including through other modules."},
    "write": {**STRINGS, "description": "All table.field symbols the production backend inserts, updates or deletes for this requirement, including through other modules."},
    "reason": {**STRING, "description": "Feature-level design. State what is persisted (and where), computed, externally supplied, or kept only in UI state, plus how startup prerequisites are met."},
    "assumptions": {**STRINGS, "description": "Values or relationships inferred from evidence. Empty when directly supported."},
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
    missing = set(review["rows"]) - inserts.document["rows"].keys()
    if missing:
        raise ValueError(f"{requirement_id}: unknown startup IR row IDs {sorted(missing)}")
    obligation = validate_review(inserts.schema, requirement_id, review)
    inserts.document["requirement_reviews"][requirement_id] = {**review, **obligation}
    inserts.save()


def sync_requirement_support(schema, inserts):
    support = {}
    for rid, review in inserts.document["requirement_reviews"].items():
        obligation = validate_review(schema, rid, review)
        support[rid] = {"entities": review["entities"], "reason": review["reason"],
            "startup_rows": review["rows"], "obligation": obligation}
    schema["requirement_support"] = support


class DatabasePlanAgent(DatabaseDesignAgent):
    """One shared design context, with an explicit sequential review cursor."""

    def __init__(self, schema, sources, inserts, nodes, tests, visuals, **options):
        super().__init__(schema, sources, **options)
        self.inserts, self.nodes, self.tests, self.visuals = inserts, nodes, tests, visuals
        self.cursor = 0
        self.initialized = False
        self.completion_tool_name = "finish_initial_plan"

    def build_system_prompt(self):
        return SCHEMA_RULES + INSERT_RULES + """
First build an initial schema and insertion IR from ER and root data. Call
finish_initial_plan, then use the returned current requirement, including its
matching external specs. For each requirement, review missing durable state
and test prerequisites separately. Determine what must survive requests/reloads
and what can be derived, externally supplied, or kept in UI state. Record those
choices in reason so backend and frontend follow the same design. Repair the schema
and IR as needed. Declare the complete production backend read/write obligation for
this requirement as exact table.field symbols, including guards, session/role checks,
FK lookups, predicates, joins, uniqueness checks, HTTP middleware, and effects of
shared modules. Use consistent persistence decisions and effects for shared behavior.
List fields actually changed by inserts/updates; for deletes include fields removed
by the operation (including required cascades). Keep SELECT projections narrow;
include fields needed for the result and all supporting reads. Exclude startup,
test setup and test-only observations. Return [] for a mode with no database effects.
Backend API/module effects must match exactly; never use a bare table or wildcard.
Use read_requirement_visuals if the current test needs more concrete data evidence.
Call record_database_review once per requirement even when no change is needed.
It returns the next requirement. After traversal you may revise an earlier review by ID.
Do not simulate a traversal in a single summary.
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
            AgentTool("read_requirement_visuals", "Read extracted screenshot evidence for one requirement when needed to resolve specific prerequisites.",
                {"type": "object", "properties": {"requirement_id": STRING}, "required": ["requirement_id"],
                    "additionalProperties": False}, self.read_visuals),
            AgentTool("finish_initial_plan", "Validate the initial ER/root-data design and start the requirement traversal.",
                empty, self.finish_initial_plan),
            AgentTool("record_database_review", "Record the current requirement decision and advance to the next node.",
                {"type": "object", "properties": REVIEW_FIELDS, "required": list(REVIEW_FIELDS), "additionalProperties": False},
                self.record_review),
            AgentTool("finish_database_plan", "Validate both designs after every requirement has been reviewed.",
                {"type": "object", "properties": {"summary": STRING}, "required": ["summary"], "additionalProperties": False},
                self.finish_database_plan)]

    def read_visuals(self, requirement_id):
        if not self.initialized:
            raise ValueError("Finish the initial plan before reading requirement-specific visual evidence")
        return {"visual_evidence": self.visuals.get(requirement_id, {})}

    def current_requirement(self):
        if self.cursor == len(self.nodes):
            return {"next_action": "Call finish_database_plan"}
        node = self.nodes[self.cursor]
        return {"position": self.cursor + 1, "total": len(self.nodes), "requirement": node,
            "source_tests": self.tests.get(node["id"], [])}

    def finish_initial_plan(self):
        if not self.initialized:
            self.ensure_complete()
            self.inserts.validate()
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
    from infrastructure.stages.backend.evidence import compile_evidence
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
    visual_path = arc_dir / "visual_analysis.json"
    analyzed = read_artifact(arc_dir, visual_path.name) if visual_path.is_file() else {}
    visuals = {}
    for node in nodes:
        description = node.get("description", {})
        if isinstance(description, dict):
            refs = [item.get("reference") for item in description.get("ui", []) if isinstance(item, dict)]
            visuals[node["id"]] = {ref: analyzed[ref] for ref in refs if ref in analyzed}
    evidence = compile_evidence(raw, input_dir)
    design_input = {"template_auth": contract(arc_dir.parent), "source_data": raw.get("data", []),
        "authorization": evidence.get("authorization", {}), "processes": evidence.get("processes", {})}
    signature = source_fingerprint({"version": "schema_insert_ir_v3_effects", "evidence": design_input,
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
    agent = DatabasePlanAgent(schema, sources, inserts, nodes, tests, visuals, persist=lambda: save_json(schema_path, schema))
    result = agent.run({"task": "Build initial schema and insertion IR, then review each requirement.", **design_input},
        max_turns=max_turns + 5 * len(nodes))
    save_json(arc_dir / "db_requirement_support.json", schema["requirement_support"])
    schema["er_design"].update(status="GREEN", summary=result["summary"])
    save_json(schema_path, schema)
    checkpoint(arc_dir.parent, task="Database design", action="Publish schema and reviewed insertion IR", status="GREEN",
        details={"entities": list(schema["entities"]), "reviewed": len(nodes), "insert_rows": len(inserts.document["rows"])})
    return schema
