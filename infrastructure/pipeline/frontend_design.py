"""Frontend Design Stage: Generate UI primitives with obligations.

This stage replaces the old coupled design+implementation approach with
a pure primitive generation phase that outputs UI elements with their
data-flow obligations before any code generation.
"""

from pathlib import Path

from infrastructure.config import load_compiler_config
from infrastructure.pipeline.backend_design import load_backend_design
from infrastructure.stages.backend.primitive_links import CONTRACT_FIELDS
from infrastructure.stages.frontend.backend_api_sources import BackendApiSources

from infrastructure.stages.frontend.framework_builder import UIFrameworkBuilder
from infrastructure.stages.frontend.obligation_propagator import UIObligationPropagator
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole
from infrastructure.stages.requirements.tree import RequirementTree


def design_frontend(arc_dir: Path, pause: bool = False):
    """Frontend design stage: Generate UI primitives with obligations.

    This is a three-phase process:
    Phase 1: UI Framework Construction - Build global UI structure
    Phase 2: Obligation Propagation - Assign data-flow obligations
    Phase 3: Trigger Design - Link ordered actions to APIs and steps

    Args:
        arc_dir: Arc directory containing design inputs and outputs
        pause: Whether to pause after displays

    Returns:
        Stage result dict with status and statistics
    """
    console = DemoConsole(pause=pause)

    console.show("Frontend Design | UI Primitive Generation", "Starting three-phase design process")

    try:
        # Load inputs
        console.show("Frontend Design | Loading inputs", "Reading requirements, schema, and backend design")
        requirements = read_artifact(arc_dir, "requirements.json")
        schema = (read_artifact(arc_dir, "db_schema.json") if (arc_dir / "db_schema.json").is_file()
                  else {"entities": {}, "requirement_support": {}, "status": "PARTIAL"})
        backend_design = load_backend_design(arc_dir)

        # Convert backend_design to the format expected by frontend stages
        backend = {
            "apis": {},
            "inherited_obligations": {rid: review.get("inherited_obligations", {})
                                      for rid, review in schema.get("requirement_support", {}).items()},
            "step_obligations": {rid: review["step_obligations"]
                                 for rid, review in schema.get("requirement_support", {}).items()
                                 if "step_obligations" in review},
            "requirements": {},
            "diagnostics": []
        }

        # Extract primitives from backend_design and build the apis dict
        for rid, design_entry in backend_design.get("requirements", {}).items():
            if design_entry.get("status") in ["COMPLETE", "PARTIAL"]:
                if design_entry["status"] == "PARTIAL":
                    backend["diagnostics"].append({"type": "partial_api_design", "requirement": rid,
                        "error": "API effects may be unknown. Rely on confirmed contract fields only."})
                primitives = design_entry.get("primitives", [])
                api_ids = []
                for primitive in primitives:
                    prim_id = primitive.get("id")
                    if prim_id and primitive.get("type") == "api":
                        previous = backend["apis"].get(prim_id)
                        if previous and any(previous.get(key) != primitive.get(key) for key in CONTRACT_FIELDS):
                            backend["diagnostics"].append({"type": "api_contract_conflict", "requirement": rid,
                                "api_id": prim_id, "error": "Conflicting requirement-owned API contracts; inspect backend implementation."})
                        backend["apis"].setdefault(prim_id, primitive)
                        api_ids.append(prim_id)
                backend["requirements"][rid] = api_ids

        console.show("Frontend Design | Backend APIs loaded",
                    f"Loaded {len(backend['apis'])} API primitives from backend design")

        sources = BackendApiSources(arc_dir.parent)
        backend["implementations"] = {aid: sources.locate(aid, [{"primitive": primitive}])
                                      for aid, primitive in backend["apis"].items()}
        tree = RequirementTree(requirements)
        console.show("Frontend Design | Inputs loaded",
                    f"Requirements: {len(tree.leaves)} leaves, "
                    f"DB Entities: {len(schema.get('entities', {}))}, "
                    f"Backend APIs: {len(backend.get('apis', {}))}")

        # Phase 1: UI Framework Construction
        console.show("Frontend Design | Phase 1: UI Framework Construction", "Building global UI structure")

        model = TextModel(json_mode=True)
        builder = UIFrameworkBuilder(requirements, schema, backend, arc_dir, model, console)
        ui_framework = builder.build(arc_dir)

        # Save Phase 1 output
        save_json(arc_dir / "ui_framework.json", ui_framework)
        console.show("Frontend Design | Phase 1 Complete",
                    f"Saved to: {arc_dir / 'ui_framework.json'}")

        validation = ui_framework.get("validation", {})
        save_json(arc_dir / "ui_framework_validation.json", validation)
        if not validation.get("valid", False):
            console.show("Frontend Design | Phase 1 Validation WARNINGS",
                        f"Errors: {len(validation.get('errors', []))}")
            for error in validation.get("errors", [])[:5]:  # Show first 5 errors
                console.show("Validation Error", "  - " + str(error))

            # For now, continue even with errors (they might be minor)
            # Severe errors will cause Phase 2 to fail

        # Phase 2: Obligation Propagation
        console.show("Frontend Design | Phase 2: Obligation Propagation", "Propagating data-flow obligations")

        propagator = UIObligationPropagator(ui_framework, requirements, schema, backend, model, console)
        ui_primitives = propagator.propagate(arc_dir, batch_size=load_compiler_config().ui_binding_batch_size)

        # Save Phase 2 output (final primitives)
        save_json(arc_dir / "ui_primitives.json", ui_primitives)
        obligation_verification = ui_primitives["obligation_verification"]
        framework_failures = ui_framework.get("proposal_failures", {})
        pending_navigation = [issue for issue in validation.get("warnings", []) if issue["type"] == "pending_menu_target"]
        analysis_issues = [*framework_failures.values(), *pending_navigation,
                           *ui_primitives["analysis_issues"], *backend["diagnostics"]]
        console.show("Frontend Design | Phase 2 Complete" if not analysis_issues
                     else "Frontend Design | Phase 2 Warnings", f"Saved to: {arc_dir / 'ui_primitives.json'}")
        console.show("Frontend Design | Obligation Verification",
                     obligation_verification["status"])

        save_json(arc_dir / "ui_obligation_issues.json", obligation_verification["issues"])

        # Legacy compatibility: Save ui_design.json for stages that expect it
        # (This can be removed once all stages are updated)
        legacy_ui_design = {
            "pages": ui_primitives.get("pages", {}),
            "elements": ui_primitives.get("elements", {}),
            "requirements": ui_primitives.get("requirements", {})
        }
        if ui_primitives.get("app_shell"):
            legacy_ui_design["app_shell"] = ui_primitives["app_shell"]
        save_json(arc_dir / "ui_design.json", legacy_ui_design)

        # Phase 3: Trigger Design (NEW)
        console.show("Frontend Design | Phase 3: Trigger Design", "Designing interaction triggers")

        from infrastructure.stages.frontend.trigger_designer import TriggerDesigner
        from infrastructure.stages.frontend.trigger_primitives import verify_obligation_conservation

        designer = TriggerDesigner(ui_primitives, requirements, schema, backend, model, console)
        trigger_framework = designer.design(arc_dir)

        # Save trigger framework
        save_json(arc_dir / "trigger_primitives.json", trigger_framework)
        trigger_validation = trigger_framework.get("validation", {})
        console.show("Frontend Design | Phase 3 Complete" if trigger_validation.get("valid") else "Frontend Design | Phase 3 Failed",
                    f"Saved trigger report to: {arc_dir / 'trigger_primitives.json'}")
        if not trigger_validation.get("valid", False):
            console.show("Frontend Design | Trigger Validation Errors",
                        f"Errors: {len(trigger_validation.get('errors', []))}")
            for error in trigger_validation.get("errors", [])[:5]:
                console.show("Trigger Validation Error", "  - " + str(error))

        trigger_verification = verify_obligation_conservation(trigger_framework, backend, tree)
        console.show("Frontend Design | Trigger Obligation Verification",
                     trigger_verification["status"])

        save_json(arc_dir / "trigger_obligation_issues.json", trigger_verification["issues"])

        # Legacy compatibility: Save trigger_design.json
        legacy_trigger_design = {
            "triggers": trigger_framework.get("triggers", {}),
            "requirements": trigger_framework.get("requirements", {}),
            "steps": trigger_framework.get("steps", {})
        }
        save_json(arc_dir / "trigger_design.json", legacy_trigger_design)

        stats = {
            "pages": len(ui_primitives.get("pages", {})),
            "elements": len(ui_primitives.get("elements", {})),
            "triggers": len(trigger_framework.get("triggers", {})),
            "requirements": len(ui_primitives.get("requirements", {})),
            "elements_with_data": sum(1 for elem in ui_primitives.get("elements", {}).values()
                                       if elem.get("data")),
            "api_actions": trigger_validation.get("stats", {}).get("api_actions", 0),
            "ui_actions": trigger_validation.get("stats", {}).get("ui_actions", 0)
        }
        if batches := ui_primitives.get("binding_batches"):
            stats["binding_batches"] = batches
            console.show("Frontend Design | UI binding batches",
                         f"{batches['pairs']} pairs attempted, {batches['accepted_leaves']} leaves accepted, "
                         f"{batches['fallback_leaves']} leaves retried individually")

        console.show("Frontend Design | Statistics",
                    f"Pages: {stats['pages']}, "
                    f"Elements: {stats['elements']}, "
                    f"Triggers: {stats['triggers']}, "
                    f"Requirements: {stats['requirements']}, "
                    f"Elements with data: {stats['elements_with_data']}, "
                    f"API actions: {stats['api_actions']}, "
                    f"UI actions: {stats['ui_actions']}")

        assigned_elements = {eid for rid in tree.leaves for eid in ui_primitives["requirements"].get(rid, [])}
        has_requirement_route = any(
            page.get("route") and page.get("root") in assigned_elements
            and ui_primitives["elements"].get(page["root"], {}).get("type") == "page"
            for page in ui_primitives["pages"].values()
        )
        usable_framework = validation.get("valid") and has_requirement_route
        passed = (usable_framework and trigger_validation.get("valid") and not analysis_issues
                  and obligation_verification["all_satisfied"] and trigger_verification["all_satisfied"])
        if passed:
            status = "GREEN"
            console.show("Frontend Design | Complete", "Design artifacts passed validation")
        elif usable_framework:
            status = "READY_WITH_WARNINGS"
            console.show("Frontend Design | Ready with warnings",
                         "Published usable primitives and unresolved obligations for implementation")
        else:
            status = "COMPLETED_WITH_FAILURES"
            reason = (f"UI framework validation found {len(validation.get('errors', []))} errors. "
                      "See .arc/ui_framework_validation.json." if not validation.get("valid") else
                      "No route root is assigned to a leaf requirement.")
            console.show("Frontend Design | Failed", reason)
        summary = {
            "status": status,
            "statistics": stats,
            "framework_validation": validation,
            "obligation_verification": obligation_verification,
            "analysis_issues": analysis_issues,
            "trigger_validation": trigger_validation,
            "trigger_verification": trigger_verification,
            "outputs": {
                "ui_framework": "ui_framework.json",
                "ui_primitives": "ui_primitives.json",
                "trigger_primitives": "trigger_primitives.json",
                "ui_design": "ui_design.json (legacy)",
                "trigger_design": "trigger_design.json (legacy)"
            }
        }
        save_json(arc_dir / "frontend_design.json", summary)

        # Return result for compiler
        return {
            "status": summary["status"],
            "statistics": stats,
            "verification": {
                "framework_validation": validation,
                "obligation_verification": obligation_verification,
                "analysis_issues": analysis_issues,
                "trigger_validation": trigger_validation,
                "trigger_verification": trigger_verification,
            },
        }

    except FileNotFoundError as e:
        console.show("Frontend Design | ERROR", f"Required input file not found: {e}")
        return {
            "status": "FAILED",
            "error": f"Required input file not found: {e}",
            "error_type": "FileNotFoundError"
        }

    except Exception as e:
        console.show("Frontend Design | ERROR", f"Unexpected error: {e}")
        import traceback
        return {
            "status": "FAILED",
            "error": str(e),
            "error_type": type(e).__name__,
            "traceback": traceback.format_exc()
        }
