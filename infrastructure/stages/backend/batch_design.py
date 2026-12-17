"""Build grouped backend proposals using the existing native design records."""

from copy import copy, deepcopy

from infrastructure.shared.agent.design_repairs import MAX_DESIGN_REPAIRS
from infrastructure.stages.backend.context import design_context
from infrastructure.stages.backend.primitive_completion_agent import (
    AUTHORIZATION_INSTRUCTION, COMPLETION_PROPOSAL, PrimitiveCompletionAgent,
)
from infrastructure.stages.backend.primitive_declaration_agent import OPERATION_COVERAGE, PrimitiveDeclarationAgent
from infrastructure.stages.backend.primitive_links import ROUTE_RULES
from infrastructure.stages.backend.primitive_obligation_verifier import verify_primitive_obligations
from infrastructure.stages.obligations import BACKEND_RULES, schema_context, schema_inventory
from infrastructure.stages.requirements.batches import request_proposals


DECLARATION_PROPOSAL = OPERATION_COVERAGE + """
Declare the backend APIs and database accesses required by each leaf. Use stable
api-{domain}-{action} and db-{entity}-{action} IDs. HTTP signatures must be METHOD /path.
Cover data_actions, description-only behavior and every step's persisted effects. available_apis
maps existing IDs to [owner, signature]. Keep one ID per operation and only reuse
an operation when its actual behavior supports the requirement.
Return an object per leaf with only these optional lists:
- api: records with primitive_id, signature (method and path), read_fields, write_fields, callees.
- db_access: records with primitive_id, signature, read_fields, write_fields, callers.
- reuse: records with requirement_id (owner) and primitive_id. This imports the
  primitive and its callees, preserving their IDs. Use accepted IDs or IDs declared
  by an earlier member of this batch. Declare shared operations once, then reuse them.
An empty object means this leaf genuinely needs no backend operations. Keep distinct
behavior when two operations happen to use the same fields. Use the canonical schema.
Group projections and joins of a single operation. Declare each shared database
operation once with its callers. Keep distinct scopes and transitions separate.
Before returning, check EACH leaf independently. Every requirement_obligation field
is direct, including identity and scope fields. Cover each read/write in an API and
its actual DB callee. Each API's effects equal the union of its callees' effects.
Keep IDs stable for later leaves. Use only earlier IDs in reuse.
"""


def backend_proposals(model, tree, schema, links, members, images_for, *, complete=False):
    tasks = {}
    effects = []
    # An ID/signature index permits cross-batch reuse without embedding all contracts.
    available = {}
    if not complete:
        for row in links.iter_recall_records():
            primitive = row["primitive"]
            if primitive["type"] == "api":
                available.setdefault(primitive["id"], [row["requirement_id"], primitive["signature"]])
    for rid in members:
        if rid in tree.database_design_errors:
            continue
        entry = links.design["requirements"].get(rid, {})
        declarations = entry.get("primitives", [])
        if complete and (entry.get("status") not in {"PRIMITIVES_DECLARED", "COMPLETE"} or not declarations):
            continue
        source = design_context(tree, rid)
        images = images_for(rid)
        options = dict(images=images, links=links, model=model)
        effects.extend([source["db_obligation"], *source["inherited_obligations"].values()])
        effects.extend(item["data_obligation"] for item in declarations if "data_obligation" in item)
        if complete:
            agent = PrimitiveCompletionAgent(rid, source, schema, declarations, **options)
            task = agent.build_user_prompt({}, include_schema=False)
        else:
            agent = PrimitiveDeclarationAgent(rid, source, schema, **options)
            task = agent.declaration_input(include_schema=False)
            if images:
                task["_images"] = images
            if available:
                task["available_apis"] = available
        task.pop("instructions")
        task.pop("task")
        for key in ("id", "name", "ancestor_context"):
            task["requirement"].pop(key, None)
        tasks[rid] = task
    if len(tasks) < 2:
        return {}
    inventory = schema_inventory(schema, {}, [{"data_obligation": effect} for effect in effects])
    shared_schema = schema_context("database_schema", inventory)
    for task in tasks.values():
        task.update(shared_schema)

    prompt = ROUTE_RULES + DECLARATION_PROPOSAL
    if complete:
        prompt = COMPLETION_PROPOSAL + """
For an unchanged stored contract or a primitive completed earlier in this batch,
list its local ID in reuse. Omit that record from completions. Example:
{"completions":[],"reuse":["api-orders-list","db-orders-list"]}.
"""
        if any(task.get("authorization_matrix") for task in tasks.values()):
            prompt += "For leaves with authorization_matrix: " + AUTHORIZATION_INSTRUCTION
    results = request_proposals(
        model, BACKEND_RULES + prompt + """
Only attached images are visible. Match their leaf ID prefixes to the requirement.
If a leaf needs an image not attached, a contract lookup or a correction to existing primitives,
return null for just that leaf so its native tools can resolve it. Never guess.
""", tree, tasks,
        shared_fields=("database_schema", "field_metadata_defaults", "schema_encoding",
                       "authorization_matrix", "inherited_obligations", "available_apis"),
        text_limit=150_000,
    )
    if not complete and results and MAX_DESIGN_REPAIRS:
        repair_batch_effects(model, tree, schema, links, tasks, results)
    return results


