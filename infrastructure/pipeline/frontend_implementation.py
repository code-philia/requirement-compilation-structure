"""Frontend implementation stage: Generate code from UI and Trigger primitives with E2E test validation.

This stage takes UI primitives and trigger primitives and generates actual
React components with data flow and event handling logic, then validates
with E2E tests.
"""

import subprocess
import traceback
from pathlib import Path

from infrastructure.stages.frontend.primitive_links import FrontendLinks, frontend_consumers
from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
from infrastructure.stages.frontend.implementation_agent import FrontendImplementationAgent
from infrastructure.stages.frontend.implementation_tests import FrontendImplementationWithTests
from infrastructure.stages.frontend.shared_layout import SHELL_COMPONENT, publish_shared_layout
from infrastructure.stages.frontend.ui_primitives import layout_elements, page_candidates
from infrastructure.stages.frontend.integration_repair import (
    confirmed_backend_failure, inspect_chain, repair_backend, report_chain,
)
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


def _build_feedback(result, iteration):
    return {
        "type": "build_error",
        "iteration": iteration,
        "error": result.get("error", "Build failed"),
        "stderr": result.get("stderr", ""),
        "instruction": "Fix the reported TypeScript, import or syntax errors and preserve the accepted behavior.",
    }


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
            *ui_primitives.get("analysis_issues", []),
            *design.get("analysis_issues", []),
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

    report = {
        "status": "RUNNING",
        "requirements": {},
        "summary": {"total": len(tree.leaves), "completed": 0, "failed": 0, "skipped": 0},
    }
    previous_requirements = previous_requirements or {}
    reused = []
    repair_turns = max(1, max_turns // 2)

    console.show('Frontend Implementation | Preparing tests', 'Setting up E2E test environment')
    try:
        test_manager = FrontendImplementationWithTests(input_dir, output_dir, arc_dir, tree)
        report["test_preparation"] = test_manager.prepare_tests()
    except Exception as error:
        report.update(status="FAILED", error=f"E2E preparation failed: {error}")
        report["test_preparation"] = {"status": "FAILED", "error": str(error)}
        save_json(arc_dir / 'frontend_implementation.json', report)
        return report
    console.show('Frontend Implementation | Tests',
                 f"{report['test_preparation']['test_count']} bound E2E spec files")

    backend_sources = BackendApiSources(output_dir)
    recheck_after_repair = set()
    recheck_after_layout = set()
    links = FrontendLinks(tree, ui_primitives, trigger_primitives,
                          {aid: variants[0]["primitive"] for aid, variants in api_contracts.items() if variants}, arc_dir)
    app_shell = ui_primitives.get("app_shell")
    shared_ids = layout_elements(ui_primitives)
    shell_path = output_dir / SHELL_COMPONENT
    layout_consumers = {owner for page in ui_primitives["pages"].values() if page.get("layout")
                        for owner in page.get("requirements", [])}

    def shell_sources():
        return {path.name: path.read_bytes() for path in shell_path.parent.glob("AppShell.*") if path.is_file()}

    def check_build(require_layout=False):
        if app_shell and (require_layout or shell_path.is_file()):
            if not publish_shared_layout(output_dir, ui_primitives):
                return {"status": "FAILED", "error": "Wire Application through app-layout.generated in the app entry."}
            if require_layout and not shell_path.is_file():
                return {"status": "FAILED", "error": f"Implement the shared AppShell export in {SHELL_COMPONENT}."}
        return verify_frontend_build(output_dir / "frontend", console)

    order, visits, invalidated = list(tree.leaves), {}, set()
    change_cursor = 0
    for idx, rid in enumerate(order, 1):
        visits[rid] = visits.get(rid, 0) + 1
        previous = previous_requirements.get(rid, {}) if rid not in invalidated else {}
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
        if failure := next((warning for warning in warnings if warning.get("type") == "ui_proposal_rejected"), None):
            paths = test_manager.test_catalog.bindings[rid]
            entry.update(status="UI_DESIGN_FAILED", error="UI design exhausted its local repair budget",
                         design_failure=failure)
            if paths:
                entry["test_result"] = {"status": "NOT_RUN", "test_paths": paths}
            report["requirements"][rid] = entry
            report["summary"]["failed"] += 1
            console.show(f'Frontend Implementation | {rid} - UI_DESIGN_FAILED', entry["error"])
            continue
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
            pages = page_candidates(ui_primitives.get("pages", {}), requirement, tree.leaf_dependencies[rid])
        
        entry["ui_elements"] = len(ui_elements)
        entry["triggers"] = len(triggers)
        entry["pages"] = len(pages)
        
        # Implement using frontend agent with global error analysis
        edits = app_shell.get("edits", {}).get(rid, []) if app_shell else []
        requires_layout = rid in layout_consumers or bool(edits)
        shell_before = shell_sources() if app_shell else {}
        try:
            images = requirement_image_records(tree, rid)
            layout_context = None
            if app_shell:
                missing_shell = shell_path.name not in shell_before
                editable = bool(edits) or (requires_layout and missing_shell)
                reference = app_shell.get("reference")
                current_reference = bool(reference) and any(image.get("reference") == reference for image in images)
                if editable:
                    if reference:
                        images.append({"reference": reference})
                    if missing_shell:
                        initial = app_shell.get("edits", {}).get(app_shell["requirement_id"], [])
                        for eid in initial:
                            ui_elements.setdefault(eid, ui_primitives["elements"][eid])
                layout_context = {"root": app_shell["root"], "editable": editable,
                                  "element_edits": edits, "used_by_current_requirement": rid in layout_consumers,
                                  "regions": [{"id": eid, "slot": element["slot"]}
                                              for eid, element in shared_ids.items() if "slot" in element]}
                if reference and (editable or current_reference):
                    layout_context.update(reference=reference, reference_also_for_requirement=current_reference)
                if requires_layout:
                    entry["layout"] = app_shell["root"]
                    publish_shared_layout(output_dir, ui_primitives)
            contracts = {api_id: api_contracts.get(api_id, []) for api_id in sorted(api_ids)}
            agent = FrontendImplementationAgent(
                requirement_id=rid,
                ui_elements=ui_elements,
                triggers=triggers,
                pages=pages,
                output_dir=output_dir,
                arc_dir=arc_dir,
                requirement=requirement,
                related_consumers=frontend_consumers(tree, ui_primitives, trigger_primitives, rid),
                design_links=links,
                scenario_steps=scenario_steps,
                api_contracts=contracts,
                api_implementations={api_id: backend_sources.locate(api_id, variants)
                                     for api_id, variants in contracts.items()},
                design_warnings=warnings,
                image_records=images,
                shared_layout=layout_context,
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

                    build_result = check_build(requires_layout)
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
                        # Re-run agent with build feedback
                        try:
                            fix_result = agent.run(_build_feedback(build_result, build_iteration),
                                                   console=console, max_turns=repair_turns)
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
                    changed_paths = set(result.get("changed_paths", []))
                    session_exhausted = False
                    backend_blocked = False
                    diagnosed_result = None

                    while test_result["status"] == "FAILED" and test_iteration < max_test_iterations:
                        test_iteration += 1
                        entry["test_iterations"] = test_iteration
                        console.show(f'Frontend Implementation | {rid} - Test iteration {test_iteration}',
                                     f"Failed: {test_result['failed']}/{test_result['total']}")
                        chain = inspect_chain(output_dir, contracts, test_result, changed_paths)
                        diagnosed_result = test_result
                        entry["integration_diagnostics"] = report_chain(chain)
                        fix_result = agent.run({
                            "type": "test_failure",
                            "iteration": test_iteration,
                            "feedback": test_manager.get_test_feedback(test_result),
                            "integration_chain": chain,
                            "instruction": "Trace the failing step through the UI, actual HTTP request, primitive "
                                           "signature, backend implementation and response. Fix a defect in the frontend "
                                           "when supported by the evidence. Use the observed HTTP responses to locate backend "
                                           "failures and keep the frontend request aligned with the declared API.",
                        }, console=console, max_turns=repair_turns)
                        session_exhausted = fix_result["status"] == "EXHAUSTED"
                        changed_paths.update(fix_result.get("changed_paths", []))
                        if not _has_changes(fix_result):
                            backend_blocked = confirmed_backend_failure(chain)
                            console.show(f'Frontend Implementation | {rid} - No test fix applied',
                                         fix_result.get("error", "No files changed; keeping the current E2E result"))
                            break
                        entry["build"] = check_build(requires_layout)
                        if entry["build"]["status"] == "FAILED":
                            console.show(f'Frontend Implementation | {rid} - Repairing build after test fix',
                                         entry["build"].get("stderr") or entry["build"].get("error", "Build failed"))
                            build_fix = agent.run(_build_feedback(entry["build"], test_iteration),
                                                  console=console, max_turns=repair_turns)
                            changed_paths.update(build_fix.get("changed_paths", []))
                            if _has_changes(build_fix):
                                entry["build"] = check_build(requires_layout)
                            if entry["build"]["status"] == "FAILED":
                                entry["status"] = "BUILD_FAILED"
                                break
                        test_result = test_manager.run_requirement_tests(rid)
                        entry["test_result"] = test_result
                        if session_exhausted and test_result["status"] == "FAILED":
                            chain = inspect_chain(output_dir, contracts, test_result, changed_paths)
                            diagnosed_result = test_result
                            entry["integration_diagnostics"] = report_chain(chain)
                            if confirmed_backend_failure(chain):
                                break

                    if test_result["status"] in {"FAILED", "EXECUTION_FAILED"} and entry["status"] != "BUILD_FAILED":
                        if diagnosed_result is not test_result:
                            chain = inspect_chain(output_dir, contracts, test_result, changed_paths)
                            entry["integration_diagnostics"] = report_chain(chain)
                        reached_limit = test_iteration >= max_test_iterations or session_exhausted
                        if test_result["status"] == "FAILED" and (reached_limit or backend_blocked):
                            if session_exhausted:
                                reason = "MODEL_TURN_LIMIT"
                            elif reached_limit:
                                reason = "E2E_ITERATION_LIMIT"
                            else:
                                reason = "CONFIRMED_BACKEND_FAILURE"
                            entry["backend_handoff_reason"] = reason
                            recovery = repair_backend(output_dir, arc_dir, rid, contracts, chain,
                                                      test_manager.get_test_feedback(test_result),
                                                      max_turns=repair_turns, console=console)
                            recovery["initial_failure"] = {"failed": test_result["failed"],
                                                           "chain": entry["integration_diagnostics"]}
                            entry["backend_repair"] = recovery
                            console.show(f'Frontend Implementation | {rid} - Backend repair',
                                         f'{reason} → {recovery["status"]}'
                                         + (f'\n{recovery["finding"]}' if recovery.get("finding") else ""))
                            if recovery["status"] == "BACKEND_REPAIRED":
                                backend_sources = BackendApiSources(output_dir)
                                signatures = set(recovery["signatures"])
                                shared = any(path.startswith("backend/src/auth") or path in {
                                    "backend/src/app.ts", "backend/src/api/register.ts"}
                                    for path in recovery["changed_files"])
                                for earlier in report["requirements"]:
                                    earlier_signatures = {contract["primitive"].get("signature")
                                                          for api_id in apis_by_requirement.get(earlier, ())
                                                          for contract in api_contracts[api_id]}
                                    if shared or signatures & earlier_signatures:
                                        recheck_after_repair.add(earlier)
                                test_result = test_manager.run_requirement_tests(rid)
                                entry["test_result"] = test_result
                                recovery["e2e_status"] = test_result["status"]
                                if test_result["status"] == "FAILED":
                                    remaining = inspect_chain(output_dir, contracts, test_result, changed_paths)
                                    entry["integration_diagnostics"] = report_chain(remaining)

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
                            entry["status"] = {"FAILED": "TESTS_FAILED",
                                               "PREREQUISITE_FAILED": "TESTS_PREREQUISITE_FAILED"}.get(
                                                   status, "TEST_EXECUTION_FAILED")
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
        if app_shell and shell_sources() != shell_before:
            recheck_after_layout.update(owner for owner in layout_consumers - {rid}
                                        if report["requirements"].get(owner, {}).get("status") == "COMPLETE")
        
        changes = links.changes[change_cursor:]
        change_cursor += len(changes)
        affected = {owner for change in changes for owner in change["affected_requirements"]}
        invalidated.update(affected - {rid})
        for owner in sorted(affected - {rid}):
            if not visits.get(owner) or owner in order[idx:]:
                continue
            if visits[owner] < 2:
                order.append(owner)
            else:
                report["requirements"][owner]["status"] = "DESIGN_UPDATE_PENDING"
                report["requirements"][owner]["error"] = "Design changed after the bounded consumer repair pass"
        entry["implementation_passes"] = visits[rid]
        # Save checkpoint
        save_json(arc_dir / 'frontend_implementation.json', report)
    
    recheck = [rid for rid in report["requirements"]
               if (rid in reused or rid in recheck_after_repair or rid in recheck_after_layout) and report["requirements"][rid]["status"] in
                                    {"COMPLETE", "TESTS_FAILED", "TESTS_PREREQUISITE_FAILED", "TEST_EXECUTION_FAILED"}]
    if recheck:
        build = check_build(bool(set(recheck) & layout_consumers))
        for rid in recheck:
            entry = report["requirements"][rid]
            was_complete = entry["status"] == "COMPLETE"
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
                if result["status"] in ("PASSED", "NO_TESTS"):
                    entry["status"] = "COMPLETE"
                else:
                    entry["status"] = {"FAILED": "TESTS_FAILED", "PREREQUISITE_FAILED": "TESTS_PREREQUISITE_FAILED"}.get(
                        result["status"], "TEST_EXECUTION_FAILED")
            if rid in recheck_after_repair:
                entry["rechecked_after_backend_repair"] = True
            if rid in recheck_after_layout:
                entry["rechecked_after_layout_change"] = True
            is_complete = entry["status"] == "COMPLETE"
            report["summary"]["completed"] += int(is_complete) - int(was_complete)
            report["summary"]["failed"] += int(was_complete) - int(is_complete)

    workspace_build_failed = False
    if design_has_warnings:
        build = verify_frontend_build(output_dir, console)
        report["verification"] = {"workspace_build": build}
        workspace_build_failed = build["status"] != "PASSED"
        console.show("Frontend Implementation | Workspace build",
                     build.get("stderr") or build.get("error") or "Frontend and backend built successfully")

    report["summary"]["completed"] = sum(item.get("status") == "COMPLETE" for item in report["requirements"].values())
    report["summary"]["skipped"] = sum(item.get("status") == "SKIPPED" for item in report["requirements"].values())
    report["summary"]["failed"] = report["summary"]["total"] - report["summary"]["completed"] - report["summary"]["skipped"]
    if report["summary"]["failed"] or workspace_build_failed:
        report["status"] = "COMPLETED_WITH_FAILURES"
    else:
        report["status"] = "COMPLETE"
    save_json(arc_dir / 'frontend_implementation.json', report)
    
    console.show('Frontend Implementation | Complete',
                f"Implemented {report['summary']['completed']}/{report['summary']['total']} requirements")
    
    return report
