"""Backend implementation phase: implement APIs from primitives with obligation verification."""

from pathlib import Path

from infrastructure.stages.backend.primitive_links import PrimitiveLinks
from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
from infrastructure.stages.backend.context import authorization_context, load_context
from infrastructure.stages.backend.implementation_agent import BackendImplementationAgent
from infrastructure.stages.backend.testing import BackendChecks
from infrastructure.stages.backend.check_cache import BackendCheckCache
from infrastructure.shared.models.text import TextModel
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.shared.project.authorization_matrix import MATRIX_FILES, publish_authorization_matrix
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole
from infrastructure.pipeline.backend_design import load_backend_design, get_requirement_primitives


STAGE = 'implement_backend'


def implement_backend(arc_dir: Path, pause=False, max_turns=40, max_fix_iterations=10, *, batch_size=1):
    """Implement backend APIs from pre-designed primitives with obligation verification.

    Args:
        arc_dir: Arc directory with backend_design.json
        pause: Whether to pause at checkpoints
        max_turns: Maximum turns per requirement implementation
        max_fix_iterations: Maximum iterations to fix build/test failures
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
    links = PrimitiveLinks(design, tree, schema)
    authorization = tree.backend_evidence.get("authorization")
    if authorization and any(not (output / path).is_file() for path in MATRIX_FILES):
        publish_authorization_matrix(output, authorization)

    # Initialize module structure (no longer pre-generating module IDs)
    order = list(tree.leaves)

    # Install dependencies
    install_dependencies(output)

    # Initialize checks
    checks = BackendChecks(output)
    cached = BackendCheckCache(output, checks)

    def check_types():
        return cached.run('typecheck', [])

    def source_context(rid):
        review = tree.database_designs.get(rid, {})
        context = {**tree.requirements[rid], "steps": [tree.steps[sid] for sid in tree.own_steps[rid]],
                **{key: review[key] for key in ("obligation", "authorization", "workflow", "business_prerequisites")
                   if key in review}}
        related = links.related(rid)
        context["related_design"] = links.context(rid)
        sources = BackendApiSources(output)
        context["related_implementation"] = sources.context(related)
        if authorization:
            context["authorization_matrix"] = authorization_context(tree, rid)
        return context

    # Initialize implementation report
    report = {
        'version': 'v1_primitive_based_implementation',
        'stage': STAGE,
        'status': 'IMPLEMENTING',
        'requirements': {},
        'order': list(order),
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
    visits = {}
    change_cursor = len(design.get("changes", []))

    for idx, rid in enumerate(order, 1):
        visits[rid] = visits.get(rid, 0) + 1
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
                check_types=check_types,
                design_links=links,
                source_context=source_context(rid),
                primitives=primitives,
                schema=schema,
                output_dir=output,
                max_turns=max_turns,
                model=TextModel(json_mode=False)
            )

            # Run implementation
            task = {
                'requirement_id': rid
            }

            result = agent.run(task, console=console, max_turns=max_turns)

            # Update entry
            entry.update(result)

            if result['status'] == 'COMPLETE':
                # Verify compilation with iteration
                fix_iteration = 0

                while fix_iteration <= max_fix_iterations:
                    console.show(
                        f'Backend Implementation | {rid} - Verifying compilation',
                        f'Running TypeScript compilation (attempt {fix_iteration + 1}/{max_fix_iterations + 1})'
                    )

                    typecheck_result = check_types()

                    if typecheck_result['returncode'] == 0:
                        # Typecheck passed, verify build
                        console.show(
                            f'Backend Implementation | {rid} - Verifying build',
                            'Running build'
                        )

                        build_result = cached.build()

                        if build_result['returncode'] == 0:
                            # Both typecheck and build passed
                            entry['status'] = 'COMPLETE'
                            accepted.append(rid)
                            report['summary']['completed'] += 1
                            console.show(
                                f'Backend Implementation | {rid} - COMPLETE',
                                f"Implemented {len(primitives)} APIs successfully"
                            )
                            break
                        else:
                            # Build failed
                            if fix_iteration == 0:
                                entry['status'] = 'BUILD_FAILED'
                                entry['build_error'] = build_result['output']

                            console.show(
                                f'Backend Implementation | {rid} - BUILD_FAILED',
                                f'Attempt {fix_iteration + 1}: Build failed'
                            )

                            # Try to fix
                            if fix_iteration < max_fix_iterations:
                                fix_iteration += 1
                                console.show(
                                    f'Backend Implementation | {rid} - Attempting fix',
                                    f'Iteration {fix_iteration}: Analyzing build errors'
                                )

                                build_feedback = {
                                    "type": "build_error",
                                    "iteration": fix_iteration,
                                    "error": "Build failed",
                                    "diagnostics": build_result.get('output', ''),
                                    "instruction": (
                                        "The build failed with the errors shown above. "
                                        "Please analyze and fix the build errors."
                                    )
                                }

                                try:
                                    # Re-run agent with feedback
                                    fix_result = agent.run(build_feedback, console=console, max_turns=max_turns // 2)
                                    if fix_result['status'] != 'COMPLETE':
                                        console.show(
                                            f'Backend Implementation | {rid} - Fix attempt failed',
                                            fix_result.get('error', 'Could not fix build errors')
                                        )
                                        break
                                except Exception as e:
                                    console.show(
                                        f'Backend Implementation | {rid} - Fix attempt error',
                                        f'{type(e).__name__}: {str(e)}'
                                    )
                                    break
                            else:
                                console.show(
                                    f'Backend Implementation | {rid} - Max iterations reached',
                                    f'Build still failing after {max_fix_iterations} attempts'
                                )
                                break
                    else:
                        # Typecheck failed
                        if fix_iteration == 0:
                            entry['status'] = 'COMPILE_FAILED'
                            entry['typecheck_error'] = typecheck_result['output']

                        console.show(
                            f'Backend Implementation | {rid} - COMPILE_FAILED',
                            f'Attempt {fix_iteration + 1}: TypeScript compilation failed'
                        )

                        # Try to fix
                        if fix_iteration < max_fix_iterations:
                            fix_iteration += 1
                            console.show(
                                f'Backend Implementation | {rid} - Attempting fix',
                                f'Iteration {fix_iteration}: Analyzing compilation errors'
                            )

                            typecheck_feedback = {
                                "type": "typecheck_error",
                                "iteration": fix_iteration,
                                "error": "TypeScript compilation failed",
                                "diagnostics": typecheck_result.get('output', ''),
                                "instruction": (
                                    "TypeScript compilation failed with the errors shown above. "
                                    "Please analyze and fix the type errors."
                                )
                            }

                            try:
                                # Re-run agent with feedback
                                fix_result = agent.run(typecheck_feedback, console=console, max_turns=max_turns // 2)
                                if fix_result['status'] != 'COMPLETE':
                                    console.show(
                                        f'Backend Implementation | {rid} - Fix attempt failed',
                                        fix_result.get('error', 'Could not fix compilation errors')
                                    )
                                    break
                            except Exception as e:
                                console.show(
                                    f'Backend Implementation | {rid} - Fix attempt error',
                                    f'{type(e).__name__}: {str(e)}'
                                )
                                break
                        else:
                            console.show(
                                f'Backend Implementation | {rid} - Max iterations reached',
                                f'Compilation still failing after {max_fix_iterations} attempts'
                            )
                            break

                # Record iteration count
                if fix_iteration > 0:
                    entry['fix_iterations'] = fix_iteration

                # If still failed, increment failure count
                if entry.get('status') in ['COMPILE_FAILED', 'BUILD_FAILED']:
                    report['summary']['failed'] += 1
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

        # Contract corrections revisit previously implemented consumers within this stage.
        changes = design.get("changes", [])[change_cursor:]
        change_cursor += len(changes)
        affected = {owner for change in changes for owner in change["affected_requirements"]}
        for owner in sorted(affected - {rid}):
            if not visits.get(owner) or owner in order[idx:]:
                continue
            if visits[owner] < 2:
                order.append(owner)
            else:
                report["requirements"][owner]["status"] = "CONTRACT_UPDATE_PENDING"
                report["requirements"][owner]["error"] = "Contract changed after the bounded consumer repair pass"
        entry["implementation_passes"] = visits[rid]
        if changes:
            save_json(arc_dir / 'backend_design.json', design)
        report['summary']['completed'] = sum(item.get('status') == 'COMPLETE' for item in report['requirements'].values())
        report['summary']['failed'] = sum(item.get('status') != 'COMPLETE' for item in report['requirements'].values())
        # Save checkpoint after each requirement
        save_json(arc_dir / 'backend_implementation.json', report)

    # Final verification
    console.show('Backend Implementation | Final Verification',
                 'Running final compilation checks')

    final_checks = {
        'typecheck': check_types(),
        'build': cached.build()
    }

    all_passed = all(check['returncode'] == 0 for check in final_checks.values())

    report['final_checks'] = {
        name: {'passed': check['returncode'] == 0, 'output': check.get('output', '')[:6000]}
        for name, check in final_checks.items()
    }

    # If final checks failed, attempt global fix
    if not all_passed and len(accepted) > 0:
        console.show('Backend Implementation | Final checks failed',
                     'Attempting to fix cross-requirement build errors')

        # Identify which check failed
        failed_checks = [name for name, check in final_checks.items() if check['returncode'] != 0]

        for fix_attempt in range(1, 4):  # Up to 3 fix attempts
            console.show(f'Backend Implementation | Global fix attempt {fix_attempt}/3',
                        f'Fixing {", ".join(failed_checks)} errors')

            # Use the most recent requirement that actually submitted code.
            last_rid = next((rid for rid in reversed(order)
                             if any(report['requirements'].get(rid, {}).get(key) for key in ('code_files', 'changed_files'))),
                            accepted[-1])
            primitives = get_requirement_primitives(design, last_rid)

            if not primitives:
                break
            fix_agent = BackendImplementationAgent(
                requirement_id=last_rid,
                check_types=check_types,
                source_context=source_context(last_rid),
                primitives=primitives,
                schema=schema,
                output_dir=output,
                max_turns=20,
                model=TextModel(json_mode=False)
            )

            # Prepare comprehensive error feedback
            error_feedback = {
                "type": "final_build_error",
                "iteration": fix_attempt,
                "failed_checks": failed_checks,
                "instruction": "CRITICAL: Final build verification failed after all requirements were implemented. "
                              "This indicates cross-requirement conflicts or integration issues. "
                              "Analyze the errors below and fix them. Focus on:\n"
                              "1. Import/export conflicts between modules\n"
                              "2. Type inconsistencies across requirements\n"
                              "3. Duplicate or conflicting function/variable names\n"
                              "4. Missing dependencies or circular imports"
            }

            # Add error details
            if 'typecheck' in failed_checks:
                error_feedback['typecheck_error'] = final_checks['typecheck'].get('output', '')
            if 'build' in failed_checks:
                error_feedback['build_error'] = final_checks['build'].get('output', '')

            try:
                fix_result = fix_agent.run(error_feedback, console=console, max_turns=20)

                if fix_result['status'] != 'COMPLETE':
                    console.show(f'Backend Implementation | Global fix attempt {fix_attempt} failed',
                                fix_result.get('error', 'Could not fix final build errors'))
                    break

                # Re-run final checks
                console.show('Backend Implementation | Re-verifying after fix',
                            f'Attempt {fix_attempt}')

                final_checks = {
                    'typecheck': check_types(),
                    'build': cached.build()
                }

                all_passed = all(check['returncode'] == 0 for check in final_checks.values())

                report['final_checks'] = {
                    name: {'passed': check['returncode'] == 0, 'output': check.get('output', '')[:6000]}
                    for name, check in final_checks.items()
                }
                report['final_fix_attempts'] = fix_attempt

                if all_passed:
                    entry = report['requirements'][last_rid]
                    if entry['status'] != 'COMPLETE':
                        entry.update(fix_result, recovered_by_final_build=True)
                        report['summary']['completed'] += 1
                        report['summary']['failed'] -= 1
                    console.show('Backend Implementation | Final fix successful',
                                f'Build passed after {fix_attempt} attempt(s)')
                    break
                else:
                    failed_checks = [name for name, check in final_checks.items() if check['returncode'] != 0]
                    console.show(f'Backend Implementation | Fix attempt {fix_attempt} - still failing',
                                f'Still have errors in: {", ".join(failed_checks)}')

            except Exception as e:
                console.show(f'Backend Implementation | Global fix attempt {fix_attempt} error',
                            f'{type(e).__name__}: {str(e)}')
                break

        if not all_passed:
            console.show('Backend Implementation | Final fix exhausted',
                        'Build still failing after all fix attempts')

    report['summary']['completed'] = sum(entry.get('status') == 'COMPLETE' for entry in report['requirements'].values())
    report['summary']['failed'] = report['summary']['total'] - report['summary']['completed']
    # Determine final status based on implementation results and verification
    completed = report['summary']['completed']
    failed = report['summary']['failed']
    total = report['summary']['total']

    if completed == 0:
        # No requirements implemented successfully → FAILED
        report['status'] = 'FAILED'
        console.show(
            'Backend Implementation | FAILED',
            f'No requirements implemented (0/{total})'
        )
    elif all_passed and failed == 0:
        # All requirements successful and verification passed → COMPLETE
        report['status'] = 'COMPLETE'
        console.show(
            'Backend Implementation | COMPLETE',
            f'All requirements implemented ({completed}/{total})'
        )
    elif completed > 0 and completed < total:
        # Some requirements successful → PARTIAL
        report['status'] = 'PARTIAL'
        console.show(
            'Backend Implementation | PARTIAL',
            f'Partial implementation ({completed}/{total} succeeded, {failed} failed)'
        )
    elif not all_passed:
        # All requirements implemented but verification failed → PARTIAL
        report['status'] = 'PARTIAL'
        console.show(
            'Backend Implementation | PARTIAL',
            f'Implementation complete but verification failed'
        )
    else:
        # Unexpected state → FAILED
        report['status'] = 'FAILED'
        console.show(
            'Backend Implementation | FAILED',
            f'Unexpected state: completed={completed}, failed={failed}, total={total}'
        )

    report['check_cache'] = cached.stats
    report['usable_artifacts'] = {'backend_build': all_passed and completed > 0}

    save_json(arc_dir / 'backend_implementation.json', report)

    return report
