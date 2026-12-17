"""Build a concise final report from artifacts already written by the compiler."""

import json
from pathlib import Path


def _read(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _leaves(node):
    result = []
    pending = [node]
    while pending:
        item = pending.pop()
        if not isinstance(item, dict):
            continue
        children = item.get("children")
        if isinstance(children, list) and children:
            pending.extend(reversed(children))
        elif isinstance(item.get("id"), str):
            result.append(item["id"])
    return result


def _status_incomplete(artifact, stage, leaf_ids, key="requirements"):
    records = artifact.get(key)
    if not isinstance(records, dict):
        return []
    result = []
    for rid in leaf_ids:
        record = records.get(rid)
        if not isinstance(record, dict):
            result.append({"requirement": rid, "stage": stage, "status": "MISSING"})
        elif record.get("status") not in {"COMPLETE", "GREEN", "PASSED", "READY"}:
            result.append({"requirement": rid, "stage": stage,
                           "status": record.get("status", "UNKNOWN"),
                           **({"error": record["error"]} if record.get("error") else {})})
    return result


def _failed_evidence(value, requirement=None, path="evidence"):
    """Collect explicit failed checks while avoiding interpretation of prose."""
    result = []
    if isinstance(value, dict):
        rid = value.get("requirement_id", value.get("requirement", requirement))
        status = value.get("status")
        if isinstance(status, str) and status.upper() in {
            "FAILED", "ERROR", "VIOLATED", "TIMED_OUT", "NOT_PASSED",
        }:
            result.append({"requirement": rid, "evidence": path,
                           "status": status, **({"details": value["details"]}
                                                  if value.get("details") else {})})
        for key, child in value.items():
            if isinstance(child, (dict, list)):
                result.extend(_failed_evidence(child, rid, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            result.extend(_failed_evidence(child, requirement, f"{path}[{index}]"))
    return result


def collect_report(workspace):
    workspace = Path(workspace).resolve()
    arc = workspace / ".arc"
    compilation = _read(arc / "compilation.json")
    requirements = _read(arc / "requirements.json")
    leaf_ids = _leaves(requirements)
    stages = {
        "design_backend": ("backend_design.json", "requirements"),
        "implement_backend": ("backend_implementation.json", "requirements"),
        "implement_frontend": ("frontend_implementation.json", "requirements"),
    }
    incomplete = []
    for stage, (filename, key) in stages.items():
        artifact = _read(arc / filename)
        incomplete.extend(_status_incomplete(artifact, stage, leaf_ids, key))

    database = _read(arc / "db_schema.json")
    support = database.get("requirement_support")
    if isinstance(support, dict):
        for rid in leaf_ids:
            item = support.get(rid)
            if item is None:
                incomplete.append({"requirement": rid, "stage": "build_database", "status": "MISSING"})
            elif isinstance(item, dict) and item.get("status") in {"FAILED", "ERROR", "INCOMPLETE"}:
                incomplete.append({"requirement": rid, "stage": "build_database",
                                   "status": item["status"]})

    frontend_design = _read(arc / "frontend_design.json")
    for issue in frontend_design.get("obligation_verification", {}).get("issues", []):
        if isinstance(issue, dict):
            rid = issue.get("requirement", issue.get("requirement_id"))
            incomplete.append({"requirement": rid, "stage": "design_frontend",
                               "status": issue.get("type", "DESIGN_ISSUE"),
                               "details": issue.get("details")})

    failed_tests = []
    for filename in ("backend_implementation.json", "frontend_implementation.json"):
        artifact = _read(arc / filename)
        for rid, record in artifact.get("requirements", {}).items():
            if not isinstance(record, dict):
                continue
            if "test_result" in record:
                failed_tests.extend(_failed_evidence(
                    record["test_result"], rid,
                    f"{filename}.requirements.{rid}.test_result"
                ))
            checks = record.get("checks", {})
            if isinstance(checks, dict) and "test" in checks:
                failed_tests.extend(_failed_evidence(
                    checks["test"], rid,
                    f"{filename}.requirements.{rid}.checks.test"
                ))
    for filename in ("frontend_source_tests.json", "acceptance_evidence.json", "db_checks.json"):
        artifact = _read(arc / filename)
        failed_tests.extend(_failed_evidence(artifact, path=filename))
    # Repeated representations of the same check are common across stage reports.
    unique_tests = {}
    for item in failed_tests:
        unique_tests[(item.get("requirement"), item["evidence"], item["status"])] = item
    unique_incomplete = {}
    for item in incomplete:
        unique_incomplete[(item.get("stage"), item.get("requirement"), item.get("status"))] = item

    return {
        "workspace": str(workspace),
        "run_id": compilation.get("run_id"),
        "compilation_status": compilation.get("status"),
        "preview_ready": compilation.get("preview_ready"),
        "stages": {name: item.get("status") for name, item in compilation.get("stages", {}).items()
                   if isinstance(item, dict)},
        "failed_tests": list(unique_tests.values()),
        "incomplete_requirements": list(unique_incomplete.values()),
    }


def publish_report(workspace, debug_session=None):
    """Persist JSON and Markdown summaries without changing compiler outcomes."""
    workspace = Path(workspace).resolve()
    arc = workspace / ".arc"
    arc.mkdir(parents=True, exist_ok=True)
    report = collect_report(workspace)
    (arc / "diagnostic_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    lines = ["# Compilation diagnostics", "", f"- Workspace: `{workspace}`",
             f"- Run: `{report.get('run_id') or 'unknown'}`",
             f"- Compilation: `{report.get('compilation_status') or 'unknown'}`", "",
             "## Failed checks", ""]
    if report["failed_tests"]:
        lines.extend(f"- `{item.get('requirement') or 'unassigned'}` — `{item['status']}` ({item['evidence']})"
                     for item in report["failed_tests"])
    else:
        lines.append("No explicitly failed checks were recorded.")
    lines.extend(["", "## Incomplete requirements", ""])
    if report["incomplete_requirements"]:
        lines.extend(f"- `{item.get('requirement') or 'unassigned'}` — `{item['stage']}`: `{item['status']}`"
                     for item in report["incomplete_requirements"])
    else:
        lines.append("No incomplete requirements were recorded.")
    (arc / "diagnostic_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report
