"""Backend API design phase with external verification loop."""

import json
from pathlib import Path

from infrastructure.stages.backend.context import load_context, requirement_context
from infrastructure.stages.backend.design_agent import BackendDesignAgent
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'design_backend'
MAX_FIX_ITERATIONS = 5  # Maximum verification-fix cycles


def design_backend(arc_dir: Path, pause=False, max_turns=30, *, input_dir=None):
    """Design backend APIs for all requirements with obligation-based verification.

    This function implements the external verification loop:
    1. Agent designs primitives
    2. Program verifies obligation conservation
    3. If fails, agent fixes based on verification report
    4. Repeat until success or max iterations

    Args:
        arc_dir: Arc directory with database schema and requirements
        pause: Whether to pause at checkpoints
        max_turns: Maximum turns per design/fix pass
        input_dir: Optional input directory override

    Returns:
        Design report with status and primitives for each requirement
    """
    output = arc_dir.parent.resolve()
    console = DemoConsole(pause)

    # Load context
    console.show('Backend Design | Loading context',
                 'Loading requirement tree, database schema, and obligations')
    tree, schema = load_context(arc_dir)
    raw = read_artifact(arc_dir, 'requirements.json')

    # Load compressed images
    compressed_images_path = arc_dir / 'compressed_images.json'
    compressed_images = {}
    if compressed_images_path.is_file():
        compressed_images = read_artifact(arc_dir, 'compressed_images.json')
        console.show('Backend Design | Images',
                     f'Loaded {len(compressed_images)} compressed images')

    # Initialize design report
    report = {
        'version': 'v2_external_verification',
        'stage': STAGE,
        'status': 'DESIGNING',
        'requirements': {},
        'order': tree.leaves,
        'summary': {
            'total': len(tree.leaves),
            'completed': 0,
            'failed': 0
        }
    }

    # Design APIs for each requirement
    for idx, rid in enumerate(tree.leaves, 1):
        console.show(
            f'Backend Design | {rid} ({idx}/{len(tree.leaves)})',
            f'Designing primitives with external verification loop'
        )

        # Check for database design errors
        if rid in tree.database_design_errors:
            report['requirements'][rid] = {
                'status': 'SKIPPED',
                'error': tree.database_design_errors[rid]
            }
            report['summary']['failed'] += 1
            console.show(
                f'Backend Design | {rid} - SKIPPED',
                f"Database design error: {tree.database_design_errors[rid]}"
            )
            continue

        # Get requirement context
        req_context = requirement_context(tree, rid)

        # Find images for this requirement
        requirement_images = []
        req_node = tree.raw.get(rid, {})
        description = req_node.get("description", {})

        if isinstance(description, dict):
            for field in ("image", "ui"):
                entries = description.get(field, [])
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict):
                            reference = entry.get("reference", "")
                            if reference in compressed_images:
                                img_data = compressed_images[reference]
                                requirement_images.append({
                                    "reference": reference,
                                    "mime": img_data["mime"],
                                    "data": img_data["data"],
                                    "name": entry.get("name", "")
                                })

        # Build design task
        task = {
            'requirement': req_context,
            'images': requirement_images
        }

        # Run design with verification loop
        try:
            result = design_requirement_with_verification(
                rid, req_context, schema, task, console, max_turns
            )
            report['requirements'][rid] = result

            if result['status'] == 'COMPLETE':
                report['summary']['completed'] += 1
                console.show(
                    f'Backend Design | {rid} - COMPLETE',
                    f"Designed {len(result['primitives'])} primitives after {result['iterations']} iteration(s)"
                )
            else:
                report['summary']['failed'] += 1
                console.show(
                    f'Backend Design | {rid} - FAILED',
                    result.get('error', 'Unknown error')
                )

        except Exception as error:
            report['requirements'][rid] = {
                'status': 'ERROR',
                'error': str(error)
            }
            report['summary']['failed'] += 1
            console.show(
                f'Backend Design | {rid} - ERROR',
                str(error)
            )

        # Save checkpoint after each requirement
        save_json(arc_dir / 'backend_design.json', report)

    # Finalize report
    report['status'] = 'COMPLETE' if report['summary']['failed'] == 0 else 'PARTIAL'
    save_json(arc_dir / 'backend_design.json', report)

    console.show(
        'Backend Design | Complete',
        f"Designed APIs for {report['summary']['completed']}/{report['summary']['total']} requirements"
    )

    return report


