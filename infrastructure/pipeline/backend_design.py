"""Backend API design phase with programmatic two-stage workflow.

Stage 1: Declare primitives per requirement
  - For each REQ: LLM declares API + DB Access primitives with signatures and obligations
  - Verify and fix obligations (up to budget)

Stage 2: Complete primitives
  - For each REQ: LLM adds Request/Response/Precondition/Postcondition to each primitive

Result: API and DB Access primitives with complete data-flow and control-flow obligations
"""

from pathlib import Path

from infrastructure.stages.backend.context import load_context, requirement_context
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'design_backend'
MAX_FIX_ITERATIONS = 5  # Maximum verification-fix cycles


def design_backend(arc_dir: Path, pause=False, *, input_dir=None):
    """Design backend with two-phase programmatic workflow.

    Args:
        arc_dir: Arc directory with database schema and requirements
        pause: Whether to pause at checkpoints
        input_dir: Optional input directory override

    Returns:
        Design report with primitives for each requirement
    """
    console = DemoConsole(pause)

    # Load context
    console.show('Backend Design | Loading',
                 'Loading requirements, schema, and obligations')
    tree, schema = load_context(arc_dir)

    # Load compressed images
    compressed_images_path = arc_dir / 'compressed_images.json'
    compressed_images = {}
    if compressed_images_path.is_file():
        compressed_images = read_artifact(arc_dir, 'compressed_images.json')
        console.show('Backend Design | Images',
                     f'Loaded {len(compressed_images)} compressed images')

    # Initialize report
    report = {
        'version': 'v3_two_phase_programmatic',
        'stage': STAGE,
        'status': 'DESIGNING',
        'requirements': {},
        'order': tree.leaves,
        'summary': {
            'total': len(tree.leaves),
            'primitives_declared': 0,
            'primitives_completed': 0,
            'failed': 0
        }
    }

    # PHASE 1: Declare primitives for all requirements
    console.show('Backend Design | Stage 1 - Declaration',
                 'Declaring primitives with signatures and obligations')

    for idx, rid in enumerate(tree.leaves, 1):
        console.show(
            f'Backend Design | Stage 1 - Declaration | {rid} ({idx}/{len(tree.leaves)})',
            'Declaring API and DB Access primitives'
        )

        # Check for database design errors
        if rid in tree.database_design_errors:
            report['requirements'][rid] = {
                'status': 'SKIPPED',
                'stage': 'declaration',
                'error': tree.database_design_errors[rid]
            }
            report['summary']['failed'] += 1
            continue

        # Get requirement context and images
        req_context = requirement_context(tree, rid)
        req_images = get_requirement_images(tree, rid, compressed_images)

        # Stage 1 - Declaration: Declare primitives
        try:
            declaration_result = declare_primitives(
                rid, req_context, schema, req_images, console
            )

            report['requirements'][rid] = declaration_result

            if declaration_result['status'] == 'PRIMITIVES_DECLARED':
                report['summary']['primitives_declared'] += 1
            else:
                report['summary']['failed'] += 1

        except Exception as error:
            report['requirements'][rid] = {
                'status': 'ERROR',
                'stage': 'declaration',
                'error': str(error)
            }
            report['summary']['failed'] += 1
            console.show(f'Backend Design | Stage 1 - Declaration | {rid} - ERROR', str(error))

        # Save checkpoint
        save_json(arc_dir / 'backend_design.json', report)

    console.show('Backend Design | Stage 1 - Declaration Complete',
                 f'Declared primitives for {report["summary"]["primitives_declared"]}/{report["summary"]["total"]} requirements')

    # PHASE 2: Complete primitives for all requirements
    console.show('Backend Design | Stage 2 - Completion',
                 'Completing primitives with Request/Response/Pre/Post conditions')

    for idx, rid in enumerate(tree.leaves, 1):
        req_entry = report['requirements'].get(rid, {})

        # Skip if Stage 1 - Declaration didn't complete
        if req_entry.get('status') != 'PRIMITIVES_DECLARED':
            console.show(
                f'Backend Design | Stage 2 - Completion | {rid} ({idx}/{len(tree.leaves)}) - SKIPPED',
                'Stage 1 - Declaration not completed'
            )
            continue

        console.show(
            f'Backend Design | Stage 2 - Completion | {rid} ({idx}/{len(tree.leaves)})',
            'Completing primitive details'
        )

        # Get context
        req_context = requirement_context(tree, rid)
        req_images = get_requirement_images(tree, rid, compressed_images)

        # Stage 2 - Completion: Complete primitives
        try:
            completion_result = complete_primitives(
                rid, req_context, schema, req_images,
                req_entry['primitives'],
                console
            )

            # Merge Stage 2 - Completion results
            req_entry.update(completion_result)

            if completion_result['status'] == 'COMPLETE':
                report['summary']['primitives_completed'] += 1
                console.show(
                    f'Backend Design | Stage 2 - Completion | {rid} - COMPLETE',
                    f"Completed {len(completion_result['primitives'])} primitives"
                )
            else:
                report['summary']['failed'] += 1
                console.show(
                    f'Backend Design | Stage 2 - Completion | {rid} - FAILED',
                    completion_result.get('error', 'Unknown error')
                )

        except Exception as error:
            req_entry['status'] = 'ERROR'
            req_entry['phase'] = 'phase2'
            req_entry['error'] = str(error)
            report['summary']['failed'] += 1
            console.show(f'Backend Design | Stage 2 - Completion | {rid} - ERROR', str(error))

        # Save checkpoint
        save_json(arc_dir / 'backend_design.json', report)

    # Finalize
    report['status'] = 'COMPLETE' if report['summary']['failed'] == 0 else 'PARTIAL'
    report['usable_artifacts'] = {'backend_primitives': report['summary']['primitives_completed'] > 0}
    save_json(arc_dir / 'backend_design.json', report)

    console.show(
        'Backend Design | Complete',
        f"Completed {report['summary']['primitives_completed']}/{report['summary']['total']} requirements"
    )

    return report


