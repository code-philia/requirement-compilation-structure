"""Frontend Design Stage: Generate UI primitives with obligations.

This stage replaces the old coupled design+implementation approach with
a pure primitive generation phase that outputs UI elements with their
data-flow obligations before any code generation.
"""

from pathlib import Path

from infrastructure.stages.frontend.framework_builder import UIFrameworkBuilder
from infrastructure.stages.frontend.obligation_propagator import UIObligationPropagator
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole
from infrastructure.stages.requirements.tree import RequirementTree


def design_frontend(arc_dir: Path, pause: bool = False):
    """Frontend design stage: Generate UI primitives with obligations.

    This is a two-phase process:
    Phase 1: UI Framework Construction - Build global UI structure
    Phase 2: Obligation Propagation - Assign data-flow obligations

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
        schema = read_artifact(arc_dir, "db_schema.json")
        backend_design = read_artifact(arc_dir, "backend_design.json")

        # Convert backend_design to the format expected by frontend stages
        backend = {
            "apis": {},
            "requirements": {},
            "diagnostics": []
        }

        # Extract primitives from backend_design and build the apis dict
        for rid, design_entry in backend_design.get("requirements", {}).items():
            if design_entry.get("status") in ["COMPLETE", "PARTIAL"]:
                primitives = design_entry.get("primitives", [])
                api_ids = []
                for primitive in primitives:
                    prim_id = primitive.get("id")
                    if prim_id and primitive.get("type") == "api":
                        backend["apis"][prim_id] = primitive
                        api_ids.append(prim_id)
                backend["requirements"][rid] = api_ids

        console.show("Frontend Design | Backend APIs loaded",
                    f"Loaded {len(backend['apis'])} API primitives from backend design")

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
        ui_primitives = propagator.propagate(arc_dir)

        # Save Phase 2 output (final primitives)
        save_json(arc_dir / "ui_primitives.json", ui_primitives)
        obligation_verification = ui_primitives.get("obligation_verification", {})
        console.show("Frontend Design | Phase 2 Complete" if obligation_verification.get("all_satisfied")
                     else "Frontend Design | Phase 2 Failed", f"Saved to: {arc_dir / 'ui_primitives.json'}")
        console.show("Frontend Design | Obligation Verification",
                    f"Satisfied: {obligation_verification.get('satisfied_count', 0)}/{obligation_verification.get('total_count', 0)} "
                    f"({obligation_verification.get('satisfaction_rate', 0)*100:.1f}%)")

        save_json(arc_dir / "ui_obligation_issues.json", obligation_verification["issues"])
        if not obligation_verification.get("all_satisfied", False):
            console.show("Frontend Design | Obligation Issues Found",
                        f"Issues: {len(obligation_verification.get('issues', []))}")

        # Legacy compatibility: Save ui_design.json for stages that expect it
        # (This can be removed once all stages are updated)
        legacy_ui_design = {
            "pages": ui_primitives.get("pages", {}),
            "elements": ui_primitives.get("elements", {}),
            "requirements": ui_primitives.get("requirements", {})
        }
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

        # Verify control-flow obligation conservation
        trigger_verification = verify_obligation_conservation(
            trigger_framework, ui_primitives, backend, requirements
        )
        console.show("Frontend Design | Trigger Obligation Verification",
                    f"Satisfied: {trigger_verification.get('satisfied_count', 0)}/{trigger_verification.get('total_count', 0)}")

        save_json(arc_dir / "trigger_obligation_issues.json", trigger_verification["issues"])
        if not trigger_verification.get("all_satisfied", False):
            console.show("Frontend Design | Trigger Obligation Issues",
                        f"Issues: {len(trigger_verification.get('issues', []))}")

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
        passed = all((usable_framework, trigger_validation.get("valid"),
                      obligation_verification.get("all_satisfied"), trigger_verification.get("all_satisfied")))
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
