"""Resolve the requirement tree, database symbols, and requirement obligations."""

from pathlib import Path
from infrastructure.stages.backend.evidence import load_evidence, scoped_evidence
from infrastructure.shared.project.authorization_matrix import MATRIX_MODULE, catalog_global_roles

from infrastructure.stages.database.obligations.records import check_symbols, normalize_inference
from infrastructure.utils.files import read_artifact

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.requirements.data import load_data, data_context


def load_context(arc_dir: Path, *, validate_seeds=True):
    """Load original evidence and implemented schema, without an API contract artifact."""
    tree = RequirementTree(read_artifact(arc_dir, "requirements.json"))
    tree.backend_evidence = load_evidence(arc_dir)
    tree.validation_data = load_data(arc_dir)
    findings_path = arc_dir / "acceptance_findings.json"
    tree.acceptance_findings = []
    if findings_path.is_file():
        findings = read_artifact(arc_dir, findings_path.name)
        if findings.get("source_sha256") != tree.validation_data["source_sha256"]:
            raise ValueError("Independent acceptance findings belong to another source; review before reusing")
        for item in findings.get("items", []):
            if not item.get("requirements") or not set(item["requirements"]) <= set(tree.requirements) or not item.get("source_refs"):
                raise ValueError("Independent acceptance findings need known requirements and source references")
            if item.get("status") == "OPEN":tree.acceptance_findings.append(item)
    foundation_path = arc_dir / "backend_foundation.json"
    tree.backend_foundation = read_artifact(arc_dir, foundation_path.name) if foundation_path.is_file() else {"enabled":False}
    schema = (read_artifact(arc_dir, "db_schema.json") if (arc_dir / "db_schema.json").is_file()
              else {"entities": {}, "requirement_support": {}, "status": "PARTIAL"})
    tree.database_designs, tree.database_design_errors = database_design(schema, tree.leaves, tree.own_steps)
    tree.db_obligations = {"requirements": {rid: entry["obligation"] for rid, entry in tree.database_designs.items()}}
    tree.db_obligations["steps"] = {sid: effect for entry in tree.database_designs.values()
                                    for sid, effect in entry.get("step_obligations", {}).items()}
    # Only aggregate complete subtrees. A missing leaf must never look like zero effects.
    reqs = tree.db_obligations["requirements"]
    for rid in tree.postorder:
        children = tree.children[rid]
        if children and all(child in reqs for child in children):
            reqs[rid] = {mode: sorted({f for child in children for f in reqs[child][mode]})
                         for mode in ("read", "write")}
    return tree, schema


def database_design(schema, requirement_ids, step_ids=None):
    support = schema.get("requirement_support")
    if not isinstance(support, dict):
        support = {}
    selected, errors = {}, {}
    for rid in requirement_ids:
        entry = support.get(rid, {})
        obligation = entry.get("obligation") if isinstance(entry, dict) else None
        if not isinstance(obligation, dict) or not {"read", "write"} <= obligation.keys() or not entry.get("reason"):
            errors[rid] = f"{rid}: completed database artifacts lack a reviewed persistence decision or obligation"
            continue
        try:
            check_symbols([obligation], schema)
            direct = entry.get("direct_obligation", obligation)
            inherited = entry.get("inherited_obligations", {})
            if not isinstance(inherited, dict):
                raise ValueError("inherited_obligations must be an object")
            if "direct_obligation" in entry or "inherited_obligations" in entry:
                expected = ({"request_session": {"read": schema.get("request_session_read", []), "write": []}}
                            if entry.get("uses_request_session") else {})
                if "direct_obligation" not in entry or inherited != expected:
                    raise ValueError("Inherited effects must match the shared request session policy")
            check_symbols([direct, *inherited.values()], schema)
            for mode in ("read", "write"):
                combined = set(direct[mode]).union(*(effect[mode] for effect in inherited.values()))
                if combined != set(obligation[mode]):
                    raise ValueError(f"Direct and shared {mode} effects do not cover the published obligation")
            if "step_obligations" in entry and step_ids is not None:
                normalize_inference({"requirement": direct, "steps": entry["step_obligations"]}, step_ids[rid])
        except ValueError as error:
            errors[rid] = f"{rid}: invalid reviewed database obligation: {error}"
        else:
            selected[rid] = entry
    return selected, errors



def _source_context(tree, rid):
    review = getattr(tree, "database_designs", {}).get(rid, {})
    obligations = getattr(tree, "db_obligations", {})
    steps = obligations.get("steps", {})
    return {**tree.requirements[rid], "steps": [tree.steps[sid] for sid in tree.own_steps[rid]],
            "source_description": tree.raw[rid].get("description", ""),
            "db_obligation": review.get("direct_obligation", obligations.get("requirements", {}).get(rid, {})),
            "inherited_obligations": review.get("inherited_obligations", {}),
            "db_assumptions": review.get("assumptions", []),
            "step_db_obligations": {sid: steps[sid] for sid in tree.own_steps[rid] if sid in steps}}


def design_context(tree, rid):
    """Use only the current leaf and its parents, even when dependency evidence exists."""
    review = tree.database_designs.get(rid, {})
    return {**_source_context(tree, rid), "ancestor_context": tree.ancestor_context(rid),
            "data_actions": review.get("data_actions", []),
            "authorization_matrix": authorization_context(tree, rid)}


def requirement_context(tree, rid: str) -> dict:
    """Full implementation and test evidence."""
    return {**_source_context(tree, rid),
        **({} if getattr(tree, "backend_evidence", {}).get("enabled")
           else {"ancestor_context": tree.ancestor_context(rid)}),
        "validation_data": data_context(getattr(tree,"validation_data",{}),rid),
        "independent_acceptance_findings": [item for item in getattr(tree,"acceptance_findings",[]) if rid in item["requirements"]],
        "backend_evidence": scoped_evidence(getattr(tree,"backend_evidence",{}),rid),
        "authorization_matrix": authorization_context(tree, rid),
        "backend_foundation": getattr(tree,"backend_foundation",{"enabled":False})}


def authorization_context(tree, rid):
    """Expose local policy references alongside the system-wide source of authority."""
    evidence = getattr(tree, "backend_evidence", {})
    if not evidence.get("authorization"):
        return {}
    local = scoped_evidence(evidence, rid)
    authorization = local["authorization"]
    catalog = authorization["catalog"]
    return {
        "module": MATRIX_MODULE,
        "resources": [{"id": entry["id"], "name": entry.get("name")} for entry in catalog["resources"]],
        "actions": [{"id": entry["id"], "name": entry.get("name")} for entry in catalog["actions"]],
        "global_roles": catalog_global_roles(catalog),
        "requirement_policy_references": local["requirement"]["authorization"],
        "related_resource_policies": authorization["policies"],
        "instruction": (
            "The generated module evaluates the entire source matrix for every trusted principal. "
            "Local policy references identify resource/action usage and do not limit the module's roles. "
            "Use canonical resource and action IDs even for covered routes without local references."
        ),
    }
