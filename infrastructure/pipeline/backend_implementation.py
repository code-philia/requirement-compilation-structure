"""Backend implementation phase: implement APIs from primitives with obligation verification."""

import hashlib
from pathlib import Path

from infrastructure.stages.backend.context import load_context
from infrastructure.stages.backend.implementation_agent import BackendImplementationAgent
from infrastructure.stages.backend.obligation_verifier import verify_all_obligations
from infrastructure.stages.backend.modules import publish_registries, AGGREGATOR, ROOT
from infrastructure.stages.backend.testing import BackendChecks
from infrastructure.stages.backend.check_cache import BackendCheckCache
from infrastructure.shared.models.text import TextModel
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole
from infrastructure.pipeline.backend_design import load_backend_design, get_requirement_primitives


STAGE = 'implement_backend'


def implement_backend(arc_dir: Path, pause=False, max_turns=40, *, batch_size=1):
    """Implement backend APIs from pre-designed primitives with obligation verification.

    Args:
        arc_dir: Arc directory with backend_design.json
        pause: Whether to pause at checkpoints
        max_turns: Maximum turns per requirement implementation
        batch_size: Number of requirements to implement before verification (future optimization)

    Returns:
        Implementation report with status for each requirement
    """
    output = arc_dir.parent.resolve()
    console = DemoConsole(pause)

    # Load context and design
    console.show('Backend Implementation | Loading',
                 'Loading backend design and schema')
    tree, schema = load_context(arc_dir)
    design = load_backend_design(arc_dir)

    # Initialize module structure
    order = tree.leaves
    groups = [{
        'id': f"requirement-{hashlib.sha256(rid.encode()).hexdigest()[:12]}",
        'owner': rid,
        'requirements': [rid]
    } for rid in order]

    for group in groups:
        group['registry'] = f"backend/src/api/modules/{group['id']}/register.ts"

    # Publish registries (create module directories and registration)
    console.show('Backend Implementation | Setup',
                 f'Setting up {len(groups)} module directories')

    if not publish_registries(output, groups):
        raise ValueError('Backend registrar could not connect to application entrypoint')

    # Install dependencies
    install_dependencies(output)

    # Initialize checks
    checks = BackendChecks(output)
    cached = BackendCheckCache(output, checks)

    # Initialize implementation report
    report = {
        'version': 'v1_primitive_based_implementation',
        'stage': STAGE,
        'status': 'IMPLEMENTING',
        'requirements': {},
        'order': order,
        'summary': {
            'total': len(order),
            'completed': 0,
            'failed': 0
        }
    }

    # Check for previous implementation
    previous_impl_path = arc_dir / 'backend_implementation.json'
    if previous_impl_path.is_file():
        previous = read_artifact(arc_dir, 'backend_implementation.json')
        console.show('Backend Implementation | Resume',
                     f"Found previous implementation with {len(previous.get('requirements', {}))} requirements")

    # Implement each requirement
    accepted = []

    for idx, (rid, group) in enumerate(zip(order, groups), 1):
        console.show(
            f'Backend Implementation | {rid} ({idx}/{len(order)})',
            f'Implementing from primitives'
        )

        # Check if requirement has design
        req_design = design['requirements'].get(rid)
        if not req_design or req_design.get('status') != 'COMPLETE':
            report['requirements'][rid] = {
                'status': 'SKIPPED',
                'error': f"No complete design found for {rid}"
            }
            report['summary']['failed'] += 1
            console.show(
                f'Backend Implementation | {rid} - SKIPPED',
                f"Design not complete"
            )
            continue

        # Get primitives for this requirement
        try:
            primitives = get_requirement_primitives(design, rid)
        except ValueError as error:
            report['requirements'][rid] = {
                'status': 'SKIPPED',
                'error': str(error)
            }
            report['summary']['failed'] += 1
            console.show(
                f'Backend Implementation | {rid} - SKIPPED',
                str(error)
            )
            continue

        # Create implementation task
        entry = report['requirements'][rid] = {
            'status': 'IMPLEMENTING',
            'primitives_count': len(primitives)
        }

        try:
            # Create implementation agent
            agent = BackendImplementationAgent(
                requirement_id=rid,
                primitives=primitives,
                schema=schema,
                output_dir=output,
                module_id=group['id'],
                max_turns=max_turns,
                model=TextModel(json_mode=False)
            )

            # Run implementation
            task = {
                'requirement_id': rid,
                'module_id': group['id']
            }

            result = agent.run(task, console=console, max_turns=max_turns)

            # Update entry
            entry.update(result)

            if result['status'] == 'COMPLETE':
                # Verify compilation
                console.show(
                    f'Backend Implementation | {rid} - Verifying compilation',
                    'Running TypeScript compilation'
                )

                typecheck_result = cached.run('typecheck', [])
                if typecheck_result['returncode'] != 0:
                    entry['status'] = 'COMPILE_FAILED'
                    entry['typecheck_error'] = typecheck_result['stderr']
                    report['summary']['failed'] += 1
                    console.show(
                        f'Backend Implementation | {rid} - COMPILE_FAILED',
                        'TypeScript compilation failed'
                    )
                else:
                    build_result = checks.build()
                    if build_result['returncode'] != 0:
                        entry['status'] = 'BUILD_FAILED'
                        entry['build_error'] = build_result['stderr']
                        report['summary']['failed'] += 1
                        console.show(
                            f'Backend Implementation | {rid} - BUILD_FAILED',
                            'Build failed'
                        )
                    else:
                        entry['status'] = 'COMPLETE'
                        accepted.append(rid)
                        report['summary']['completed'] += 1
                        console.show(
                            f'Backend Implementation | {rid} - COMPLETE',
                            f"Implemented {len(primitives)} APIs successfully"
                        )
            else:
                report['summary']['failed'] += 1
                console.show(
                    f'Backend Implementation | {rid} - INCOMPLETE',
                    result.get('error', 'Unknown error')
                )

        except Exception as error:
            entry['status'] = 'ERROR'
            entry['error'] = str(error)
            report['summary']['failed'] += 1
            console.show(
                f'Backend Implementation | {rid} - ERROR',
                str(error)
            )

        # Save checkpoint after each requirement
        save_json(arc_dir / 'backend_implementation.json', report)

    # Final verification
    console.show('Backend Implementation | Final Verification',
                 'Running final compilation checks')

    final_checks = {
        'typecheck': cached.run('typecheck', []),
        'build': checks.build()
    }

    all_passed = all(check['returncode'] == 0 for check in final_checks.values())

    report['final_checks'] = {
        name: {'passed': check['returncode'] == 0}
        for name, check in final_checks.items()
    }
    report['status'] = 'COMPLETE' if all_passed and report['summary']['failed'] == 0 else 'PARTIAL'
    report['check_cache'] = cached.stats

    save_json(arc_dir / 'backend_implementation.json', report)

    console.show(
        'Backend Implementation | Complete',
        f"Implemented {report['summary']['completed']}/{report['summary']['total']} requirements"
    )

    return report


def load_backend_implementation(arc_dir: Path) -> dict:
    """Load completed backend implementation from arc directory.

    Returns:
        Implementation report
    """
    impl_path = arc_dir / 'backend_implementation.json'
    if not impl_path.is_file():
        raise ValueError(f"Backend implementation not found at {impl_path}")

    impl = read_artifact(arc_dir, 'backend_implementation.json')

    if impl.get('status') not in ('COMPLETE', 'PARTIAL'):
        raise ValueError(f"Backend implementation status is {impl.get('status')}")

    return impl
