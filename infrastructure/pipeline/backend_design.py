"""Backend API design phase with programmatic two-stage workflow.

Stage 1: Declare primitives per requirement
  - For each REQ: LLM declares API + DB Access primitives with signatures and obligations
  - Verify and fix obligations (up to budget)

Stage 2: Complete primitives
  - For each REQ: LLM adds Request/Response/Precondition/Postcondition to each primitive

Result: API and DB Access primitives with complete data-flow and control-flow obligations
"""

import json
import re
from copy import deepcopy
from pathlib import Path

from infrastructure.config import load_compiler_config
from infrastructure.shared.agent.final_design import repair_design
from infrastructure.stages.backend.final_design import design_issues, preserve_contracts, reuse_callees, verify_owner
from infrastructure.stages.backend.primitive_links import PrimitiveLinks, ROUTE_RULES, check_host_route, requirement_apis, route
from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
from infrastructure.stages.requirements.images import attach_images, requirement_image_records
from infrastructure.debug import get_debug_session, set_debug_call_context

from infrastructure.stages.backend.batch_design import apply_declaration, backend_proposals
from infrastructure.stages.backend.context import design_context, load_context, requirement_context
from infrastructure.stages.requirements.batches import design_proposals
from infrastructure.shared.agent.design_repairs import DesignRepairExhausted, run_design_tools
from infrastructure.shared.models.text import TextModel
from infrastructure.utils.files import read_artifact, save_json
from infrastructure.utils.presentation.console import DemoConsole


