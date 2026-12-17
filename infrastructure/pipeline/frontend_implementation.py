"""Frontend implementation stage: Generate code from UI and Trigger primitives with E2E test validation.

This stage takes UI primitives and trigger primitives and generates actual
React components with data flow and event handling logic, then validates
with E2E tests.
"""

import subprocess
import traceback
from pathlib import Path

from infrastructure.pipeline.frontend_resume import REUSABLE
from infrastructure.shared.models.text import ModelRequestError
from infrastructure.shared.project.build_cache import WorkspaceBuildCache
from infrastructure.shared.project.recovery import ApplicationRecovery, verify_application
from infrastructure.stages.obligations import field_evidence
from infrastructure.shared.agent.repair import recover_batches, repair_once
from infrastructure.stages.regression import repair_regressions
from infrastructure.stages.verifier import (ReviewGate, record_type_conflicts, review_task, review_summary,
                                            repair_feedback as review_feedback)
from infrastructure.config import CompilerConfig, load_compiler_config
from infrastructure.stages.backend.primitive_links import requirement_apis
from infrastructure.stages.frontend.primitive_links import FrontendLinks, frontend_consumers
from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
from infrastructure.stages.frontend.implementation_agent import FrontendImplementationAgent
from infrastructure.stages.frontend.implementation_tests import FrontendImplementationWithTests
from infrastructure.stages.frontend.responsibilities import rule_context
from infrastructure.stages.frontend.screenshot_guidance import shared_layout_image_records
from infrastructure.stages.frontend.shared_layout import SHELL_COMPONENT, publish_shared_layout
from infrastructure.stages.frontend.trigger_primitives import scoped_triggers
from infrastructure.stages.frontend.ui_primitives import layout_elements, page_candidates, parse_api_binding
from infrastructure.stages.frontend.integration_repair import (
    confirmed_backend_failure, inspect_chain, report_chain,
)
from infrastructure.stages.requirements.images import requirement_image_records
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.debug import get_debug_session, set_debug_call_context
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'implement_frontend'


def _has_changes(result: dict) -> bool:
    return bool(result.get("changed_paths") or result.get("dependencies_installed"))


def _has_submission(result: dict) -> bool:
    if result.get("pending_batches"):
        return False
    return result["status"] == "COMPLETE" or (
        result["status"] in {"INCOMPLETE", "EXHAUSTED"} and _has_changes(result)
    )


def _build_feedback(result):
    return {
        "type": "build_error",
        "error": result.get("error", "Build failed"),
        "stderr": result.get("stderr", ""),
        "instruction": "Fix the reported TypeScript, import or syntax errors and preserve the accepted behavior.",
    }


def verify_frontend_build(project_dir: Path, console: DemoConsole, *, builds=None) -> dict:
    """Check a frontend or the full workspace with the same per-run build records."""
    try:
        frontend = project_dir.name == "frontend" if builds is None else project_dir != builds.root
        builds = builds or WorkspaceBuildCache(project_dir.parent if frontend else project_dir)
        result = builds.build("frontend" if frontend else None)
        if result["returncode"] == 0:
            return {"status": "PASSED", "reused": result["reused"]}
        error_msg = "\n".join(output.strip()[-2000:] for output in
                              (result["stdout"], result["stderr"]) if output.strip())
        return {"status": "FAILED", "error": "Build compilation failed", "stderr": error_msg}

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


def _e2e_status(result):
    return {"PASSED": "COMPLETE", "NO_TESTS": "COMPLETE", "FAILED": "TESTS_FAILED"}.get(
        result["status"], "TEST_EXECUTION_FAILED")


