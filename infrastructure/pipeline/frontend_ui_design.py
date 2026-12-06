"""Frontend UI Design Pipeline: Complete primitive generation.

This module orchestrates the two-phase UI primitive generation:
Phase 1: UI Framework Construction (global structure)
Phase 2: Obligation Propagation (data bindings)

Replaces the old frontend design flow with a primitive-first approach.
"""

from pathlib import Path

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.framework_builder import UIFrameworkBuilder
from infrastructure.stages.frontend.obligation_propagator import UIObligationPropagator
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


def design_frontend_ui(input_dir: Path, arc_dir: Path, console=None):
    """Main entry point for frontend UI design.

    Args:
        input_dir: Input directory containing requirements.yaml
        arc_dir: Arc directory for storing outputs
        console: Console for logging (optional)

    Returns:
        UI primitives dict with complete obligations
    """
    console = console or DemoConsole()

    console.show("=" * 80)
    console.show("Frontend UI Design | Starting")
    console.show("=" * 80)

    # Load inputs
    console.show("Frontend UI Design | Loading inputs")
    requirements = read_artifact(arc_dir, "requirements.json")
    schema = read_artifact(arc_dir, "db_schema.json")
    backend = read_artifact(arc_dir, "backend_design.json")

    tree = RequirementTree(requirements)
    console.show("Frontend UI Design | Inputs loaded",
                f"Requirements: {len(tree.leaves)} leaves, "
                f"DB Entities: {len(schema.get('entities', {}))}, "
                f"Backend APIs: {len(backend.get('apis', {}))}")

    # Phase 1: UI Framework Construction
    console.show("")
    console.show("=" * 80)
    console.show("Frontend UI Design | Phase 1: UI Framework Construction")
    console.show("=" * 80)

    model = TextModel(json_mode=True)
    builder = UIFrameworkBuilder(requirements, schema, backend, model, console)
    ui_framework = builder.build(arc_dir)

    # Save Phase 1 output
    save_json(arc_dir / "ui_framework.json", ui_framework)
    console.show("Frontend UI Design | Phase 1 Complete",
                f"Saved to: {arc_dir / 'ui_framework.json'}")

    validation = ui_framework.get("validation", {})
    if not validation.get("valid", False):
        console.show("Frontend UI Design | Phase 1 Validation FAILED",
                    f"Errors: {len(validation.get('errors', []))}")
        for error in validation.get("errors", [])[:5]:  # Show first 5 errors
            console.show("  - " + str(error))

        # Save validation report
        save_json(arc_dir / "ui_framework_validation.json", validation)

        # Decide whether to continue or stop
        if len(validation.get("errors", [])) > 10:
            console.show("Frontend UI Design | STOPPING due to too many errors")
            return {
                "status": "FAILED",
                "phase": "framework_construction",
                "ui_framework": ui_framework,
                "validation": validation
            }

    # Phase 2: Obligation Propagation
    console.show("")
    console.show("=" * 80)
    console.show("Frontend UI Design | Phase 2: Obligation Propagation")
    console.show("=" * 80)

    propagator = UIObligationPropagator(ui_framework, requirements, schema, backend, model, console)
    ui_primitives = propagator.propagate(arc_dir)

    # Save Phase 2 output (final primitives)
    save_json(arc_dir / "ui_primitives.json", ui_primitives)
    console.show("Frontend UI Design | Phase 2 Complete",
                f"Saved to: {arc_dir / 'ui_primitives.json'}")

    obligation_verification = ui_primitives.get("obligation_verification", {})
    console.show("Frontend UI Design | Obligation Verification",
                f"Satisfied: {obligation_verification.get('satisfied_count', 0)}/{obligation_verification.get('total_count', 0)} "
                f"({obligation_verification.get('satisfaction_rate', 0)*100:.1f}%)")

    if not obligation_verification.get("all_satisfied", False):
        console.show("Frontend UI Design | Obligation Issues Found",
                    f"Issues: {len(obligation_verification.get('issues', []))}")
        save_json(arc_dir / "ui_obligation_issues.json", obligation_verification["issues"])

    # Final summary
    console.show("")
    console.show("=" * 80)
    console.show("Frontend UI Design | Complete")
    console.show("=" * 80)

    stats = {
        "pages": len(ui_primitives.get("pages", {})),
        "elements": len(ui_primitives.get("elements", {})),
        "requirements": len(ui_primitives.get("requirements", {})),
        "elements_with_data": sum(1 for elem in ui_primitives.get("elements", {}).values()
                                   if elem.get("data"))
    }

    console.show("Frontend UI Design | Statistics",
                f"Pages: {stats['pages']}, "
                f"Elements: {stats['elements']}, "
                f"Requirements: {stats['requirements']}, "
                f"Elements with data: {stats['elements_with_data']}")

    # Save summary
    summary = {
        "status": "SUCCESS",
        "statistics": stats,
        "framework_validation": validation,
        "obligation_verification": obligation_verification
    }
    save_json(arc_dir / "ui_design_summary.json", summary)

    return ui_primitives


def main():
    """CLI entry point for testing."""
    import argparse

    parser = argparse.ArgumentParser(description="Generate frontend UI primitives")
    parser.add_argument("--input-dir", required=True, help="Input directory with requirements.yaml")
    parser.add_argument("--arc-dir", required=True, help="Arc directory for outputs")

    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    arc_dir = Path(args.arc_dir)

    if not input_dir.exists():
        print(f"Error: Input directory does not exist: {input_dir}")
        return 1

    if not arc_dir.exists():
        arc_dir.mkdir(parents=True, exist_ok=True)

    # Run the pipeline
    result = design_frontend_ui(input_dir, arc_dir)

    if result.get("status") == "FAILED":
        print("\nFrontend UI Design FAILED")
        return 1

    print("\nFrontend UI Design SUCCESS")
    return 0


if __name__ == "__main__":
    exit(main())
