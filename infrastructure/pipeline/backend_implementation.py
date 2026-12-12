"""Generate and verify the backend for each accepted requirement design."""

from copy import deepcopy
import os
from pathlib import Path

from infrastructure.stages.backend.primitive_links import PrimitiveLinks
from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
from infrastructure.stages.backend.context import authorization_context, load_context, requirement_context
from infrastructure.stages.backend.implementation_agent import BackendImplementationAgent
from infrastructure.stages.backend.testing import BackendChecks, diagnose_test_defects, require_green
from infrastructure.stages.backend.test_generation_agent import BackendTestGenerationAgent, api_primitives
from infrastructure.stages.backend.obligation_verifier import verify_all_obligations
from infrastructure.stages.backend.check_cache import BackendCheckCache
from infrastructure.shared.models.text import TextModel
from infrastructure.shared.agent.feedback import CheckFailure
from infrastructure.config import CompilerConfig, load_compiler_config
from infrastructure.shared.project.authentication import LOCAL_CREDENTIALS
from infrastructure.shared.project.dependencies import install_dependencies
from infrastructure.stages.requirements.data import source_data_records
from infrastructure.shared.project.authorization_matrix import MATRIX_FILES, publish_authorization_matrix
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole
from infrastructure.pipeline.backend_design import load_backend_design, get_requirement_primitives


STAGE = 'implement_backend'


def _test_accounts(output, raw):
    source = []
    for record in source_data_records(raw):
        properties = record["properties"]
        if (record["lifecycle"] == "SEED"
                and all(isinstance(properties.get(key), str) and properties[key] for key in ("username", "password"))):
            source.append({key: properties[key] for key in ("username", "password", "unit") if key in properties})
    bootstrap = None
    username, password = os.getenv("AUTH_BOOTSTRAP_USERNAME"), os.getenv("AUTH_BOOTSTRAP_PASSWORD")
    if username and password:
        bootstrap = {"username": username, "password": password}
    elif (output / LOCAL_CREDENTIALS).is_file():
        bootstrap = read_artifact(output, LOCAL_CREDENTIALS)
    return {"bootstrap": bootstrap, "source": source}


