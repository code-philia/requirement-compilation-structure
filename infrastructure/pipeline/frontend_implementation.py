"""Frontend implementation stage: Generate code from UI and Trigger primitives with E2E test validation.

This stage takes UI primitives and trigger primitives and generates actual
React components with data flow and event handling logic, then validates
with E2E tests.
"""

import subprocess
import traceback
from pathlib import Path

from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
from infrastructure.stages.frontend.implementation_agent import FrontendImplementationAgent
from infrastructure.stages.frontend.implementation_tests import FrontendImplementationWithTests
from infrastructure.stages.requirements.images import requirement_image_records
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'implement_frontend'


def _has_changes(result: dict) -> bool:
    return bool(result.get("changed_paths") or result.get("dependencies_installed"))


def _has_submission(result: dict) -> bool:
    return result["status"] == "COMPLETE" or (
        result["status"] in {"INCOMPLETE", "EXHAUSTED"} and _has_changes(result)
    )


def verify_frontend_build(project_dir: Path, console: DemoConsole) -> dict:
    """Verify the build from the frontend directory or the workspace root.

    Args:
        project_dir: Directory containing the build script
        console: Console for logging

    Returns:
        Dict with status and optional error message
    """
    try:
        result = subprocess.run(
            ['npm', 'run', 'build'],
            cwd=project_dir,
            capture_output=True,
            text=True,
            timeout=180  # 3 minutes timeout
        )

        if result.returncode == 0:
            return {"status": "PASSED"}
        else:
            error_msg = "\n".join(output.strip()[-2000:]
                                  for output in (result.stdout, result.stderr) if output.strip())
            return {
                "status": "FAILED",
                "error": "Build compilation failed",
                "stderr": error_msg
            }

    except subprocess.TimeoutExpired:
        return {
            "status": "FAILED",
            "error": "Build timeout (>3 minutes)"
        }
    except Exception as e:
        return {
            "status": "FAILED",
            "error": f"Build error: {type(e).__name__}: {str(e)}"
        }


def ensure_npm_dependencies(output_dir: Path, console: DemoConsole) -> bool:
    """Ensure npm dependencies are installed in the frontend directory.

    Args:
        output_dir: Output directory containing frontend/
        console: Console for logging

    Returns:
        True if dependencies are ready, False on failure
    """
    frontend_dir = output_dir / "frontend"

    if not frontend_dir.exists():
        console.show('Frontend Implementation | Dependency check FAILED',
                    f'Frontend directory not found: {frontend_dir}')
        return False

    package_json = frontend_dir / "package.json"
    if not package_json.exists():
        console.show('Frontend Implementation | Dependency check FAILED',
                    'package.json not found')
        return False

    # Check for node_modules in both frontend/ and project root (workspace support)
    # In workspace projects, node_modules is at the root
    frontend_node_modules = frontend_dir / "node_modules"
    root_node_modules = output_dir / "node_modules"

    # Use root node_modules if it exists, otherwise frontend node_modules
    node_modules = root_node_modules if root_node_modules.exists() else frontend_node_modules

    # Check if main dependencies exist
    # We check for critical packages that should always be there
    critical_packages = [
        node_modules / "react",
        node_modules / "@arco-design" / "web-react",
        node_modules / "vite"
    ]

    has_deps = all(pkg.exists() for pkg in critical_packages)

    if has_deps:
        console.show('Frontend Implementation | Dependencies OK',
                    'npm packages already installed')
        return True

    # Check if npm is available first
    try:
        npm_check = subprocess.run(['npm', '--version'],
                                   capture_output=True,
                                   timeout=5)
        if npm_check.returncode != 0:
            console.show('Frontend Implementation | npm not available',
                        'npm command failed. Please install Node.js')
            return False
    except FileNotFoundError:
        console.show('Frontend Implementation | npm not found',
                    'npm command not available. Please install Node.js')
        return False
    except Exception as e:
        console.show('Frontend Implementation | npm check ERROR',
                    f'{type(e).__name__}: {str(e)}')
        return False

    # Need to install
    console.show('Frontend Implementation | Installing dependencies',
                'Running npm install (this may take a few minutes)')

    try:
        result = subprocess.run(
            ['npm', 'install'],
            cwd=frontend_dir,
            capture_output=True,
            text=True,
            timeout=600  # 10 minutes timeout
        )

        if result.returncode != 0:
            console.show('Frontend Implementation | npm install FAILED',
                        f'Exit code: {result.returncode}')
            if result.stderr:
                # Show more of stderr for debugging
                console.show('Frontend Implementation | npm stderr',
                            result.stderr[:1000])
            if result.stdout:
                console.show('Frontend Implementation | npm stdout',
                            result.stdout[:1000])
            return False

        # Verify installation succeeded
        if not all(pkg.exists() for pkg in critical_packages):
            console.show('Frontend Implementation | Installation incomplete',
                        'Some critical packages missing after npm install')
            # Show which packages are missing
            missing = [pkg.name for pkg in critical_packages if not pkg.exists()]
            console.show('Frontend Implementation | Missing packages',
                        f'Still missing: {", ".join(missing)}')
            return False

        console.show('Frontend Implementation | Dependencies installed',
                    '✓ npm install completed successfully')
        return True

    except subprocess.TimeoutExpired:
        console.show('Frontend Implementation | npm install TIMEOUT',
                    'Installation took longer than 10 minutes')
        return False
    except FileNotFoundError:
        console.show('Frontend Implementation | npm not found',
                    'npm command not available. Please install Node.js')
        return False
    except Exception as e:
        console.show('Frontend Implementation | npm install ERROR',
                    f'{type(e).__name__}: {str(e)}')
        import traceback
        console.show('Frontend Implementation | Traceback',
                    traceback.format_exc()[:1000])
        return False


