"""Backend API design phase: decompose requirements into API primitives with obligation conservation."""

import hashlib
import json
from pathlib import Path

from infrastructure.stages.backend.context import load_context
from infrastructure.stages.backend.design_agent import BackendDesignAgent
from infrastructure.shared.models.text import TextModel, image_content
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'design_backend'


def design_backend(arc_dir: Path, pause=False, max_turns=30, *, input_dir=None):
    """Design backend APIs for all requirements with obligation-based verification.

    Args:
        arc_dir: Arc directory with database schema and requirements
        pause: Whether to pause at checkpoints
        max_turns: Maximum turns per requirement design
        input_dir: Optional input directory override

    Returns:
        Design report with status and primitives for each requirement
    """
    output = arc_dir.parent.resolve()
    console = DemoConsole(pause)

    # Load context: requirement tree and database schema with obligations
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

    # Prepare UI work if available
    ui_work_path = arc_dir / 'ui_work.json'
    if ui_work_path.is_file():
        console.show('Backend Design | UI work', 'Loading existing UI work assignments')
        ui_work = read_artifact(arc_dir, 'ui_work.json')
    else:
        console.show('Backend Design | UI work preparation',
                     'Analyzing requirements to identify frontend needs')
        ui_work = prepare_ui_work(arc_dir, input_dir or output, raw, tree, schema)

    # Initialize design report
    report = {
        'version': 'v1_obligation_based_design',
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

    # Check for previous design to support resumption
    previous_design_path = arc_dir / 'backend_design.json'
    if previous_design_path.is_file():
        previous = read_artifact(arc_dir, 'backend_design.json')
        console.show('Backend Design | Resume',
                     f"Found previous design with {len(previous.get('requirements', {}))} requirements")
        # TODO: Add smart resumption logic based on schema/obligation changes

    # Design APIs for each requirement
    for idx, rid in enumerate(tree.leaves, 1):
        console.show(
            f'Backend Design | {rid} ({idx}/{len(tree.leaves)})',
            f'Designing APIs with obligation conservation'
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
        from infrastructure.stages.backend.context import requirement_context
        req_context = requirement_context(tree, rid)

        # Find images for this requirement
        requirement_images = []
        req_node = tree.raw.get(rid, {})
        description = req_node.get("description", {})

        if isinstance(description, dict):
            # Check for image and ui fields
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

        # Create and run design agent
        try:
            agent = BackendDesignAgent(
                requirement_id=rid,
                requirement=req_context,
                schema=schema,
                max_turns=max_turns,
                model=TextModel(json_mode=False)
            )

            result = agent.run(task, console=console, max_turns=max_turns)

            # Save result
            report['requirements'][rid] = result

            if result['status'] == 'COMPLETE':
                report['summary']['completed'] += 1
                console.show(
                    f'Backend Design | {rid} - COMPLETE',
                    f"Designed {len(result['primitives'])} APIs"
                )
            else:
                report['summary']['failed'] += 1
                console.show(
                    f'Backend Design | {rid} - INCOMPLETE',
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


def load_backend_design(arc_dir: Path) -> dict:
    """Load completed backend design from arc directory.

    Returns:
        Design report with primitives for each requirement
    """
    design_path = arc_dir / 'backend_design.json'
    if not design_path.is_file():
        raise ValueError(f"Backend design not found at {design_path}")

    design = read_artifact(arc_dir, 'backend_design.json')

    if design.get('status') not in ('COMPLETE', 'PARTIAL'):
        raise ValueError(f"Backend design status is {design.get('status')}, expected COMPLETE or PARTIAL")

    return design


def get_requirement_primitives(design: dict, requirement_id: str) -> list[dict]:
    """Get API primitives for a specific requirement.

    Args:
        design: Backend design report
        requirement_id: Requirement ID

    Returns:
        List of API primitives for the requirement
    """
    req_design = design['requirements'].get(requirement_id)
    if not req_design:
        raise ValueError(f"No design found for requirement {requirement_id}")

    if req_design['status'] != 'COMPLETE':
        raise ValueError(f"Design for {requirement_id} is not complete: {req_design.get('status')}")

    return req_design['primitives']