def implement_backend(arc_dir: Path, pause=False, max_turns=None, max_fix_iterations=None, *,
                      batch_size=1, max_test_generation_attempts=None, max_obligation_fix_iterations=None,
                      max_test_fix_iterations=None, compiler_config: CompilerConfig | None = None):
    """Generate the HTTP suite before implementation and apply a separate repair budget per gate."""
    settings = compiler_config or load_compiler_config()
    max_turns = settings.agent_max_turns if max_turns is None else max_turns
    max_test_generation_attempts = settings.design_repair_iterations + 1 if max_test_generation_attempts is None else max_test_generation_attempts
    output = arc_dir.parent.resolve()
    console = DemoConsole(pause)

    # Load context and design
    console.show('Backend Implementation | Loading',
                 'Loading backend design and schema')
    tree, schema = load_context(arc_dir)
    design = load_backend_design(arc_dir)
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

    def source_context(rid, links, sources):
        review = tree.database_designs.get(rid, {})
        context = {**tree.requirements[rid], "steps": [tree.steps[sid] for sid in tree.own_steps[rid]],
                **{key: review[key] for key in ("obligation", "authorization", "workflow", "business_prerequisites")
                   if key in review}}
        related = links.related(rid)
        context["related_design"] = links.context(rid, related=related)
        context["related_implementation"] = sources.context(related)
        if authorization:
            context["authorization_matrix"] = authorization_context(tree, rid)
        return context

    budgets = settings.repair_budgets()
    # Preserve overrides for callers invoking this stage directly.
    if max_fix_iterations is not None:
        budgets = dict.fromkeys(budgets, max_fix_iterations)
    if max_obligation_fix_iterations is not None:
        budgets["obligation"] = max_obligation_fix_iterations
    if max_test_fix_iterations is not None:
        budgets["test"] = max_test_fix_iterations
    budgets["test_authoring"] = budgets["test"]
    accounts = _test_accounts(output, read_artifact(arc_dir, "requirements.json"))
    test_agents = {}

    def generate_tests(rid, primitives, entry, *, feedback=None):
        entry.pop("checks", None)
        entry.pop("verification", None)
        if api_primitives(primitives):
            if rid not in test_agents:
                test_agents[rid] = BackendTestGenerationAgent(output, schema, rid, checks,
                                                              model=TextModel(json_mode=False))
            generator = test_agents[rid]
            action = "Revising HTTP tests in their original session" if generator.messages else "Authoring HTTP tests"
            console.show(f"Backend Tests | {rid}", action)
            tests = generator.run(requirement_context(tree, rid), primitives, accounts, feedback=feedback,
                                  attempts=max_test_generation_attempts, max_turns=max_turns)
        else:
            tests = {"status": "NO_APIS", "attempts": 0, "files": []}
        entry["test_generation"] = tests
        return tests["status"] != "FAILED"

    def repair_tests(rid, primitives, entry, feedback):
        entry.setdefault("test_repair_history", []).append(feedback)
        if generate_tests(rid, primitives, entry, feedback=feedback):
            return True
        entry["status"] = "TEST_GENERATION_FAILED"
        return False

    def validation_failure(rid, agent, primitives, entry):
        entry["checks"] = {}
        entry.pop("verification", None)
        for name, check in (("typecheck", check_types), ("build", cached.build)):
            result = check()
            entry["checks"][name] = {"passed": result["returncode"] == 0, "output": result["output"][-8000:]}
            if result["returncode"]:
                return "build", "COMPILE_FAILED" if name == "typecheck" else "BUILD_FAILED", {
                    "type": f"{name}_error", "diagnostics": result["output"][-8000:]}
        verification = verify_all_obligations(agent.collect_code_files(), primitives, schema)
        entry["verification"] = verification
        entry["checks"]["obligation"] = {"passed": verification["satisfied"]}
        if not verification["satisfied"]:
            return "obligation", "OBLIGATION_FAILED", {"type": "obligation_error", "diagnostics": verification}
        suite = entry["test_generation"]
        if not suite["files"]:
            entry["checks"]["test"] = {"status": "NO_APIS"}
            return None
        result = checks.tests(suite["files"], accounts=accounts)
        entry["checks"]["test"] = result
        expected = {case["id"] for case in suite["cases"]}
        missing = sorted(expected - set(result.get("covered_api_ids", [])))
        try:
            require_green(result)
        except CheckFailure as error:
            result["status"] = "FAILED"
            defects = diagnose_test_defects(output, result, requirement=requirement_context(tree, rid),
                                            apis=api_primitives(primitives), model=TextModel())
            if defects or (result.get("skipped") or result.get("todo")):
                result["test_defects"] = defects
                return "test_authoring", "TEST_REPAIR_REQUIRED", {
                    "type": "generated_test_error", "failed_cases": defects, "http_tests": suite["files"],
                    "diagnostics": result["output"][-8000:],
                }
            return "test", "TEST_FAILED", {
                "type": "http_test_error", "error": str(error).split(": ", 1)[0],
                "diagnostics": result["output"][-12000:],
                "instruction": "Fix the backend against the accepted API contract and the read-only HTTP tests.",
            }
        if missing:
            result["status"] = "FAILED"
            return "test_authoring", "TEST_REPAIR_REQUIRED", {
                "type": "missing_api_coverage", "missing_api_ids": missing, "http_tests": suite["files"],
                "instruction": "Exercise each missing API with a successful real contract request and business assertions.",
            }
        result["status"] = "PASSED"
        return None

    def make_agent(rid, primitives, *, max_turns, correct_contracts=True):
        sources = BackendApiSources(output)
        links = PrimitiveLinks(design, tree, schema, source_lookup=sources.locate_primitive)
        return BackendImplementationAgent(
            requirement_id=rid, check_types=check_types, design_links=links, correct_contracts=correct_contracts,
            source_context=source_context(rid, links, sources), primitives=primitives, schema=schema, output_dir=output,
            max_turns=max_turns, model=TextModel(json_mode=False), defer_checks=True,
        )

    # Initialize implementation report
    report = {
        'version': 'v2_http_verified_implementation',
        'stage': STAGE,
        'repair_budgets': budgets,
        'agent_max_turns': max_turns,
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
    repair_counts = {}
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
            checked_contracts = deepcopy(api_primitives(primitives))
            if not generate_tests(rid, primitives, entry):
                entry["status"] = "TEST_GENERATION_FAILED"
            else:
                agent = make_agent(rid, primitives, max_turns=max_turns)
                suite = {"http_tests": entry["test_generation"]["files"]}
                result = agent.run({"requirement_id": rid, **suite}, console=console, max_turns=max_turns)
                entry.update(result)
                if result["status"] == "COMPLETE":
                    repairs = repair_counts.setdefault(rid, dict.fromkeys(budgets, 0))
                    entry["repair_iterations"] = repairs
                    remaining = {layer: max(0, limit - repairs[layer]) for layer, limit in budgets.items()}
                    while True:
                        current = api_primitives(primitives)
                        if current != checked_contracts:
                            checked_contracts = deepcopy(current)
                            if not generate_tests(rid, primitives, entry):
                                entry["status"] = "TEST_GENERATION_FAILED"
                                break
                            suite = {"http_tests": entry["test_generation"]["files"]}
                        failure = validation_failure(rid, agent, primitives, entry)
                        if failure is None:
                            entry["status"] = "COMPLETE"
                            entry.pop("error", None)
                            console.show(f"Backend Implementation | {rid} - COMPLETE", "All applicable checks passed")
                            break
                        layer, status, feedback = failure
                        entry["status"] = status
                        console.show(f"Backend Implementation | {rid} - {status}",
                                     f"{remaining[layer]} remaining {layer} repairs")
                        if remaining[layer] <= 0:
                            break
                        remaining[layer] -= 1
                        entry["repair_iterations"][layer] += 1
                        if layer == "test_authoring":
                            if not repair_tests(rid, primitives, entry, feedback):
                                break
                            suite = {"http_tests": entry["test_generation"]["files"]}
                            continue
                        result = agent.run({**suite, **feedback, "iteration": entry["repair_iterations"][layer]},
                                           console=console, max_turns=max_turns, resume=True)
                        entry["changed_files"] = sorted(set(entry.get("changed_files", []))
                                                        | set(result.get("changed_files", [])))
                        if result["status"] == "COMPLETE":
                            entry.update({key: result[key] for key in ("summary", "code_files")})
                        else:
                            entry["last_repair"] = result
        except Exception as error:
            entry["status"] = "ERROR"
            entry["error"] = str(error)
            console.show(f"Backend Implementation | {rid} - ERROR", str(error))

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

    def final_build():
        results = {"typecheck": check_types(), "build": cached.build()}
        report["final_checks"] = {
            name: {"passed": result["returncode"] == 0, "output": result["output"][-6000:]}
            for name, result in results.items()
        }
        return all(item["passed"] for item in report["final_checks"].values())

    console.show("Backend Implementation | Final Verification", "Running final compilation checks")
    all_passed = final_build()
    accepted = [rid for rid, item in report["requirements"].items() if item["status"] == "COMPLETE"]
    if not all_passed and accepted:
        last_rid = next((rid for rid in reversed(order)
                         if report["requirements"].get(rid, {}).get("changed_files")), accepted[-1])
        entry = report["requirements"][last_rid]
        primitives = get_requirement_primitives(design, last_rid)
        repairs = entry.setdefault("repair_iterations", dict.fromkeys(budgets, 0))
        agent = make_agent(last_rid, primitives, max_turns=max_turns, correct_contracts=False)
        for attempt in range(1, budgets["build"] - repairs["build"] + 1):
            repairs["build"] += 1
            report["final_fix_attempts"] = attempt
            try:
                agent.run({"type": "final_build_error", "iteration": attempt,
                           "failed_checks": {name: check["output"] for name, check in report["final_checks"].items()
                                             if not check["passed"]},
                           "http_tests": entry["test_generation"]["files"]}, console=console, max_turns=max_turns)
                all_passed = final_build()
            except Exception as error:
                report["final_fix_error"] = str(error)
                break
            if all_passed:
                # A build-only recovery cannot promote a requirement that failed HTTP validation.
                for rid in accepted:
                    item = report["requirements"][rid]
                    primitives = get_requirement_primitives(design, rid)
                    while True:
                        failure = validation_failure(rid, agent, primitives, item)
                        item["status"] = failure[1] if failure else "COMPLETE"
                        if not failure or failure[0] != "test_authoring":
                            break
                        repairs = item["repair_iterations"]
                        if repairs["test_authoring"] >= budgets["test_authoring"]:
                            break
                        repairs["test_authoring"] += 1
                        if not repair_tests(rid, primitives, item, failure[2]):
                            break
                break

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