def implement_frontend(input_dir: Path, arc_dir: Path, pause: bool = False, max_turns: int = 50,
                       max_test_iterations: int = 10, *, previous_requirements: dict | None = None):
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
        previous_requirements: Outcomes from this run's first pass, for one recovery sweep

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
    design = read_artifact(arc_dir, "frontend_design.json") if (arc_dir / "frontend_design.json").is_file() else {}
    design_has_warnings = design.get("status") == "READY_WITH_WARNINGS"
    design_warnings = {}
    if design_has_warnings:
        for issue in [
            *ui_primitives.get("obligation_verification", {}).get("issues", []),
            *trigger_primitives.get("validation", {}).get("errors", []),
            *design.get("trigger_verification", {}).get("issues", []),
        ]:
            rid = issue.get("requirement") or issue.get("requirement_id")
            if rid:
                design_warnings.setdefault(rid, []).append(issue)
    api_contracts = {}
    apis_by_requirement = {}
    if (arc_dir / "backend_design.json").is_file():
        backend = read_artifact(arc_dir, "backend_design.json")
        for owner, design in backend.get("requirements", {}).items():
            if design.get("status") not in {"COMPLETE", "PARTIAL"}:
                continue
            for primitive in design.get("primitives", []):
                if primitive.get("type") == "api" and primitive.get("id"):
                    apis_by_requirement.setdefault(owner, set()).add(primitive["id"])
                    api_contracts.setdefault(primitive["id"], []).append({
                        "requirement_id": owner, "primitive": primitive,
                    })

    console.show('Frontend Implementation | Inputs loaded',
                f'Requirements: {len(tree.leaves)}, '
                f'UI Elements: {len(ui_primitives.get("elements", {}))}, '
                f'Triggers: {len(trigger_primitives.get("triggers", {}))}')

    # Check Backend implementation status before starting Frontend
    console.show('Frontend Implementation | Checking Backend',
                'Verifying Backend implementation status')

    try:
        backend_impl = read_artifact(arc_dir, "backend_implementation.json")
        backend_status = backend_impl.get("status")
        backend_completed = backend_impl.get("summary", {}).get("completed", 0)
        backend_total = backend_impl.get("summary", {}).get("total", 0)

        if backend_status == "FAILED" or backend_completed == 0:
            # Backend completely failed - Frontend will not work
            console.show('Frontend Implementation | Backend FAILED',
                        f'Backend implementation failed (0/{backend_total} requirements implemented)')
            console.show('Frontend Implementation | WARNING',
                        'Frontend will be generated but APIs will not be available. '
                        'The application will not work at runtime.')

            # Ask user whether to continue
            import sys
            if sys.stdin.isatty():
                response = input("\nContinue with Frontend implementation despite Backend failure? (y/N): ")
                if response.lower() not in ['y', 'yes']:
                    return {
                        "status": "BLOCKED",
                        "error": f"Backend implementation failed - user chose to stop",
                        "backend_status": backend_status,
                        "backend_completed": f"{backend_completed}/{backend_total}",
                        "requirements": {}
                    }
            else:
                # Non-interactive mode: log warning and continue
                console.show('Frontend Implementation | Non-interactive mode',
                            'Continuing despite Backend failure (non-interactive)')

        elif backend_status == "PARTIAL":
            # Backend partially succeeded - warn but continue
            console.show('Frontend Implementation | Backend PARTIAL',
                        f'Backend partially implemented ({backend_completed}/{backend_total} requirements)')
            console.show('Frontend Implementation | Note',
                        'Some APIs may not be available. Frontend will be generated but may have runtime errors.')

        else:
            # Backend succeeded
            console.show('Frontend Implementation | Backend OK',
                        f'Backend implementation: {backend_status} ({backend_completed}/{backend_total})')

    except FileNotFoundError:
        console.show('Frontend Implementation | Backend not found',
                    'Backend implementation artifact missing - continuing anyway')

    # Ensure npm dependencies are installed
    console.show('Frontend Implementation | Checking dependencies',
                'Verifying npm packages')

    deps_ok = ensure_npm_dependencies(output_dir, console)
    if not deps_ok:
        console.show('Frontend Implementation | FAILED',
                    'npm dependencies not available')
        return {
            "status": "FAILED",
            "error": "npm dependencies not installed",
            "requirements": {}
        }

    report = {
        "status": "RUNNING",
        "requirements": {},
        "summary": {"total": len(tree.leaves), "completed": 0, "failed": 0, "skipped": 0},
    }
    previous_requirements = previous_requirements or {}
    reused = []

    console.show('Frontend Implementation | Preparing tests', 'Setting up E2E test environment')
    try:
        test_manager = FrontendImplementationWithTests(input_dir, output_dir, arc_dir, tree.leaves)
        report["test_preparation"] = test_manager.prepare_tests()
    except Exception as error:
        report.update(status="FAILED", error=f"E2E preparation failed: {error}")
        report["test_preparation"] = {"status": "FAILED", "error": str(error)}
        save_json(arc_dir / 'frontend_implementation.json', report)
        return report
    console.show('Frontend Implementation | Tests',
                 f"{report['test_preparation']['test_count']} bound E2E spec files")

    backend_sources = BackendApiSources(output_dir)
    for idx, rid in enumerate(tree.leaves, 1):
        previous = previous_requirements.get(rid, {})
        if previous.get("status") in {"COMPLETE", "SKIPPED"}:
            report["requirements"][rid] = dict(previous)
            if previous["status"] == "COMPLETE":
                reused.append(rid)
                report["summary"]["completed"] += 1
            else:
                report["summary"]["skipped"] += 1
            continue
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
        warnings = design_warnings.get(rid, [])
        if not element_ids and not warnings:
            paths = test_manager.test_catalog.bindings[rid]
            entry["status"] = "TESTS_NOT_RUN" if paths else "SKIPPED"
            entry["error"] = "No UI elements for this requirement"
            if paths:
                entry["test_result"] = {"status": "NOT_RUN", "test_paths": paths}
            report["requirements"][rid] = entry
            report["summary"]["failed" if paths else "skipped"] += 1
            console.show(f'Frontend Implementation | {rid} - {entry["status"]}', entry["error"])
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

        api_ids = {action["api"] for trigger in triggers.values() for action in trigger.get("action", [])
                   if action.get("kind") == "api" and action.get("api")}
        api_ids.update(api_id for trigger in triggers.values()
                       for api_id in trigger.get("control_flow_obligations", []))
        if warnings:
            api_ids.update(apis_by_requirement.get(rid, set()))
        scenario_steps = [{**tree.steps[sid], "triggers": trigger_primitives.get("steps", {}).get(sid, [])}
                          for sid in tree.own_steps[rid]]
        
        # Include ancestor routes and explicit navigation targets, even when shared.
        page_ids = {action.get("page") for trigger in triggers.values() for action in trigger.get("action", [])
                    if action.get("kind") == "navigation"}
        ancestors = set(element_ids)
        for eid in element_ids:
            parent = ui_primitives["elements"].get(eid, {}).get("parent")
            while parent and parent not in ancestors:
                ancestors.add(parent)
                parent = ui_primitives["elements"].get(parent, {}).get("parent")
        pages = {page_id: page for page_id, page in ui_primitives.get("pages", {}).items()
                 if page_id in page_ids or page.get("root") in ancestors}
        if warnings and not pages:
            pages = ui_primitives.get("pages", {})
        
        entry["ui_elements"] = len(ui_elements)
        entry["triggers"] = len(triggers)
        entry["pages"] = len(pages)
        
        # Implement using frontend agent with global error analysis
        try:
            contracts = {api_id: api_contracts.get(api_id, []) for api_id in sorted(api_ids)}
            agent = FrontendImplementationAgent(
                requirement_id=rid,
                ui_elements=ui_elements,
                triggers=triggers,
                pages=pages,
                output_dir=output_dir,
                arc_dir=arc_dir,
                requirement=requirement,
                scenario_steps=scenario_steps,
                api_contracts=contracts,
                api_implementations={api_id: backend_sources.locate(api_id, variants)
                                     for api_id, variants in contracts.items()},
                design_warnings=warnings,
                image_records=requirement_image_records(tree, rid),
                acceptance_specs=test_manager.prompt_specs(rid),
                max_turns=max_turns
            )

            repair_feedback = {key: previous[key] for key in ("status", "error", "build", "test_result")
                               if key in previous}
            result = agent.run(repair_feedback, console=console, max_turns=max_turns)
            
            entry["status"] = result["status"]
            entry["files_created"] = len(result.get("code_files", {}))

            if _has_submission(result):
                if result["status"] != "COMPLETE":
                    entry["agent_handoff"] = {"status": result["status"], "reason": result["error"]}
                    console.show(f'Frontend Implementation | {rid} - Validating retained edits',
                                 result["error"])
                # Verify build with iteration (up to max_test_iterations)
                build_iteration = 0
                max_build_iterations = max_test_iterations  # Use same iteration limit

                while build_iteration <= max_build_iterations:
                    console.show(f'Frontend Implementation | {rid} - Verifying build',
                                f'Running npm run build (attempt {build_iteration + 1}/{max_build_iterations + 1})')

                    build_result = verify_frontend_build(output_dir / "frontend", console)
                    entry["build"] = build_result

                    if build_result["status"] == "PASSED":
                        # Build successful, proceed to tests
                        break

                    # Build failed
                    if build_iteration == 0:
                        # First failure, record it
                        entry["status"] = "BUILD_FAILED"

                    console.show(f'Frontend Implementation | {rid} - BUILD_FAILED',
                                f'Attempt {build_iteration + 1}: {build_result.get("error", "Build compilation errors")}')
                    if "stderr" in build_result:
                        console.show(f'Frontend Implementation | {rid} - Build stderr',
                                    build_result["stderr"][:500])

                    # Try to fix build errors
                    if build_iteration < max_build_iterations:
                        build_iteration += 1
                        console.show(f'Frontend Implementation | {rid} - Attempting fix',
                                    f'Iteration {build_iteration}: Analyzing build errors')

                        # Prepare feedback for agent
                        build_feedback = {
                            "type": "build_error",
                            "iteration": build_iteration,
                            "error": build_result.get("error", "Build failed"),
                            "stderr": build_result.get("stderr", ""),
                            "instruction": (
                                "The build failed with the errors shown above. "
                                "Please analyze the errors and fix the issues. "
                                "Focus on TypeScript errors, import issues, and syntax problems."
                            )
                        }

                        # Re-run agent with build feedback
                        try:
                            fix_result = agent.run(build_feedback, console=console, max_turns=max_turns // 2)
                            if not _has_changes(fix_result):
                                console.show(f'Frontend Implementation | {rid} - Fix attempt failed',
                                            fix_result.get("error", "No files changed; keeping the current build diagnostics"))
                                break
                        except Exception as e:
                            console.show(f'Frontend Implementation | {rid} - Fix attempt error',
                                        f'{type(e).__name__}: {str(e)}')
                            break
                    else:
                        # Max iterations reached
                        console.show(f'Frontend Implementation | {rid} - Max build iterations reached',
                                    f'Build still failing after {max_build_iterations} attempts')
                        break

                # Check final build status
                if build_result["status"] == "FAILED":
                    entry["status"] = "BUILD_FAILED"
                    entry["build_iterations"] = build_iteration
                    report["summary"]["failed"] += 1
                else:
                    entry["status"] = "COMPLETE"
                    test_result = test_manager.run_requirement_tests(rid)
                    entry["test_result"] = test_result
                    test_iteration = 0

                    while test_result["status"] == "FAILED" and test_iteration < max_test_iterations:
                        test_iteration += 1
                        entry["test_iterations"] = test_iteration
                        console.show(f'Frontend Implementation | {rid} - Test iteration {test_iteration}',
                                     f"Failed: {test_result['failed']}/{test_result['total']}")
                        fix_result = agent.run({
                            "type": "test_failure",
                            "iteration": test_iteration,
                            "feedback": test_manager.get_test_feedback(test_result),
                            "instruction": "Fix the implementation for the reported E2E failures.",
                        }, console=console, max_turns=max_turns // 2)
                        if not _has_changes(fix_result):
                            console.show(f'Frontend Implementation | {rid} - No test fix applied',
                                         fix_result.get("error", "No files changed; keeping the current E2E result"))
                            break
                        entry["build"] = verify_frontend_build(output_dir / "frontend", console)
                        if entry["build"]["status"] == "FAILED":
                            entry["status"] = "BUILD_FAILED"
                            break
                        test_result = test_manager.run_requirement_tests(rid)
                        entry["test_result"] = test_result

                    entry["test_iterations"] = test_iteration
                    status = test_result["status"]
                    if status == "NO_TESTS" and "agent_handoff" in entry:
                        entry["status"] = result["status"]
                        entry["error"] = "Retained edits built successfully; no bound E2E confirms the unfinished submission."
                        report["summary"]["failed"] += 1
                    elif status in ("PASSED", "NO_TESTS"):
                        report["summary"]["completed"] += 1
                    else:
                        if entry["status"] != "BUILD_FAILED":
                            entry["status"] = "TESTS_FAILED" if status == "FAILED" else "TEST_EXECUTION_FAILED"
                        report["summary"]["failed"] += 1
                    console.show(f'Frontend Implementation | {rid} - {entry["status"]}',
                                 f"E2E: {status}")
            elif result["status"] == "NOT_IMPLEMENTED":
                entry["note"] = result.get("note", "")
                entry["error"] = result.get("error", "")
                paths = test_manager.test_catalog.bindings[rid]
                if paths:
                    entry["test_result"] = {"status": "NOT_RUN", "test_paths": paths}
                report["summary"]["failed" if paths else "skipped"] += 1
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
    
    if reused:
        build = verify_frontend_build(output_dir / "frontend", console)
        for rid in reused:
            entry = report["requirements"][rid]
            entry["build"] = build
            if build["status"] == "FAILED":
                entry["status"] = "BUILD_FAILED"
                entry.pop("test_result", None)
            else:
                try:
                    result = test_manager.run_requirement_tests(rid)
                except (ValueError, RuntimeError, OSError) as error:
                    result = {"status": "EXECUTION_FAILED", "details": [str(error)]}
                entry["test_result"] = result
                if result["status"] not in ("PASSED", "NO_TESTS"):
                    entry["status"] = "TESTS_FAILED" if result["status"] == "FAILED" else "TEST_EXECUTION_FAILED"
            if entry["status"] != "COMPLETE":
                report["summary"]["completed"] -= 1
                report["summary"]["failed"] += 1

    workspace_build_failed = False
    if design_has_warnings:
        build = verify_frontend_build(output_dir, console)
        report["verification"] = {"workspace_build": build}
        workspace_build_failed = build["status"] != "PASSED"
        console.show("Frontend Implementation | Workspace build",
                     build.get("stderr") or build.get("error") or "Frontend and backend built successfully")

    if report["summary"]["failed"] or workspace_build_failed:
        report["status"] = "COMPLETED_WITH_FAILURES"
    else:
        report["status"] = "COMPLETE"
    save_json(arc_dir / 'frontend_implementation.json', report)
    
    console.show('Frontend Implementation | Complete',
                f"Implemented {report['summary']['completed']}/{report['summary']['total']} requirements")
    
    return report