def implement_frontend(input_dir: Path, arc_dir: Path, pause: bool = False, max_turns: int | None = None,
                       max_test_iterations: int | None = None, *, max_build_iterations: int | None = None,
                       max_obligation_iterations: int | None = None, previous_requirements: dict | None = None,
                       compiler_config: CompilerConfig | None = None, builds=None):
    """Frontend implementation stage: Generate code from UI and Trigger primitives with testing.

    This stage:
    1. Loads UI primitives and Trigger primitives
    2. Prepares E2E test environment
    3. For each requirement:
       a. Generates React components with agent
       b. Verifies build compiles
       c. Checks implementation obligations
       d. Runs the supplied E2E tests
       e. Repairs the failing gate and validates again from build

    Args:
        input_dir: Input directory with requirements and tests/
        arc_dir: Arc directory containing ui_primitives.json and trigger_primitives.json
        pause: Whether to pause after displays
        max_turns: Optional turn limit for direct calls
        max_test_iterations: Optional E2E repair limit for direct calls
        max_build_iterations: Optional build repair limit for direct calls
        max_obligation_iterations: Optional obligation repair limit for direct calls
        previous_requirements: Saved outcomes to continue in the current workspace
        compiler_config: Shared implementation budgets for this compiler run

    Returns:
        Implementation report with status for each requirement
    """
    settings = compiler_config or load_compiler_config()
    invocation_limit = max_turns
    batch_turns = settings.implementation_batch_turns if max_turns is None else max_turns
    max_turns = settings.agent_max_turns if max_turns is None else max_turns
    output_dir = arc_dir.parent.resolve()
    builds = builds or WorkspaceBuildCache(output_dir)
    console = DemoConsole(pause)

    console.show('Frontend Implementation | Starting',
                 'Implementing frontend from UI and Trigger primitives with E2E tests')

    # Load inputs
    try:
        requirements = read_artifact(arc_dir, "requirements.json")
        ui_primitives = (read_artifact(arc_dir, "ui_primitives.json")
                         if (arc_dir / "ui_primitives.json").is_file() else
                         {"pages": {}, "elements": {}, "requirements": {}})
        trigger_primitives = (read_artifact(arc_dir, "trigger_primitives.json")
                              if (arc_dir / "trigger_primitives.json").is_file() else
                              {"triggers": {}, "requirements": {}, "steps": {}})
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
    design_has_warnings = design.get("status") not in {"COMPLETE", "GREEN"}
    design_warnings = {}
    for owner, analysis in ui_primitives.get("obligations", {}).items():
        if analysis.get("unresolved"):
            design_has_warnings = True
            design_warnings[owner] = [{"requirement": owner, "type": "unresolved_bindings",
                                       "details": analysis["unresolved"]}]
    if design_has_warnings:
        for issue in [
            *ui_primitives.get("analysis_issues", []),
            *design.get("analysis_issues", []),
            *ui_primitives.get("obligation_verification", {}).get("issues", []),
            *trigger_primitives.get("validation", {}).get("errors", []),
            *design.get("trigger_verification", {}).get("issues", []),
        ]:
            rid = issue.get("requirement") or issue.get("requirement_id")
            if rid and issue not in design_warnings.get(rid, []):
                design_warnings.setdefault(rid, []).append(issue)
    api_contracts = {}
    apis_by_requirement = {}
    if (arc_dir / "backend_design.json").is_file():
        backend = read_artifact(arc_dir, "backend_design.json")
        apis_by_requirement = requirement_apis(backend)
        for owner, design in backend.get("requirements", {}).items():
            if design.get("status") not in {"COMPLETE", "PARTIAL"}:
                continue
            for primitive in design.get("primitives", []):
                if primitive.get("type") == "api" and primitive.get("id"):
                    api_contracts.setdefault(primitive["id"], []).append({
                        "requirement_id": owner, "primitive": primitive,
                    })

    console.show('Frontend Implementation | Inputs loaded',
                f'Requirements: {len(tree.leaves)}, '
                f'UI Elements: {len(ui_primitives.get("elements", {}))}, '
                f'Triggers: {len(trigger_primitives.get("triggers", {}))}')

    backend_impl = {}
    # Check Backend implementation status before starting Frontend
    console.show('Frontend Implementation | Checking Backend',
                'Verifying Backend implementation status')

    try:
        if not (arc_dir / "backend_implementation.json").is_file():
            raise FileNotFoundError("backend_implementation.json")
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


        elif backend_status in {"PARTIAL", "READY_WITH_WARNINGS"}:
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

    # Publish a complete snapshot even if the first retry precedes many accepted leaves.
    previous_requirements = previous_requirements or {}
    entries = {rid: dict(previous_requirements[rid]) for rid in tree.leaves if rid in previous_requirements}
    report = {
        "status": "RUNNING",
        "requirements": entries,
    }
    schema = read_artifact(arc_dir, "db_schema.json") if (arc_dir / "db_schema.json").is_file() else {}
    verifier = ReviewGate(output_dir, "frontend", settings)

    trigger_backend = {"requirements": apis_by_requirement,
                       "apis": {aid: variants[0]["primitive"] for aid, variants in api_contracts.items()}}

    def trigger_scope(rid):
        linked = scoped_triggers(trigger_primitives, trigger_backend, rid)
        ids = set(apis_by_requirement.get(rid, ()))
        for trigger in linked.values():
            ids.update(trigger.get("control_flow_obligations", []))
            ids.update(a["api"] for a in trigger.get("action", []) if a.get("kind") == "api" and a.get("api"))
        return linked, ids

    def frontend_review_task(rid, entry):
        linked, ids = trigger_scope(rid)
        primitives = []
        for aid in sorted(ids):
            for contract in api_contracts.get(aid, []):
                if contract["primitive"] not in primitives:
                    primitives.append(contract["primitive"])
        batches = entry.get("implementation_batches", {}).get("assignments", [])
        assigned = [key for group in batches for key in group]
        task = review_task(tree, schema, rid, primitives, ui=ui_primitives,
                           triggers={**trigger_primitives, "triggers": linked},
                           assigned=assigned)
        # Older checkpoints and incomplete designs may lack assignment records.
        task["check_ids"] = list(dict.fromkeys([*task["check_ids"], *ui_primitives["requirements"].get(rid, []),
            *trigger_primitives["requirements"].get(rid, []), *task["pages"], *sorted(ids)]))
        task["design_warnings"] = design_warnings.get(rid, [])
        return task

    def verify_frontend_obligations(rid, entry, changed, *, can_repair):
        verdict = verifier.check(entry, lambda: frontend_review_task(rid, entry), changed,
                                 tree=tree, consumers=report["requirements"],
                                 can_repair=can_repair)
        console.show(f"Frontend review | {rid}", f"{verdict['mode']} / {verdict['status']}")
        return verdict

    def checkpoint():
        completed = sum(item["status"] == "COMPLETE" for item in entries.values())
        skipped = sum(item["status"] == "SKIPPED" for item in entries.values())
        report["summary"] = {"total": len(tree.leaves), "completed": completed, "skipped": skipped,
                             "failed": len(entries) - completed - skipped}
        if len(entries) < len(tree.leaves):
            report["summary"]["pending"] = len(tree.leaves) - len(entries)
        report["verifier"] = review_summary(report, settings)
        save_json(arc_dir / "frontend_implementation.json", report)

    reused = {rid for rid, item in entries.items() if settings.stage_end_checks and item["status"] == "COMPLETE"}
    if settings.verifier_mode != "off":
        for rid in reused:
            verifier.subjects[rid] = set(frontend_review_task(rid, entries[rid])["check_ids"]) - {rid}
    budgets = settings.repair_budgets()
    if max_test_iterations is not None:
        budgets.update(build=max_test_iterations, test=max_test_iterations)
    if max_build_iterations is not None:
        budgets["build"] = max_build_iterations
    if max_obligation_iterations is not None:
        budgets["obligation"] = max_obligation_iterations
    report["repair_budgets"] = budgets
    report["agent_max_turns"] = max_turns
    report["implementation_batch_turns"] = batch_turns
    checkpoint()

    console.show('Frontend Implementation | Preparing tests', 'Setting up E2E test environment')
    test_manager = FrontendImplementationWithTests(input_dir, output_dir, arc_dir, tree)
    try:
        report["test_preparation"] = test_manager.prepare_tests()
        if report["test_preparation"].get("test_count"):
            report["test_preparation"]["checkpoint"] = ApplicationRecovery(output_dir, builds).checkpoint(
                f"{STAGE}/tests", restore=False)
    except Exception as error:
        report["test_preparation"] = {"status": "FAILED", "error": str(error)}
        test_manager.preparation_error = str(error)
        checkpoint()
    console.show('Frontend Implementation | Tests',
                 f"{report['test_preparation'].get('test_count', 0)} bound E2E spec files")

    backend_sources = BackendApiSources(output_dir)
    recheck_after_layout = set()
    links = FrontendLinks(tree, ui_primitives, trigger_primitives,
                          trigger_backend["apis"])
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
        return verify_frontend_build(output_dir / "frontend", console, builds=builds)

    def prepare_agent(rid, entry):
        requirement = {**tree.requirements[rid], "ancestor_context": tree.ancestor_context(rid),
                       **rule_context(ui_primitives, rid)}
        # Get UI elements for this requirement
        element_ids = ui_primitives.get("requirements", {}).get(rid, [])
        warnings = list(design_warnings.get(rid, []))
        server = backend_impl.get("requirements", {}).get(rid, {})
        if (server.get("design_fallback") or rid in backend_impl.get("unverified_contracts", ())
                or not apis_by_requirement.get(rid)):
            hints = backend_sources.route_hints(server.get("changed_files", []))
            if hints or server.get("design_fallback"):
                warnings.append({"type": "incomplete_api_design", "route_candidates": hints,
                                 "server_summary": (server.get("summary") or "")[:600],
                                 "instruction": "Confirm actual handlers before use. Shared files may contain unrelated routes."})
        if (not element_ids or rid not in trigger_primitives.get("requirements", {})
                or any(warning.get("type") == "ui_proposal_rejected" for warning in warnings)):
            entry["design_fallback"] = True
            warnings = [*warnings, {"type": "requirement_driven_implementation",
                "instruction": "Design is incomplete. Implement this requirement from its source, screenshots, "
                               "scenarios and read-only acceptance tests. Inspect existing frontend and backend "
                               "sources, reuse the application layout and routes, and preserve earlier features."}]

        # Collect UI elements
        ui_elements = {}
        for eid in element_ids:
            if eid in ui_primitives["elements"]:
                ui_elements[eid] = ui_primitives["elements"][eid]

        triggers, api_ids = trigger_scope(rid)
        scoped_framework = {**trigger_primitives, "triggers": {**trigger_primitives["triggers"], **triggers}}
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
        images = requirement_image_records(tree, rid)
        layout_context = None
        if app_shell:
            missing_shell = not shell_path.is_file()
            editable = bool(edits) or (requires_layout and missing_shell)
            layout_images = []
            if editable:
                layout_images = shared_layout_image_records(tree, app_shell, images)
                images.extend(layout_images)
                if missing_shell:
                    initial = app_shell.get("edits", {}).get(app_shell["requirement_id"], [])
                    for eid in initial:
                        ui_elements.setdefault(eid, ui_primitives["elements"][eid])
            layout_context = {"root": app_shell["root"], "editable": editable,
                              "element_edits": edits, "used_by_current_requirement": rid in layout_consumers,
                              "regions": [{"id": eid, "slot": element["slot"]}
                                          for eid, element in shared_ids.items() if "slot" in element]}
            if layout_images:
                layout_context["layout_only_images"] = list(dict.fromkeys(
                    image["reference"] for image in layout_images))
            if requires_layout:
                entry["layout"] = app_shell["root"]
                publish_shared_layout(output_dir, ui_primitives)
        contracts = {api_id: api_contracts.get(api_id, []) for api_id in sorted(api_ids)}
        binding_ids = {parse_api_binding(path)[0] for element in ui_elements.values()
                       for path in element.get("api_mapping", {}).values()}
        shared_ids_for_bindings = binding_ids - api_ids - {""}
        support = schema.get("requirement_support", {}).get(rid, {})
        agent = FrontendImplementationAgent(
            canonical_fields=field_evidence(
                schema, support.get("obligation"),
                *(variant["primitive"].get("data_obligation")
                  for variants in contracts.values() for variant in variants)),
            inherited_obligations=support.get("inherited_obligations"),
            requirement_id=rid,
            ui_elements=ui_elements,
            triggers=triggers,
            pages=pages,
            output_dir=output_dir,
            arc_dir=arc_dir,
            requirement=requirement,
            related_consumers=frontend_consumers(tree, ui_primitives, scoped_framework, rid,
                accepted={owner for owner, item in entries.items() if item["status"] == "COMPLETE"}),
            design_links=links,
            scenario_steps=scenario_steps,
            api_contracts=contracts,
            shared_contracts={key: api_contracts.get(key, []) for key in shared_ids_for_bindings},
            api_implementations={api_id: backend_sources.locate(api_id, variants)
                                 for api_id, variants in contracts.items()},
            design_warnings=warnings,
            image_records=images,
            shared_layout=layout_context,
            acceptance_specs=test_manager.prompt_specs(rid),
            max_turns=batch_turns
        )

        return agent, requires_layout, contracts

    for idx, rid in enumerate(tree.leaves, 1):
        set_debug_call_context(stage=STAGE, step="implementation", requirement_ids=(rid,))
        previous = previous_requirements.get(rid, {})
        if previous.get("status") in REUSABLE:
            debug = get_debug_session()
            if debug:
                debug.checkpoint(f"[{STAGE}] Requirement {rid} reused", stage=STAGE,
                                 requirement_id=rid, status="REUSED")
            continue
        reused.discard(rid)
        requirement_name = tree.requirements[rid].get("name", rid)

        console.show(f'Frontend Implementation | {rid} ({idx}/{len(tree.leaves)})',
                    f'Implementing: {requirement_name}')

        entry = {
            "requirement_id": rid,
            "requirement_name": requirement_name,
            "status": "PENDING"
        }

        shell_before = shell_sources() if app_shell and settings.stage_end_checks else {}
        retained = {path for path in previous.get("changed_files", []) if (output_dir / path).is_file()}
        changed_paths = set()
        agent = None
        try:
            verifier.begin(rid, retained=retained)
            agent, requires_layout, contracts = prepare_agent(rid, entry)
            repair_feedback = {key: previous[key] for key in ("status", "error", "build", "test_result")
                               if key in previous}
            if previous.get("status") == "ERROR" and previous.get("error", "").startswith("Text model request failed"):
                repair_feedback = {}
            if previous:
                repair_feedback["continue"] = "Inspect existing code, keep working edits and finish this requirement."
                if retained:
                    repair_feedback["retained_files"] = sorted(retained)
            result = agent.run(repair_feedback, console=console, max_turns=invocation_limit)

            repairs = entry["repair_iterations"] = dict.fromkeys(budgets, 0)

            def interrupted_build():
                build = check_build(requires_layout)
                return _build_feedback(build) if build["status"] != "PASSED" else None

            result = recover_batches(agent, result, check=interrupted_build, counts=repairs,
                                     budgets=budgets, console=console, max_turns=max_turns)
            if "implementation_batches" in result:
                entry["implementation_batches"] = result["implementation_batches"]
                entry["batch_turns"] = result.get("batch_turns", [])
            changed_paths.update(result.get("changed_paths", []))
            entry["status"] = result["status"]
            if result.get("summary"):
                entry["summary"] = result["summary"]
            entry["files_created"] = len(result.get("code_files", {}))

            if _has_submission(result):
                if result["status"] != "COMPLETE":
                    entry["agent_handoff"] = {"status": result["status"], "reason": result["error"]}
                    console.show(f'Frontend Implementation | {rid} - Validating retained edits',
                                 result["error"])
                session_exhausted = False
                test_result = chain = None
                while True:
                    entry.pop("obligation", None)
                    entry.pop("test_result", None)
                    entry.pop("runtime_validation", None)
                    test_result = None
                    entry["build"] = build = check_build(requires_layout)
                    if build["status"] != "PASSED":
                        record_type_conflicts(entry, build.get("stderr", ""))
                        layer, status = "build", "BUILD_FAILED"
                        feedback = _build_feedback(build)
                    else:
                        runtime = entry["runtime_validation"] = verify_application(output_dir, builds)
                        if runtime["status"] != "PASSED":
                            entry["status"] = "RUNTIME_FAILED"
                            if repairs["build"] >= budgets["build"]:
                                break
                            repairs["build"] += 1
                            fix = agent.run({"type": "build_error", "diagnostics": runtime,
                                             "iteration": repairs["build"]},
                                            console=console, max_turns=max_turns, resume=True)
                            changed_paths.update(fix.get("changed_paths", []))
                            continue
                        entry["changed_files"] = sorted(retained | changed_paths)
                        probing = 0 < repairs["test"] < budgets["test"] and not session_exhausted
                        test_result = test_manager.run_requirement_tests(rid, fail_fast=probing)
                        entry["test_result"] = test_result
                        outcome = test_result["status"]
                        if outcome in {"PASSED", "NO_TESTS"}:
                            entry["obligation"] = obligation = verify_frontend_obligations(
                                rid, entry, entry["changed_files"], can_repair=repairs["obligation"] < budgets["obligation"])
                            if not obligation["repair"]:
                                break
                            layer, status = "obligation", "OBLIGATION_FAILED"
                            feedback = review_feedback(obligation)
                        else:
                            layer, status = "test", _e2e_status(test_result)
                            entry["status"] = status
                            if outcome == "EXECUTION_FAILED" or report["test_preparation"]["status"] == "FAILED":
                                break
                            chain = inspect_chain(output_dir, contracts, test_result, retained | changed_paths)
                            entry["integration_diagnostics"] = report_chain(chain)
                            feedback = {
                                "type": "test_failure",
                                "feedback": test_manager.get_test_feedback(test_result),
                                "integration_chain": chain,
                                "instruction": "Trace the failing step through the UI and the actual HTTP "
                                               "request and response. Fix supported frontend defects and "
                                               "preserve the supplied acceptance tests.",
                            }
                    entry["status"] = status
                    backend_blocked = layer == "test" and session_exhausted and confirmed_backend_failure(chain)
                    if repairs[layer] < budgets[layer] and not backend_blocked:
                        # A second attempt can use the same evidence without rerunning build or E2E.
                        for attempt in range(2):
                            repairs[layer] += 1
                            feedback["iteration"] = repairs[layer]
                            console.show(f'Frontend Implementation | {rid} - {status}',
                                         f'{layer} repair {repairs[layer]}/{budgets[layer]}')
                            fix, changed = repair_once(agent, feedback, root=output_dir, layer="frontend",
                                                       console=console,
                                                       max_turns=max_turns, retry=bool(attempt))
                            changed_paths.update(fix.get("changed_paths", []))
                            if layer == "test":
                                session_exhausted = fix["status"] == "EXHAUSTED"
                            if changed:
                                break
                            backend_blocked = layer == "test" and confirmed_backend_failure(chain)
                            if backend_blocked or session_exhausted or repairs[layer] >= budgets[layer]:
                                break
                        if layer == "obligation" or (changed and (fix["status"] != "ERROR" or _has_changes(fix))):
                            continue
                        entry["last_repair"] = {"layer": layer, "status": fix["status"],
                                                "reason": fix.get("error", "No net change after repair")}

                    if layer == "test" and confirmed_backend_failure(chain):
                        entry["upstream_blocker"] = {"stage": "implement_backend",
                                                     "reason": "backend_http_failure"}
                    break

                entry["build_iterations"] = repairs["build"]
                entry["test_iterations"] = repairs["test"]
                if test_result is not None:
                    outcome = test_result["status"]
                    if outcome == "NO_TESTS" and "agent_handoff" in entry:
                        entry["status"] = result["status"]
                        entry["error"] = "Retained edits built successfully; no bound E2E confirms the unfinished submission."
                    else:
                        entry["status"] = _e2e_status(test_result)
                console.show(f'Frontend Implementation | {rid} - {entry["status"]}',
                             f'E2E: {test_result["status"] if test_result else "NOT_RUN"}')
            elif result["status"] == "NOT_IMPLEMENTED":
                entry["note"] = result.get("note", "")
                entry["error"] = result.get("error", "")
                paths = test_manager.test_paths(rid)
                if paths:
                    entry["test_result"] = {"status": "NOT_RUN", "test_paths": paths}
            elif result["status"] == "EXHAUSTED":
                entry["error"] = result.get("error", "Max turns reached")
                console.show(f'Frontend Implementation | {rid} - EXHAUSTED',
                            entry["error"])
            else:
                entry["error"] = result.get("error", "Unknown error")
                entry["traceback"] = result.get("traceback")
                console.show(f'Frontend Implementation | {rid} - ERROR',
                            str(result.get("error", "Unknown"))[:100])

        except Exception as error:
            entry["status"] = "ERROR"
            entry["error"] = str(error)
            entry["traceback"] = traceback.format_exc()
            if isinstance(error, ModelRequestError) and error.status_code == 402:
                report["interruption"] = {"requirement": rid, "http_status": 402, "error": str(error)}
                if agent is not None and agent.file_tools is not None:
                    changed_paths.update(agent.file_tools.changed_paths)
            console.show(f'Frontend Implementation | {rid} - ERROR',
                        str(error)[:100])

        try:
            runtime = ApplicationRecovery(output_dir, builds).checkpoint(f"{STAGE}/{rid}")
            entry["runtime"] = runtime
            if runtime.get("restored") or runtime["status"] != "PASSED":
                entry["status"] = "RUNTIME_FAILED"
        except Exception as error:
            entry["runtime"] = {"status": "FAILED", "diagnostics": str(error)}
            entry["status"] = "RUNTIME_FAILED"

        if retained or changed_paths:
            entry["changed_files"] = sorted(retained | changed_paths)
        entries[rid] = entry
        if settings.stage_end_checks and app_shell and shell_sources() != shell_before:
            recheck_after_layout.update(owner for owner in layout_consumers - {rid}
                                        if report["requirements"].get(owner, {}).get("status") == "COMPLETE")
        # Keep interrupted regression work in the same checkpoint as the source edits.
        for owner in reused | recheck_after_layout:
            if (owner in recheck_after_layout
                    or changed_paths.intersection(entries[owner].get("changed_files", []))):
                entries[owner]["review_pending"] = True

        entry["implementation_passes"] = 1
        if "interruption" in report:
            report["status"] = "COMPLETED_WITH_FAILURES"
            checkpoint()
            debug = get_debug_session()
            if debug:
                debug.checkpoint(f"[{STAGE}] Requirement {rid}", stage=STAGE,
                                 requirement_id=rid, status=entry["status"])
            console.show("Frontend Implementation | Paused",
                         "Model HTTP 402. Restore provider balance and use --resume-frontend.")
            return report
        checkpoint()
        debug = get_debug_session()
        if debug:
            debug.checkpoint(f"[{STAGE}] Requirement {rid}", stage=STAGE,
                             requirement_id=rid, status=entry["status"])

    recheck = [rid for rid in report["requirements"]
               if (rid in reused or rid in recheck_after_layout) and report["requirements"][rid]["status"] in
                                    {"COMPLETE", "TESTS_FAILED", "TEST_EXECUTION_FAILED"}]
    if settings.stage_end_checks and recheck:
        test_failures = {}
        pending_reviews = {rid for rid in recheck if entries[rid].get("review_pending")}

        def validate_regression(rid, entry, can_repair):
            entry["build"] = build = check_build(rid in layout_consumers)
            if build["status"] != "PASSED":
                return _build_feedback(build)
            entry["runtime_validation"] = runtime = verify_application(output_dir, builds)
            if runtime["status"] != "PASSED":
                return {"type": "build_error", "diagnostics": runtime}
            required = rid in test_failures or entry.get("test_result", {}).get("status") == "PASSED"
            entry["test_result"] = result = test_manager.run_requirement_tests(rid)
            if result["status"] == "FAILED":
                return {"type": "test_failure", "feedback": test_manager.get_test_feedback(result)}
            if _e2e_status(result) != "COMPLETE" or (required and result["status"] != "PASSED"):
                raise RuntimeError(f"Unable to validate {rid} after repair: {result['status']}")
            if rid in pending_reviews:
                entry.pop("review_pending", None)
                entry["obligation"] = verify_frontend_obligations(
                    rid, entry, entry.get("changed_files", []), can_repair=can_repair)
            return None

        build = check_build(bool(set(recheck) & layout_consumers))
        for rid in recheck:
            entry = report["requirements"][rid]
            entry["build"] = build
            if build["status"] == "FAILED":
                entry["status"] = "BUILD_FAILED"
                entry.pop("test_result", None)
                entry.pop("obligation", None)
            else:
                try:
                    result = test_manager.run_requirement_tests(rid)
                except (ValueError, RuntimeError, OSError) as error:
                    result = {"status": "EXECUTION_FAILED", "details": [str(error)]}
                prior_test = entry.get("test_result") or {}
                if result["status"] == "NO_TESTS" and prior_test.get("status") in {"PASSED", "FAILED"}:
                    result = {"status": "EXECUTION_FAILED", "test_paths": prior_test.get("test_paths", []),
                              "details": ["Previously bound tests are missing from the final review."]}
                entry["test_result"] = result
                entry["status"] = _e2e_status(result)
                if entry["status"] != "COMPLETE":
                    entry.pop("obligation", None)
                    if result["status"] == "FAILED":
                        test_failures[rid] = {"type": "test_failure",
                                              "feedback": test_manager.get_test_feedback(result)}
                elif entry.pop("review_pending", False):
                    entry["obligation"] = verify_frontend_obligations(
                        rid, entry, entry.get("changed_files", []),
                        can_repair=entry.get("repair_iterations", {}).get("obligation", 0) < budgets["obligation"])
            if rid in recheck_after_layout:
                entry["rechecked_after_layout_change"] = True
        try:
            repair_regressions(output_dir, "frontend", entries, recheck, budgets,
                               test_failures=test_failures, review_ids=pending_reviews,
                               make_agent=lambda rid, entry: prepare_agent(rid, entry)[0],
                               validate=validate_regression, console=console, max_turns=max_turns)
        except ModelRequestError as error:
            if error.status_code != 402:
                raise
            report["interruption"] = {"http_status": 402, "error": str(error)}
            for rid in pending_reviews:
                entries[rid]["review_pending"] = True
            report["status"] = "COMPLETED_WITH_FAILURES"
            checkpoint()
            return report
        for rid in recheck:
            if entries[rid].get("regression_repairs"):
                for gate in ("build", "test"):
                    entries[rid][gate + "_iterations"] = entries[rid]["repair_iterations"].get(gate, 0)
        checkpoint()

    workspace_build_failed = False
    if settings.stage_end_checks and (design_has_warnings or any(item.get("regression_repairs") for item in entries.values())):
        build = verify_frontend_build(output_dir, console, builds=builds)
        report["verification"] = {"workspace_build": build}
        workspace_build_failed = build["status"] != "PASSED"
        console.show("Frontend Implementation | Workspace build",
                     build.get("stderr") or build.get("error") or "Frontend and backend built successfully")

    if report["summary"]["failed"] or report["summary"].get("pending") or workspace_build_failed:
        report["status"] = "COMPLETED_WITH_FAILURES"
    else:
        report["status"] = "COMPLETE"
    checkpoint()

    console.show('Frontend Implementation | Complete',
                f"Implemented {report['summary']['completed']}/{report['summary']['total']} requirements")

    return report