STAGE = 'design_backend'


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

    settings = load_compiler_config()
    batch_size = settings.requirement_batch_size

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

    sources = BackendApiSources(arc_dir.parent)
    links = PrimitiveLinks(report, tree, schema, source_lookup=sources.locate_primitive)

    # PHASE 1: Declare primitives for all requirements
    console.show('Backend Design | Stage 1 - Declaration',
                 'Declaring primitives with signatures and obligations')

    proposal_model = TextModel(json_mode=True) if batch_size > 1 else None

    def batch(members, *, complete=False):
        return backend_proposals(proposal_model, tree, schema, links, members,
                                 lambda rid: get_requirement_images(tree, rid, compressed_images), complete=complete)

    proposals = design_proposals(tree, batch_size, batch)
    for idx, (rid, proposed) in enumerate(proposals, 1):
        set_debug_call_context(stage="design_backend", step="declaration", requirement_ids=(rid,))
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
            save_json(arc_dir / 'backend_design.json', report)
            debug = get_debug_session()
            if debug:
                debug.checkpoint(f"[design_backend] Declaration {rid}", stage="design_backend",
                                 requirement_id=rid, phase="declaration", status="SKIPPED")
            continue

        # Get requirement context and images
        req_context = design_context(tree, rid)
        req_images = get_requirement_images(tree, rid, compressed_images)

        # Stage 1 - Declaration: Declare primitives
        try:
            declaration_result = declare_primitives(
                rid, req_context, schema, req_images, console, links=links, proposal=proposed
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
        debug = get_debug_session()
        if debug:
            debug.checkpoint(f"[design_backend] Declaration {rid}", stage="design_backend",
                             requirement_id=rid, phase="declaration")

    console.show('Backend Design | Stage 1 - Declaration Complete',
                 f'Declared primitives for {report["summary"]["primitives_declared"]}/{report["summary"]["total"]} requirements')

    # PHASE 2: Complete primitives for all requirements
    console.show('Backend Design | Stage 2 - Completion',
                 'Completing primitives with Request/Response/Pre/Post conditions')

    completion_order = list(tree.leaves)
    completions = design_proposals(tree, batch_size, lambda members: batch(members, complete=True))
    visits = {}
    change_cursor = len(report.get("changes", []))
    for idx, rid in enumerate(completion_order, 1):
        set_debug_call_context(stage="design_backend", step="completion", requirement_ids=(rid,))
        visits[rid] = visits.get(rid, 0) + 1
        # Revisited consumers use the latest contracts through native tools.
        proposed = None
        if visits[rid] == 1:
            owner, proposed = next(completions)
            if owner != rid:
                raise ValueError(f"Expected completion for {rid}, got {owner}")
        req_entry = report['requirements'].get(rid, {})

        # Skip if Stage 1 - Declaration didn't complete
        if req_entry.get('status') not in {'PRIMITIVES_DECLARED', 'COMPLETE'}:
            console.show(
                f'Backend Design | Stage 2 - Completion | {rid} ({idx}/{len(tree.leaves)}) - SKIPPED',
                'Stage 1 - Declaration not completed'
            )
            save_json(arc_dir / 'backend_design.json', report)
            debug = get_debug_session()
            if debug:
                debug.checkpoint(f"[design_backend] Completion {rid}", stage="design_backend",
                                 requirement_id=rid, phase="completion", status="SKIPPED")
            continue

        console.show(
            f'Backend Design | Stage 2 - Completion | {rid} ({idx}/{len(tree.leaves)})',
            'Completing primitive details'
        )

        # Get context
        req_context = design_context(tree, rid)
        req_images = get_requirement_images(tree, rid, compressed_images)

        # A validated empty declaration has no contract fields to complete.
        if not req_entry["primitives"] and req_entry.get("obligation_verification", {}).get("passed"):
            req_entry.update(status="COMPLETE", phase="phase2", completion_fix_attempts=0)
            report["summary"]["primitives_completed"] += 1
            save_json(arc_dir / "backend_design.json", report)
            debug = get_debug_session()
            if debug:
                debug.checkpoint(f"[design_backend] Completion {rid}", stage="design_backend",
                                 requirement_id=rid, phase="completion")
            continue

        # Stage 2 - Completion: Complete primitives
        try:
            completion_result = complete_primitives(
                rid, req_context, schema, req_images,
                req_entry['primitives'],
                console, links=links, proposal=proposed
            )

            # Merge Stage 2 - Completion results
            if req_entry.get('status') == 'COMPLETE' and completion_result.get('status') != 'COMPLETE':
                report.setdefault('propagation_warnings', []).append({"requirement": rid,
                    "error": completion_result.get('error', 'Consumer review incomplete; retained accepted design')})
            else:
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
            if req_entry.get("status") == "COMPLETE":
                report.setdefault("propagation_warnings", []).append(
                    {"requirement": rid, "error": f"Consumer review interrupted: {error}"})
            else:
                req_entry.update(status="ERROR", phase="phase2", error=str(error))
                report["summary"]["failed"] += 1
            console.show(f'Backend Design | Stage 2 - Completion | {rid} - ERROR', str(error))

        if settings.stage_end_checks:
            changes = report.get("changes", [])[change_cursor:]
            change_cursor += len(changes)
            affected = {owner for change in changes for owner in change["affected_requirements"]}
            for owner in sorted(affected - {rid}):
                if not visits.get(owner) or owner in completion_order[idx:]:
                    continue
                if visits[owner] < 2:
                    completion_order.append(owner)
                else:
                    report.setdefault("propagation_warnings", []).append({"requirement": owner,
                        "error": "Design changed after the bounded consumer review pass"})
        # Save checkpoint
        save_json(arc_dir / 'backend_design.json', report)
        debug = get_debug_session()
        if debug:
            debug.checkpoint(f"[design_backend] Completion {rid}", stage="design_backend",
                             requirement_id=rid, phase="completion")

    if settings.stage_end_checks:
        _recover_missing_contracts(report, tree, links, schema, console)
        report = _finalize_contracts(report, tree, schema, links, compressed_images, console)
    missing = []
    report["requirement_apis"] = requirement_apis(report, missing)
    if missing:
        report.setdefault("propagation_warnings", []).extend(missing)
    if settings.stage_end_checks:
        for rid, entry in report["requirements"].items():
            if entry["status"] == "COMPLETE":
                entry["obligation_verification"] = verify_owner(tree, rid, entry)
        for rid, issues in design_issues(report, tree).items():
            report.setdefault("propagation_warnings", []).append({
                "requirement": rid, "error": "Unresolved final design checks", "issues": issues})
    report['summary']['primitives_completed'] = sum(entry.get('status') == 'COMPLETE'
                                                    for entry in report['requirements'].values())
    report['summary']['failed'] = len(tree.leaves) - report['summary']['primitives_completed']
    # Finalize
    report['status'] = 'COMPLETE' if report['summary']['failed'] == 0 and not report.get('propagation_warnings') else 'PARTIAL'
    report['usable_artifacts'] = {'backend_primitives': report['summary']['primitives_completed'] > 0}
    save_json(arc_dir / 'backend_design.json', report)

    console.show(
        'Backend Design | Complete',
        f"Completed {report['summary']['primitives_completed']}/{report['summary']['total']} requirements"
    )

    return report


def _finalize_contracts(report, tree, schema, links, images, console):
    if not load_compiler_config().design_repair_iterations:
        return report

    def inspect(state):
        return design_issues(state, tree)

    def replace(state, rid, entry):
        return {**state, "requirements": {**state["requirements"], rid: entry}}

    def propose(state, rid, issues, feedback):
        entry = state["requirements"][rid]
        repaired = reuse_callees(state, tree, rid, issues)
        if repaired:
            return replace(state, rid, repaired)
        # A route or wire conflict alone cannot be resolved without changing a published identity.
        if not any(i["type"] in {"provisional_contracts", "missing_api_effects", "callee_effects"} for i in issues):
            raise ValueError("Conflicting API identity or contract requires review by its owners")
        # Native tools may publish changes to every copy. Keep those writes private
        # until the proposed owner has passed both native and global checks.
        draft = deepcopy(state)
        local = draft["requirements"][rid]
        context = design_context(tree, rid)
        context["final_repair"] = {
            "issues": issues, "correction": feedback,
            "instruction": "Keep accepted IDs, signatures, effects and wire contracts. Repair the local "
                           "call graph. Reuse matching DB access primitives and their contracts where possible."}
        local_links = PrimitiveLinks(draft, tree, schema, source_lookup=links.source_lookup)
        refs = get_requirement_images(tree, rid, images)
        context["final_repair"]["existing"] = entry["primitives"]
        declared = declare_primitives(rid, context, schema, refs, console, links=local_links)
        if declared["status"] != "PRIMITIVES_DECLARED":
            raise ValueError(declared.get("error", "Declaration failed"))
        # Retain validated wire fields so the completion agent can reuse them.
        existing = {item["id"]: item for item in entry["primitives"]}
        declared["primitives"] = [
            {**existing.get(item["id"], {}), **item} for item in declared["primitives"]
        ]
        local.update(declared)
        context["final_repair"].pop("existing")
        completed = complete_primitives(rid, context, schema, refs, local["primitives"], console, links=local_links)
        if completed["status"] != "COMPLETE":
            raise ValueError(completed.get("error", "Completion failed"))
        preserve_contracts(entry["primitives"], completed["primitives"])
        if any(other != rid and item != state["requirements"][other]
               for other, item in draft["requirements"].items()):
            raise ValueError("Repair must preserve all other requirement designs")
        repaired = {**local, **completed, "design_verified": True}
        for key in ("error", "diagnostics", "no_api_reason"):
            repaired.pop(key, None)
        return replace(state, rid, repaired)

    # Allow one deterministic improvement followed by one bounded native repair.
    return repair_design(report, tree.leaves, inspect, propose, limit=2, retry_rejected=False,
                         console=console, label="Backend contracts")


def declare_primitives(
    requirement_id: str,
    requirement: dict,
    schema: dict,
    images: list,
    console: DemoConsole,
    *, links=None, proposal=None,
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
        links=links,
        model=TextModel(json_mode=False)
    )

    verification = None
    req_obligation = requirement.get("db_obligation", {})

    def review():
        nonlocal verification
        primitives = agent.get_primitives()
        ids = [primitive["id"] for primitive in primitives]
        if len(ids) != len(set(ids)):
            return [{"error": "Each API and DB Access primitive must have a distinct ID"}]
        api_routes = [route(primitive) for primitive in primitives if primitive["type"] == "api"]
        if len(api_routes) != len(set(api_routes)):
            return [{"error": "Declare only one API per method and normalized route"}]
        by_type = {kind: {p["id"] for p in primitives if p["type"] == kind} for kind in ("api", "db_access")}
        errors = []
        if links:
            records = links.recall_records()
            for row in records:
                linked = row["primitive"]
                by_type[linked["type"]].add(linked["id"])
            conflicts = []
            for primitive in primitives:
                if primitive["type"] != "api":
                    continue
                for row in records:
                    existing = row["primitive"]
                    if existing["type"] != "api":
                        continue
                    same_id = existing["id"] == primitive["id"]
                    same_route = route(existing) == route(primitive)
                    if same_id != same_route:
                        conflicts.append({"error": "API ID or route conflicts with an existing API. "
                                                   "Inspect its contract and reuse the existing API where applicable.",
                                          "submitted_id": primitive["id"], "requirement_id": row["requirement_id"],
                                          "primitive_id": existing["id"], "signature": existing["signature"]})
                        break
            errors.extend(conflicts)
        for primitive in primitives:
            field, target = ("callees", "db_access") if primitive["type"] == "api" else ("callers", "api")
            if unknown := set(primitive.get(field, [])) - by_type[target]:
                errors.append({"primitive_id": primitive["id"], "error":
                               f"Unknown {field}: {', '.join(sorted(unknown))}"})
        verification = verify_primitive_obligations(req_obligation, primitives)
        if not verification["passed"]:
            errors.append({"error": format_verification_report(verification),
                           "instruction": "Correct all affected API and callee IDs together. Keep unchanged IDs."})
        return errors or None

    rejected = None
    if proposal is not None:
        try:
            apply_declaration(agent, proposal)
            rejected = review()
            if not rejected:
                return {"status": "PRIMITIVES_DECLARED", "phase": "phase1", "primitives": agent.get_primitives(),
                        "primitive_references": agent.primitive_references,
                        "obligation_verification": verification, "fix_attempts": 0}
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            # A malformed proposal may have stopped halfway through a reuse operation.
            agent.api_primitives.clear()
            agent.db_primitives.clear()
            agent.primitive_references = links.references(requirement_id) if links else []
            if isinstance(proposal, dict) and isinstance(proposal.get("reuse"), list):
                # Re-parse independent local declarations without a broken import.
                try:
                    apply_declaration(agent, {**proposal, "reuse": []})
                    rejected = [{"error": str(error), "retry_reuse": proposal["reuse"],
                                 "instruction": "Recheck these imports against current owners. Reuse valid ones."},
                                *(review() or [])]
                except (ValueError, KeyError, TypeError, AttributeError):
                    agent.api_primitives.clear()
                    agent.db_primitives.clear()

    try:
        agent.start({"requirement_id": requirement_id})
        if rejected:
            # A fully parsed proposal is a local draft. Keep all normal review and repair rounds.
            agent.repairing = True
            agent.messages.append({"role": "user", "content": json.dumps({
                "draft": agent.get_primitives(), "errors": rejected,
                "instruction": "Keep valid declarations. Correct affected IDs, then submit for full review."
            }, ensure_ascii=False, separators=(",", ":"))})
        fix_attempts = run_design_tools(
            agent, "finish_declaration", target={"artifact": "backend_declarations", "requirement_id": requirement_id},
            response_contract="Use declare_api_primitive or declare_db_access_primitive with all required fields "
                              "for each affected ID. Redeclaring an ID replaces that record. Use finish_declaration's "
                              "remove_primitive_ids only for an intentional removal during repair.",
            is_finished=lambda: agent.finished,
            reset=lambda: setattr(agent, "finished", False), max_turns=load_compiler_config().agent_max_turns, review=review,
            on_repair=lambda: setattr(agent, "repairing", True),
        )
    except DesignRepairExhausted as error:
        return {"status": "INCOMPLETE", "phase": "phase1", "error": str(error),
                "primitives": agent.get_primitives(), "obligation_verification": verification,
                "fix_attempts": error.repair_attempts, "diagnostics": error.diagnostics}
    except Exception as error:
        return {"status": "ERROR", "phase": "phase1", "error": str(error), "primitives": agent.get_primitives()}

    console.show(f'Stage 1 - Declaration | {requirement_id} | Verified', 'Obligation conservation verified')
    return {"status": "PRIMITIVES_DECLARED", "phase": "phase1", "primitives": agent.get_primitives(),
            "primitive_references": agent.primitive_references,
            "obligation_verification": verification, "fix_attempts": fix_attempts}


def complete_primitives(
    requirement_id: str,
    requirement: dict,
    schema: dict,
    images: list,
    declared_primitives: list,
    console: DemoConsole,
    *, links=None, proposal=None,
) -> dict:
    """Stage 2 - Completion: Complete primitives with Request/Response/Pre/Post conditions.

    Args:
        declared_primitives: Primitives from Stage 1 - Declaration with signatures and obligations
    """
    from infrastructure.stages.backend.primitive_completion_agent import PrimitiveCompletionAgent
    from infrastructure.stages.backend.primitive_obligation_verifier import (
        format_verification_report, verify_primitive_obligations,
    )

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
        links=links,
        model=TextModel(json_mode=False)
    )

    def review():
        completed = agent.get_completed_primitives()
        completed_ids = [primitive["id"] for primitive in completed]
        if sorted(completed_ids) != sorted(declared_ids):
            return [{"error": "Completed primitive IDs do not match the declaration",
                     "missing_ids": sorted(set(declared_ids) - set(completed_ids)),
                     "unexpected_ids": sorted(set(completed_ids) - set(declared_ids))}]
        verification = verify_primitive_obligations(requirement.get("db_obligation", {}), completed)
        if not verification["passed"]:
            return [{"error": format_verification_report(verification),
                     "instruction": "Use update_related_primitive to repair the affected declarations, "
                                    "then complete them against the corrected obligations."}]
        return None

    try:
        task = {"requirement_id": requirement_id}
        pending = None
        if proposal is not None:
            agent.tools = {tool.name: tool for tool in agent.build_tools()}
            agent.defer_publication = True
            try:
                diagnostics = agent.apply_completion_proposal(proposal, allow_reuse=True)
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                diagnostics = [{"error": str(error)}]
            if not diagnostics and not review():
                if links:
                    for primitive in agent.get_completed_primitives():
                        links.publish(primitive)
                return {"status": "COMPLETE", "phase": "phase2", "primitives": agent.get_completed_primitives(),
                        "primitive_references": agent.primitive_references, "completion_fix_attempts": 0}
            # Retain independently valid records only when every rejection is about
            # an outstanding ID. Ambiguous duplicate or malformed groups start fresh.
            if diagnostics and agent.completed_primitives:
                details = diagnostics[0]
                remaining = details.get("remaining_ids")
                errors = details.get("diagnostics", [])
                if remaining and all(issue.get("primitive_id") in remaining for issue in errors):
                    pending = {"remaining_ids": remaining, "errors": errors}
            if not pending:
                agent.defer_publication = False
                agent.completed_primitives.clear()
            agent.finished = False
        agent.start(task)
        if pending:
            agent.messages.append({"role": "user", "content": json.dumps({
                **pending, "instruction": "Submit all fields for the remaining IDs only. "
                                          "Other contracts are saved in declared_primitives."
            }, ensure_ascii=False, separators=(",", ":"))})
            diagnostics = None
        else:
            diagnostics = agent.propose_completion(task)
        fix_attempts = run_design_tools(
            agent, "finish_completion", target={"artifact": "backend_contracts", "requirement_id": requirement_id},
            response_contract="For new contracts call complete_primitive with top-level contract fields. "
                              "For large schemas, send one field at a time and follow missing_fields. "
                              "For unchanged stored contracts use reuse_primitive_contract with the local ID. "
                              "Keep accepted completions and their IDs. "
                              "When available, use update_related_primitive for evidence-backed changes to existing "
                              "declarations, then complete the affected IDs.",
            is_finished=lambda: agent.finished,
            reset=lambda: setattr(agent, "finished", False), max_turns=load_compiler_config().agent_max_turns, review=review, diagnostics=diagnostics,
        )
        if agent.defer_publication and links:
            for primitive in agent.get_completed_primitives():
                links.publish(primitive)
    except DesignRepairExhausted as error:
        return {"status": "INCOMPLETE", "phase": "phase2", "error": str(error),
                "primitives": agent.get_completed_primitives(), "diagnostics": error.diagnostics,
                "completion_fix_attempts": error.repair_attempts}
    except Exception as error:
        return {"status": "ERROR", "phase": "phase2", "error": str(error), "primitives": agent.get_completed_primitives()}

    return {"status": "COMPLETE", "phase": "phase2", "primitives": agent.get_completed_primitives(),
            "primitive_references": agent.primitive_references,
            "completion_fix_attempts": fix_attempts}


