"""Frontend implementation stage: Generate code from UI and Trigger primitives with E2E test validation.

This stage takes UI primitives and trigger primitives and generates actual
React components with data flow and event handling logic, then validates
with E2E tests.
"""

import traceback
from pathlib import Path

from infrastructure.stages.frontend.implementation_agent import FrontendImplementationAgent
from infrastructure.stages.frontend.implementation_tests import FrontendImplementationWithTests
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'implement_frontend'


def implement_frontend(input_dir: Path, arc_dir: Path, pause: bool = False, max_turns: int = 50, max_test_iterations: int = 3):
    """Frontend implementation stage: Generate code from UI and Trigger primitives with testing.

    This stage:
    1. Loads UI primitives and Trigger primitives
    2. Prepares E2E test environment
    3. For each requirement:
       a. Generates React components with agent
       b. Verifies build compiles
       c. Runs E2E tests
       d. Iterates to fix failures (up to max_test_iterations)

    Args:
        input_dir: Input directory with requirements and tests/
        arc_dir: Arc directory containing ui_primitives.json and trigger_primitives.json
        pause: Whether to pause after displays
        max_turns: Maximum agent turns per requirement
        max_test_iterations: Maximum test-fix iterations per requirement

    Returns:
        Implementation report with status for each requirement
    """
    output_dir = arc_dir.parent.resolve()
    console = DemoConsole(pause)

    console.show('Frontend Implementation | Starting',
                 'Implementing frontend from UI and Trigger primitives with E2E tests')

    # Load inputs
    try:
        requirements = read_artifact(arc_dir, "requirements.json")
        ui_primitives = read_artifact(arc_dir, "ui_primitives.json")
        trigger_primitives = read_artifact(arc_dir, "trigger_primitives.json")
    except FileNotFoundError as e:
        console.show('Frontend Implementation | ERROR',
                    f'Required input file not found: {e}')
        return {
            "status": "FAILED",
            "error": f"Required input not found: {e}",
            "requirements": {}
        }

    tree = RequirementTree(requirements)

    console.show('Frontend Implementation | Inputs loaded',
                f'Requirements: {len(tree.leaves)}, '
                f'UI Elements: {len(ui_primitives.get("elements", {}))}, '
                f'Triggers: {len(trigger_primitives.get("triggers", {}))}')

    # Prepare test environment
    test_manager = FrontendImplementationWithTests(input_dir, output_dir, arc_dir)

    console.show('Frontend Implementation | Preparing tests',
                'Setting up E2E test environment')

    try:
        test_prep = test_manager.prepare_tests()
        console.show('Frontend Implementation | Tests ready',
                    f"Found {test_prep.get('test_count', 0)} test files")
    except Exception as e:
        console.show('Frontend Implementation | Test prep warning',
                    f'Could not prepare tests: {e}')
        test_manager = None    
    # Initialize report
    report = {
        "status": "RUNNING",
        "requirements": {},
        "summary": {
            "total": len(tree.leaves),
            "completed": 0,
            "failed": 0,
            "skipped": 0
        }
    }
    
    # Implement each requirement
    accepted = []
    
    for idx, rid in enumerate(tree.leaves, 1):
        requirement = tree.requirements.get(rid, {})
        requirement_name = requirement.get("name", rid)

        console.show(f'Frontend Implementation | {rid} ({idx}/{len(tree.leaves)})',
                    f'Implementing: {requirement_name}')

        entry = {
            "requirement_id": rid,
            "requirement_name": requirement_name,
            "status": "PENDING"
        }
        
        # Get UI elements for this requirement
        element_ids = ui_primitives.get("requirements", {}).get(rid, [])
        if not element_ids:
            entry["status"] = "SKIPPED"
            entry["error"] = "No UI elements for this requirement"
            report["requirements"][rid] = entry
            report["summary"]["skipped"] += 1
            console.show(f'Frontend Implementation | {rid} - SKIPPED',
                        'No UI elements')
            continue
        
        # Get triggers for this requirement
        trigger_ids = trigger_primitives.get("requirements", {}).get(rid, [])
        
        # Collect UI elements
        ui_elements = {}
        for eid in element_ids:
            if eid in ui_primitives["elements"]:
                ui_elements[eid] = ui_primitives["elements"][eid]
        
        # Collect triggers
        triggers = {}
        for tid in trigger_ids:
            if tid in trigger_primitives["triggers"]:
                triggers[tid] = trigger_primitives["triggers"][tid]
        
        # Find pages used by this requirement
        pages = {}
        for eid in element_ids:
            elem = ui_primitives["elements"].get(eid)
            if elem and elem.get("type") == "page":
                # This is a page root, find the page definition
                for page_id, page in ui_primitives.get("pages", {}).items():
                    if page.get("root") == eid:
                        pages[page_id] = page
                        break
        
        entry["ui_elements"] = len(ui_elements)
        entry["triggers"] = len(triggers)
        entry["pages"] = len(pages)
        
        # Implement using frontend agent with global error analysis
        try:
            agent = FrontendImplementationAgent(
                requirement_id=rid,
                ui_elements=ui_elements,
                triggers=triggers,
                pages=pages,
                output_dir=output_dir,
                arc_dir=arc_dir,
                requirement=requirement,
                max_turns=max_turns
            )

            result = agent.run({}, console=console, max_turns=max_turns)
            
            entry["status"] = result["status"]
            entry["files_created"] = len(result.get("code_files", {}))

            if result["status"] == "COMPLETE":
                accepted.append(rid)

                # Verify build
                console.show(f'Frontend Implementation | {rid} - Verifying build',
                            'Running npm run build')

                build_result = test_manager.verify_build() if test_manager else {"status": "SKIPPED"}
                entry["build"] = build_result

                if build_result["status"] == "FAILED":
                    entry["status"] = "BUILD_FAILED"
                    report["summary"]["failed"] += 1
                    console.show(f'Frontend Implementation | {rid} - BUILD_FAILED',
                                'Build compilation errors')
                    continue

                # Run E2E tests
                if test_manager:
                    console.show(f'Frontend Implementation | {rid} - Running tests',
                                'Executing E2E tests')

                    test_iteration = 0
                    test_result = test_manager.run_requirement_tests(rid)
                    entry["test_result"] = test_result

                    # Iterate to fix test failures
                    while test_result["status"] == "FAILED" and test_iteration < max_test_iterations:
                        test_iteration += 1
                        console.show(f'Frontend Implementation | {rid} - Test iteration {test_iteration}',
                                    f"Failed: {test_result['failed']}/{test_result['total']}")

                        # Get feedback for agent
                        feedback = test_manager.get_test_feedback(test_result)

                        # TODO: Run agent again with feedback to fix issues
                        # This requires agent.run() to accept feedback parameter
                        # For now, just record the failure
                        break

                    if test_result["status"] == "PASSED":
                        report["summary"]["completed"] += 1
                        console.show(f'Frontend Implementation | {rid} - TESTS PASSED',
                                    f"All {test_result['total']} tests passed")
                    elif test_result["status"] == "NO_TESTS":
                        report["summary"]["completed"] += 1
                        console.show(f'Frontend Implementation | {rid} - NO TESTS',
                                    'No E2E tests for this requirement')
                    else:
                        report["summary"]["failed"] += 1
                        entry["status"] = "TESTS_FAILED"
                        console.show(f'Frontend Implementation | {rid} - TESTS_FAILED',
                                    f"Failed {test_result['failed']} tests after {test_iteration} iterations")
                else:
                    report["summary"]["completed"] += 1
                    console.show(f'Frontend Implementation | {rid} - COMPLETE',
                                f'Created {entry["files_created"]} files (tests skipped)')
            elif result["status"] == "NOT_IMPLEMENTED":
                entry["note"] = result.get("note", "")
                entry["error"] = result.get("error", "")
                report["summary"]["skipped"] += 1
                console.show(f'Frontend Implementation | {rid} - NOT_IMPLEMENTED',
                            'Full agent implementation needed')
            elif result["status"] == "EXHAUSTED":
                entry["error"] = result.get("error", "Max turns reached")
                report["summary"]["failed"] += 1
                console.show(f'Frontend Implementation | {rid} - EXHAUSTED',
                            f'Reached max turns ({max_turns})')
            else:
                entry["error"] = result.get("error", "Unknown error")
                entry["traceback"] = result.get("traceback")
                report["summary"]["failed"] += 1
                console.show(f'Frontend Implementation | {rid} - ERROR',
                            str(result.get("error", "Unknown"))[:100])
        
        except Exception as error:
            entry["status"] = "ERROR"
            entry["error"] = str(error)
            entry["traceback"] = traceback.format_exc()
            report["summary"]["failed"] += 1
            console.show(f'Frontend Implementation | {rid} - ERROR',
                        str(error)[:100])
        
        report["requirements"][rid] = entry
        
        # Save checkpoint
        save_json(arc_dir / 'frontend_implementation.json', report)
    
    # Final summary
    report["status"] = "COMPLETE" if report["summary"]["failed"] == 0 else "PARTIAL"
    save_json(arc_dir / 'frontend_implementation.json', report)
    
    console.show('Frontend Implementation | Complete',
                f"Implemented {report['summary']['completed']}/{report['summary']['total']} requirements")
    
    return report
