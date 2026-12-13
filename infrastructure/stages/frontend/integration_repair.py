"""Trace failed acceptance cases to their declared APIs and implementation."""

import re

from infrastructure.shared.agent.files import editable_application_path, source_paths
from infrastructure.stages.backend.context import authorization_context, load_context
from infrastructure.stages.backend.implementation_agent import BackendImplementationAgent
from infrastructure.stages.backend.testing import BackendChecks
from infrastructure.stages.backend.primitive_links import PrimitiveLinks
from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
from infrastructure.stages.verifier import ReviewGate, review_task
from infrastructure.utils.files import read_source, read_artifact


def _matches(signature, request):
    parts = signature.split()
    if len(parts) != 2 or parts[0].upper() != request.get("method"):
        return False
    segments = parts[1].strip("/").split("/")
    actual = request["path"].strip("/").split("/")
    return len(segments) == len(actual) and all(
        expected == value or (value and re.fullmatch(r":[\w]+|\{[\w]+\}", expected))
        for expected, value in zip(segments, actual)
    )


def _frontend_evidence(output, tokens, changed_paths):
    sources = {}
    for path in source_paths(output, "frontend/src"):
        if path.endswith((".ts", ".tsx", ".js", ".jsx")) and not path.endswith(".generated.ts"):
            try:
                sources[path] = read_source(output / path).splitlines()
            except (OSError, UnicodeError):
                continue
    matches = []
    for path, lines in sources.items():
        for index, line in enumerate(lines):
            if any(token in line for token in tokens):
                matches.append((path, index))
    for path in changed_paths:
        if path in sources and not any(candidate == path for candidate, _ in matches):
            matches.append((path, 0))
    excerpts = []
    for path, index in matches:
        start, stop = max(0, index - 3), min(len(sources[path]), index + 9)
        if any(item["path"] == path and item["start_line"] <= index + 1 <= item["end_line"] for item in excerpts):
            continue
        excerpts.append({"path": path, "start_line": start + 1, "end_line": stop,
                         "source": "\n".join(sources[path][start:stop])[:1500]})
        if len(excerpts) == 10:
            break
    return excerpts


def inspect_chain(output, contracts, test_result, changed_paths):
    """Join the E2E trace, primitive signatures and current source, then classify concrete failures."""
    requests = [request for case in test_result.get("failure_network", []) for request in case["requests"]]
    sources = BackendApiSources(output)
    links = []
    tokens = set()
    for api_id, variants in contracts.items():
        if not variants:
            continue
        primitive = variants[0]["primitive"]
        signature = primitive.get("signature", "")
        related = [request for request in requests if _matches(signature, request)]
        issue = None
        if any(request.get("error") == "Unknown API route" or request["status"] >= 500 for request in related):
            issue = "backend_http_failure"
        elif any(request["status"] in {400, 409, 422} for request in related):
            issue = "request_or_backend_validation"
        elif related:
            issue = "inspect_response_and_ui"
        tokens.add(api_id)
        path = signature.partition(" ")[2]
        if path:
            tokens.add(path.split("/:", 1)[0].split("/{", 1)[0])
        links.append({"api_id": api_id, "signature": signature, "issue": issue, "requests": related[:5],
                      "implementation": sources.locate(api_id, variants)})
    # Put implicated APIs first and cap source text while retaining locations for every API.
    concerns = {"backend_http_failure", "request_or_backend_validation"}
    links.sort(key=lambda link: link["issue"] not in concerns)
    remaining = 12_000
    for link in links:
        excerpts = []
        for item in link["implementation"]["excerpts"][:4]:
            source = item["source"][:min(2000, remaining)]
            remaining -= len(source)
            excerpts.append({**item, "source": source})
        link["implementation"]["excerpts"] = excerpts
    return {"apis": links,
            "frontend_sources": _frontend_evidence(output, tokens, changed_paths),
            "unmatched_requests": [request for request in requests if not any(
                _matches(link["signature"], request) for link in links)][:8]}


def report_chain(chain):
    """Persist locations and classifications without duplicating generated source bodies."""
    def locations(excerpts):
        return [{key: item[key] for key in ("path", "start_line", "end_line")} for item in excerpts]

    return {"apis": [{**{key: link[key] for key in ("api_id", "signature", "issue", "requests")},
                      "backend_sources": locations(link["implementation"]["excerpts"])} for link in chain["apis"]],
            "frontend_sources": locations(chain["frontend_sources"]),
            "unmatched_requests": chain["unmatched_requests"]}