def repair_batch_effects(model, tree, schema, links, tasks, results):
    """One optional joint correction for independent field omissions, before publication."""
    local = copy(links)
    owners = dict(links.design["requirements"])
    local.design = {**links.design, "requirements": owners}
    repairs = {}
    for rid, task in tasks.items():
        proposal = results.get(rid)
        if not proposal:
            continue
        agent = PrimitiveDeclarationAgent(rid, {}, schema, model=model, links=local)
        try:
            apply_declaration(agent, proposal)
            primitives = agent.get_primitives()
            check = verify_primitive_obligations(task["requirement_obligation"], primitives)
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # The normal per-leaf path handles malformed or stale references.
        owners[rid] = {"primitives": primitives}
        if check["passed"]:
            continue
        differences = {pid: {k: v for k, v in row.items() if k != "passed"}
                       for pid, row in check["api_checks"].items() if not row["passed"]}
        if (any(row["unknown_callees"] for row in differences.values()) or
                not proposal.get("api") or not proposal.get("db_access")):
            continue
        repairs[rid] = {"requirement": task["requirement"], "draft": proposal,
                        "missing": check["requirement_check"]["missing_in_apis"], "api_differences": differences}
    if len(repairs) < 2:
        return
    fixes = request_proposals(model, BACKEND_RULES + """
Correct all reported omissions in one response. For each leaf return only additions
by local primitive ID, e.g. {"api-get":{"read":["item.name"]},"db-get":{"read":["item.name"]}}.
Use only read and write arrays of fields from missing or api_differences. Choose the
actual responsible API and its callees. Never add unsupported access, change IDs,
or edit reused primitives. If a link, removal or redesign is needed return null.
""", tree, repairs, text_limit=150_000)
    for rid, issue in repairs.items():
        changes = (fixes or {}).get(rid)
        if not isinstance(changes, dict) or not changes:
            continue
        candidate = deepcopy(results[rid])
        rows = {r["primitive_id"]: r for kind in ("api", "db_access") for r in candidate.get(kind, [])}
        if changes.keys() - rows.keys():
            continue
        effects = [issue["missing"], *(row[key] for row in issue["api_differences"].values()
                                     for key in ("missing_in_callees", "extra_in_callees"))]
        allowed = {mode: {f for effect in effects for f in effect[mode]} for mode in ("read", "write")}
        try:
            for pid, delta in changes.items():
                if not isinstance(delta, dict) or delta.keys() - allowed.keys():
                    raise ValueError("Invalid correction")
                for mode, fields in delta.items():
                    if not isinstance(fields, list) or set(fields) - allowed[mode]:
                        raise ValueError("Unreported effect")
                    key = mode + "_fields"
                    rows[pid][key] = list(dict.fromkeys([*rows[pid][key], *fields]))
            agent = PrimitiveDeclarationAgent(rid, {}, schema, model=model, links=local)
            apply_declaration(agent, candidate)
            if verify_primitive_obligations(tasks[rid]["requirement_obligation"], agent.get_primitives())["passed"]:
                results[rid] = candidate
                owners[rid] = {"primitives": agent.get_primitives()}
        except (ValueError, KeyError, TypeError, AttributeError):
            continue  # Preserve the original draft and all per-leaf validation.


def apply_declaration(agent, proposal):
    """Apply a leaf proposal using the same validators and reuse tool as native calls."""
    tools = {tool.name: tool.handler for tool in agent.build_tools()}
    records = {"api": "declare_api_primitive", "db_access": "declare_db_access_primitive",
               "reuse": "reuse_backend_primitive"}
    if not isinstance(proposal, dict) or proposal.keys() - records.keys():
        raise ValueError("Invalid grouped declaration")
    seen = set()
    for group, tool in records.items():
        rows = proposal.get(group, [])
        if not isinstance(rows, list):
            raise ValueError(f"{group} must be a list")
        if rows and tool not in tools:
            raise ValueError(f"{group} is unavailable for this requirement")
        for row in rows:
            pid = row["primitive_id"]
            if pid in seen:
                raise ValueError(f"Duplicate batch declaration for {pid}")
            seen.add(pid)
            result = tools[tool](**row)
            if group == "reuse" and (set(result["primitive_ids"]) - {pid}) & seen:
                raise ValueError(f"Reuse of {pid} would replace an explicit declaration")
