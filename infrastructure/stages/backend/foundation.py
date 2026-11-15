"""Publish business evidence alongside the optional scaffold authentication contract."""

from infrastructure.utils.files import read_artifact, save_json
from infrastructure.stages.backend.evidence import compile_evidence


def design_backend_foundation(input_dir, arc_dir, pause=False, max_attempts=10):
    """Keep legacy platform disabled; advertise template auth separately when mounted."""
    raw = read_artifact(arc_dir, "requirements.json")
    if not (arc_dir / "db_schema.json").is_file():
        raise ValueError("Run build_db_schema before backend design")
    evidence = compile_evidence(raw, input_dir)
    save_json(arc_dir / "backend_evidence.json", evidence)
    from infrastructure.shared.project.authentication import contract
    authentication = contract(arc_dir.parent)
    plan = {"enabled": False, "identity_model": "source_driven", 'template_auth': authentication,
        "implementation_notes": [{"instruction":
            "Derive identity, user types, authentication, authorization and workflows from source evidence. "
            "Implement required shared modules and real endpoints against the existing designed schema. "
            + ("Use the editable authentication reference as a starting point; requirements and actual schema/API design take precedence."
                if authentication['enabled'] else "No fixed platform tables, default accounts or identity endpoints are provided.")}]}
    save_json(arc_dir / "backend_foundation.json", plan)
    return {"status": "GREEN", **plan}