def design_requirement_with_verification(
    requirement_id: str,
    requirement: dict,
    schema: dict,
    task: dict,
    console: DemoConsole,
    max_turns: int
) -> dict:
    """Design one requirement with external verification loop.

    Args:
        requirement_id: Requirement ID
        requirement: Requirement context
        schema: Database schema
        task: Design task with images
        console: Console for progress
        max_turns: Max turns per design/fix pass

    Returns:
        {
            "status": "COMPLETE" | "INCOMPLETE",
            "primitives": [...],
            "iterations": int,
            "verification_history": [...]
        }
    """
    agent = BackendDesignAgent(
        requirement_id=requirement_id,
        requirement=requirement,
        schema=schema,
        max_turns=max_turns,
        model=TextModel(json_mode=False)
    )

    verification_history = []

    # Phase 1: Initial design
    console.show(
        f'Backend Design | {requirement_id} - Initial Design',
        'Agent designing primitives...'
    )

    design_result = agent.design(task, max_turns=max_turns)

    if not design_result["completed"]:
        return {
            "status": "INCOMPLETE",
            "error": design_result.get("error", "Design did not complete"),
            "iterations": 1,
            "verification_history": []
        }

    # Phase 2: Verification loop
    for iteration in range(1, MAX_FIX_ITERATIONS + 1):
        console.show(
            f'Backend Design | {requirement_id} - Verification {iteration}',
            'Program verifying obligation conservation...'
        )

        # External verification by program
        verification = agent.primitives.verify_obligations()
        verification_history.append({
            "iteration": iteration,
            "satisfied": verification["satisfied"],
            "primitives_count": len(agent.primitives.primitives)
        })

        if verification["satisfied"]:
            console.show(
                f'Backend Design | {requirement_id} - Verified',
                f'Obligation conservation satisfied after {iteration} iteration(s)'
            )
            return {
                "status": "COMPLETE",
                "requirement_id": requirement_id,
                "primitives": design_result["primitives"],
                "iterations": iteration,
                "verification_history": verification_history
            }

        # Verification failed - provide feedback to agent for fix
        console.show(
            f'Backend Design | {requirement_id} - Fix Attempt {iteration}',
            f'Verification failed, agent fixing issues...'
        )

        fix_result = agent.fix(verification, max_turns=max_turns)

        if not fix_result["completed"]:
            return {
                "status": "INCOMPLETE",
                "error": f"Fix iteration {iteration} did not complete: {fix_result.get('error')}",
                "iterations": iteration,
                "verification_history": verification_history,
                "last_verification": verification
            }

        # Update design_result with fixed primitives for next verification
        design_result["primitives"] = fix_result["primitives"]

    # Max iterations reached without success
    final_verification = agent.primitives.verify_obligations()
    return {
        "status": "INCOMPLETE",
        "error": f"Failed to satisfy obligation conservation after {MAX_FIX_ITERATIONS} fix iterations",
        "iterations": MAX_FIX_ITERATIONS + 1,
        "verification_history": verification_history,
        "last_verification": final_verification,
        "primitives": design_result["primitives"]  # Include partial design
    }


def load_backend_design(arc_dir: Path) -> dict:
    """Load completed backend design from arc directory."""
    design_path = arc_dir / 'backend_design.json'
    if not design_path.is_file():
        raise ValueError(f"Backend design not found at {design_path}")

    design = read_artifact(arc_dir, 'backend_design.json')

    if design.get('status') not in ('COMPLETE', 'PARTIAL'):
        raise ValueError(f"Backend design status is {design.get('status')}, expected COMPLETE or PARTIAL")

    return design


def get_requirement_primitives(design: dict, requirement_id: str) -> list[dict]:
    """Get primitives for a specific requirement."""
    req_design = design['requirements'].get(requirement_id)
    if not req_design:
        raise ValueError(f"No design found for requirement {requirement_id}")

    if req_design['status'] != 'COMPLETE':
        raise ValueError(f"Design for {requirement_id} is not complete: {req_design.get('status')}")

    return req_design['primitives']