def get_requirement_images(tree, requirement_id: str, compressed_images: dict) -> list:
    """Resolve direct and cited screenshots consistently with frontend design."""
    records = requirement_image_records(tree, requirement_id)
    names = {record["reference"]: record.get("name", "")
             for record in records if record.get("reference")}
    return [{**image, "name": names[image["reference"]]}
            for image in attach_images(compressed_images, records)]


def _fallback_contracts(proposal, links, rid):
    """Validate a provisional HTTP surface without inventing verified DB effects."""
    api_contracts = proposal.get("api_contracts")
    reason = proposal.get("no_api_reason")
    if api_contracts == [] and isinstance(reason, str) and reason.strip():
        return []
    if not isinstance(api_contracts, list) or not api_contracts:
        raise ValueError("Supply api_contracts or an empty list and a source-backed no_api_reason")
    apis = []
    seen = set()
    routes = set()
    for item in api_contracts:
        if not isinstance(item, dict):
            raise ValueError("Each API contract must be an object")
        for key in ("id", "signature", "precondition", "postcondition"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f"API contract needs a nonempty {key}")
        if not re.fullmatch(r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /(?!/)[^\s\\#]*", item["signature"]):
            raise ValueError("signature must be METHOD /path")
        check_host_route(item["signature"])
        endpoint = route({"type": "api", "signature": item["signature"]})
        if (endpoint in routes or item["id"] in seen or
                not all(isinstance(item.get(key), dict) for key in ("request", "response"))):
            raise ValueError("Contracts need distinct IDs and request/response JSON schema objects")
        seen.add(item["id"])
        routes.add(endpoint)
        api = {key: item[key] for key in ("id", "signature", "request", "response", "precondition", "postcondition")}
        api.update(type="api", obligation_status="UNKNOWN")
        for row in links.recall_records():
            existing = row["primitive"]
            if row["requirement_id"] == rid or existing.get("type") != "api":
                continue
            if existing["id"] == api["id"] or route(existing) == route(api):
                if existing["id"] != api["id"] or existing["signature"] != api["signature"] or any(
                        existing.get(key) != api.get(key) for key in ("request", "response")):
                    raise ValueError(f"Reuse the accepted contract {row['requirement_id']}/{existing['id']}: "
                                     f"{existing['signature']}")
                api = dict(existing)
        apis.append(api)
    return apis


def _recover_missing_contracts(report, tree, links, schema, console):
    """Last design-only fallback for missing contracts. Never replace a usable design."""
    rounds = load_compiler_config().design_repair_iterations
    for rid, entry in report["requirements"].items():
        if not rounds or entry.get("status") == "COMPLETE" or (
                entry.get("status") == "PARTIAL" and (entry.get("primitives") or entry.get("no_api_reason"))):
            continue
        try:
            context = requirement_context(tree, rid)
            symbols = context["db_obligation"]
            entities = {field.split(".", 1)[0] for mode in ("read", "write") for field in symbols.get(mode, [])}
            payload = {"requirement": context, "diagnostic": entry.get("error"),
                       "partial_primitives": entry.get("primitives", []),
                       "existing": links.context(rid, include_instruction=False),
                       "tables": {k: v for k, v in schema["entities"].items() if k in entities}}
            model = TextModel(json_mode=True)
            for attempt in range(rounds):
                proposal = model.generate_json(ROUTE_RULES + """
Recover only this missing HTTP design from the requirement and existing database.
Cover initial reads, lookups, mutations and subsequent reads needed for visible outcomes.
Preserve identifiers and scope across operations. Leave UI-only actions local.
Reuse accepted IDs, routes and schemas. Return JSON with api_contracts containing
id, signature (METHOD /path), request and response JSON schemas, precondition and
postcondition. For a UI-only requirement return api_contracts=[] and no_api_reason.
Preserve existing consumers. Never invent storage or test fixtures.""", payload)
                try:
                    contracts = _fallback_contracts(proposal, links, rid)
                except (TypeError, ValueError, KeyError, AttributeError) as error:
                    payload["correction"] = entry["recovery_error"] = str(error)
                    continue
                if not contracts and any(symbols.get(k) for k in ("read", "write")):
                    payload["correction"] = entry["recovery_error"] = "Direct database effects require an API"
                    continue
                entry.pop("recovery_error", None)
                entry.update(status="PARTIAL", primitives=contracts, recovery="design_http_fallback",
                             design_verified=False, no_api_reason=proposal.get("no_api_reason"))
                console.show(f"Backend design | {rid}", "Recovered provisional HTTP contracts")
                break
        except Exception as error:
            entry["recovery_error"] = str(error)


def load_backend_design(arc_dir: Path) -> dict:
    """Load backend design from arc directory."""
    design_path = arc_dir / 'backend_design.json'
    if not design_path.is_file():
        return {"status": "PARTIAL", "requirements": {}, "diagnostics": ["Backend design unavailable"]}

    design = read_artifact(arc_dir, 'backend_design.json')

    design.setdefault("requirements", {})

    return design


def get_requirement_primitives(design: dict, requirement_id: str) -> list:
    """Extract primitives for a specific requirement."""
    req_design = design['requirements'].get(requirement_id)

    if not req_design:
        raise ValueError(f"No design found for requirement {requirement_id}")

    if req_design.get('status') not in ('COMPLETE', 'PARTIAL', 'PRIMITIVES_DECLARED'):
        raise ValueError(f"Requirement {requirement_id} design status is {req_design.get('status')}")

    primitives = req_design.get('primitives', [])

    if not primitives:
        raise ValueError(f"No primitives found for requirement {requirement_id}")

    return primitives