def confirmed_backend_failure(chain):
    return any(link["issue"] == "backend_http_failure" for link in chain["apis"])


def repair_backend(output, arc_dir, rid, contracts, chain, feedback, *, max_turns, console, settings):
    """Run a bounded backend repair using only app-owned files implicated by the evidence."""
    candidates = [link for link in chain["apis"] if link["issue"] == "backend_http_failure"]
    if not candidates:
        candidates = [link for link in chain["apis"] if link["issue"]]
    if not candidates:
        return {"status": "NO_BACKEND_EVIDENCE",
                "finding": "No observed request to a linked API can guide backend diagnosis."}
    apis = [contracts[link["api_id"]][0]["primitive"] for link in candidates]
    files = {"backend/src/api/register.ts", "backend/src/app.ts", "backend/src/auth-extensions.ts"}
    files.update(item["path"] for link in candidates for item in link["implementation"]["excerpts"])
    files = {path for path in files if (output / path).is_file() and editable_application_path(output, path)}
    report = {"apis": [link["api_id"] for link in candidates],
              "signatures": [link["signature"] for link in candidates],
              "diagnosis": [{"api": link["api_id"], "issue": link["issue"]} for link in candidates]}
    original = {path: (output / path).read_bytes() for path in files}
    report["status"] = "FAILED"
    build_attempted = False
    try:
        checks = BackendChecks(output)
        tree, schema = load_context(arc_dir)
        source = {**tree.requirements[rid], "steps": [tree.steps[sid] for sid in tree.own_steps[rid]]}
        sources = BackendApiSources(output)
        links = PrimitiveLinks(read_artifact(arc_dir, "backend_design.json"), tree, schema,
                               source_lookup=sources.locate_primitive)
        related = links.related(rid, apis)
        source["related_design"] = links.context(rid, related=related)
        source["related_implementation"] = sources.context(related)
        if authorization := authorization_context(tree, rid):
            source["authorization_matrix"] = authorization
        agent = BackendImplementationAgent(rid, apis, schema, output, source_context=source,
                                           check_types=lambda: checks.typecheck([]),
                                           repair_files=files, max_turns=max_turns,
                                           design_links=links, correct_contracts=False)
        result = agent.run({"type": "e2e_backend_repair", "failure": feedback, "chain": chain,
                            "instruction": "Find the broken link using frontend requests, backend registrations and "
                                           "the primitive contracts. Fix only a confirmed backend implementation defect. "
                                           "For an incorrect frontend request or inconclusive evidence, submit without edits "
                                           "and explain the cause in the finish_implementation summary."},
                           console=console, max_turns=max_turns)
        report["finding"] = result.get("summary") or result.get("error", "")
        report["changed_files"] = result.get("changed_files", [])
        if result["status"] == "COMPLETE":
            if not report["changed_files"]:
                report["status"] = "NO_BACKEND_CHANGE"
                return report
            build_attempted = True
            build = checks.build()
            report["verification"] = {"build_passed": build["returncode"] == 0}
            if build["returncode"] == 0:
                report["status"] = "BACKEND_REPAIRED"
                def repaired_api_task():
                    return {**review_task(tree, schema, rid, apis),
                            "check_ids": list(dict.fromkeys(api["id"] for api in apis))}

                report["obligation_review"] = ReviewGate(output, "backend", settings).check(
                    report, repaired_api_task, report["changed_files"], can_repair=False)
            else:
                report["verification"]["build_error"] = build["output"][-3000:]
    except (ValueError, RuntimeError, OSError) as error:
        report["finding"] = str(error)
    finally:
        if report["status"] == "FAILED":
            reverted = []
            for path, content in original.items():
                target = output / path
                if not target.exists() or target.read_bytes() != content:
                    target.write_bytes(content)
                    reverted.append(path)
            if reverted:
                report["reverted_files"] = sorted(reverted)
                if build_attempted:
                    try:
                        report["restored_build_passed"] = checks.build()["returncode"] == 0
                    except (ValueError, RuntimeError, OSError) as error:
                        report["restored_build_error"] = str(error)
    return report