def declare_primitives(
    requirement_id: str,
    requirement: dict,
    schema: dict,
    images: list,
    console: DemoConsole
) -> dict:
    """Stage 1 - Declaration: Declare primitives with signatures and obligations.

    Includes SUB-PHASE-1-1: Verify and fix obligations with budget.
    """
    from infrastructure.stages.backend.primitive_declaration_agent import PrimitiveDeclarationAgent
    from infrastructure.stages.backend.primitive_obligation_verifier import (
        verify_primitive_obligations,
        format_verification_report
    )

    console.show(f'Stage 1 - Declaration | {requirement_id} | Declaring',
                 'LLM declaring primitives')

    agent = PrimitiveDeclarationAgent(
        requirement_id=requirement_id,
        requirement=requirement,
        schema=schema,
        images=images,
        model=TextModel(json_mode=False)
    )

    # Run initial declaration
    try:
        agent.start({"requirement_id": requirement_id})

        for turn in range(30):
            if agent.finished:
                break

            message = agent.step()

            if message.tool_calls:
                agent.execute_tools(message)
            else:
                break

        if not agent.finished:
            return {
                "status": "INCOMPLETE",
                "phase": "phase1",
                "error": "Agent did not finish declaration",
                "primitives": agent.get_primitives(),
                "fix_attempts": 0
            }

        primitives = agent.get_primitives()

    except Exception as error:
        return {
            "status": "ERROR",
            "phase": "phase1",
            "error": str(error),
            "primitives": [],
            "fix_attempts": 0
        }

    # SUB-PHASE-1-1: Verify obligations
    console.show(f'Stage 1 - Declaration | {requirement_id} | Verifying',
                 'Checking obligation conservation')

    req_obligation = requirement.get("db_obligation", {})
    verification = verify_primitive_obligations(req_obligation, primitives)

    fix_attempts = 0

    while not verification["passed"] and fix_attempts < MAX_FIX_ITERATIONS:
        fix_attempts += 1

        console.show(
            f'Stage 1 - Declaration | {requirement_id} | Fixing ({fix_attempts}/{MAX_FIX_ITERATIONS})',
            'LLM fixing obligation issues'
        )

        verification_report = format_verification_report(verification)

        agent.messages.append({
            "role": "user",
            "content": f"""
# OBLIGATION VERIFICATION FAILED

{verification_report}

## Instructions

The existing declarations are still active. Redeclare only the primitives that need
changes, using their existing IDs to update them, or add an ID for a missing primitive.
If a primitive is genuinely extraneous, include its ID in finish_declaration's
remove_primitive_ids and update any affected caller/callee references.
Keep REQ.obligation = ∪(API.obligation) and each API.obligation = ∪(DBAccess.obligation)
for its callees. Call finish_declaration to revalidate the combined declarations.
"""
        })

        agent.finished = False
        agent.repairing = True

        try:
            for turn in range(20):
                if agent.finished:
                    break

                message = agent.step()

                if message.tool_calls:
                    agent.execute_tools(message)
                else:
                    break

            if not agent.finished:
                break

            primitives = agent.get_primitives()
            verification = verify_primitive_obligations(req_obligation, primitives)

        except Exception as error:
            console.show(f'Stage 1 - Declaration | {requirement_id} | Fix Error', str(error))
            break

    if verification["passed"]:
        console.show(f'Stage 1 - Declaration | {requirement_id} | Verified',
                     f'Obligation conservation verified')

        return {
            "status": "PRIMITIVES_DECLARED",
            "phase": "phase1",
            "primitives": primitives,
            "obligation_verification": verification,
            "fix_attempts": fix_attempts
        }
    else:
        console.show(f'Stage 1 - Declaration | {requirement_id} | Incomplete',
                     f'Verification failed after {fix_attempts} attempts')

        return {
            "status": "INCOMPLETE",
            "phase": "phase1",
            "error": "Obligation verification failed",
            "primitives": primitives,
            "obligation_verification": verification,
            "fix_attempts": fix_attempts
        }


def complete_primitives(
    requirement_id: str,
    requirement: dict,
    schema: dict,
    images: list,
    declared_primitives: list,
    console: DemoConsole
) -> dict:
    """Stage 2 - Completion: Complete primitives with Request/Response/Pre/Post conditions.

    Args:
        declared_primitives: Primitives from Stage 1 - Declaration with signatures and obligations
    """
    from infrastructure.stages.backend.primitive_completion_agent import PrimitiveCompletionAgent

    declared_ids = [primitive["id"] for primitive in declared_primitives]
    if len(set(declared_ids)) != len(declared_ids):
        raise ValueError(f"{requirement_id}: declaration contains duplicate primitive IDs")

    console.show(f'Stage 2 - Completion | {requirement_id} | Completing',
                 'LLM adding Request/Response/Pre/Post conditions')

    agent = PrimitiveCompletionAgent(
        requirement_id=requirement_id,
        requirement=requirement,
        schema=schema,
        declared_primitives=declared_primitives,
        images=images,
        model=TextModel(json_mode=False)
    )

    try:
        task = {"requirement_id": requirement_id}
        agent.start(task)
        agent.propose_completion(task)

        for turn in range(30):
            if agent.finished:
                break

            message = agent.step()
            if message.tool_calls:
                agent.execute_tools(message)
            else:
                break

        if not agent.finished:
            return {
                "status": "INCOMPLETE",
                "phase": "phase2",
                "error": "Agent did not finish Stage 2 - Completion",
                "primitives": agent.get_completed_primitives()
            }

        completed = agent.get_completed_primitives()

        completed_ids = [primitive["id"] for primitive in completed]
        if sorted(completed_ids) == sorted(declared_ids):
            return {
                "status": "COMPLETE",
                "phase": "phase2",
                "primitives": completed
            }
        return {
            "status": "INCOMPLETE",
            "phase": "phase2",
            "error": "Completed primitive IDs do not match the declaration",
            "primitives": completed
        }

    except Exception as error:
        return {
            "status": "ERROR",
            "phase": "phase2",
            "error": str(error),
            "primitives": []
        }


def get_requirement_images(tree, requirement_id: str, compressed_images: dict) -> list:
    """Extract images for a requirement from compressed images."""
    requirement_images = []
    req_node = tree.raw.get(requirement_id, {})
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

    return requirement_images


def load_backend_design(arc_dir: Path) -> dict:
    """Load backend design from arc directory."""
    design_path = arc_dir / 'backend_design.json'
    if not design_path.is_file():
        raise ValueError(f"Backend design not found at {design_path}")

    design = read_artifact(arc_dir, 'backend_design.json')

    if design.get('status') not in ('COMPLETE', 'PARTIAL'):
        raise ValueError(f"Backend design status is {design.get('status')}")

    return design


def get_requirement_primitives(design: dict, requirement_id: str) -> list:
    """Extract primitives for a specific requirement."""
    req_design = design['requirements'].get(requirement_id)

    if not req_design:
        raise ValueError(f"No design found for requirement {requirement_id}")

    if req_design.get('status') not in ('COMPLETE', 'PRIMITIVES_DECLARED'):
        raise ValueError(f"Requirement {requirement_id} design status is {req_design.get('status')}")

    primitives = req_design.get('primitives', [])

    if not primitives:
        raise ValueError(f"No primitives found for requirement {requirement_id}")

    return primitives
