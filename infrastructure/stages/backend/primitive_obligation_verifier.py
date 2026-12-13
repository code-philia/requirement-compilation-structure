"""Obligation verification for Phase 1 primitives.

Verifies:
1. REQ.obligation ⊆ ∪(API.obligation) for all API primitives
2. API.obligation = ∪(DBAccess.obligation) for each API's callees
"""

from typing import Dict, List

from infrastructure.stages.database.obligations.records import normalize_record


def verify_primitive_obligations(
    requirement_obligation: Dict[str, List[str]],
    primitives: List[dict]
) -> Dict:
    """Verify obligation conservation in Phase 1 primitives.

    Args:
        requirement_obligation: Requirement's data obligation {"read": [...], "write": [...]}
        primitives: List of primitives from Phase 1

    Returns:
        {
            "passed": bool,
            "requirement_check": {...},
            "api_checks": {...}
        }
    """
    # Absence is not an empty effect. Keep partial contracts out of this gate.
    normalize_record(requirement_obligation)
    for primitive in primitives:
        normalize_record(primitive.get("data_obligation"))
    # Separate API and DB Access primitives
    api_prims = [p for p in primitives if p.get("type") == "api"]
    db_prims = {p["id"]: p for p in primitives if p.get("type") == "db_access"}

    result = {
        "passed": True,
        "requirement_check": {},
        "api_checks": {}
    }

    # Check 1: REQ.obligation ⊆ ∪(API.obligation)
    req_check = verify_requirement_obligation(requirement_obligation, api_prims)
    result["requirement_check"] = req_check

    if not req_check["passed"]:
        result["passed"] = False

    # Check 2: For each API, API.obligation = ∪(DBAccess.obligation)
    for api in api_prims:
        api_check = verify_api_obligation(api, db_prims)
        result["api_checks"][api["id"]] = api_check

        if not api_check["passed"]:
            result["passed"] = False

    return result


def verify_requirement_obligation(
    req_obligation: Dict[str, List[str]],
    api_primitives: List[dict]
) -> Dict:
    """Verify REQ.obligation ⊆ ∪(API.obligation).

    Returns:
        {
            "passed": bool,
            "missing_in_apis": {"read": [...], "write": [...]},
            "extra_in_apis": {"read": [...], "write": [...]}
        }
    """
    req_read = set(req_obligation.get("read", []))
    req_write = set(req_obligation.get("write", []))

    # Union of all API obligations
    api_read_union = set()
    api_write_union = set()

    for api in api_primitives:
        obl = api.get("data_obligation", {})
        api_read_union.update(obl.get("read", []))
        api_write_union.update(obl.get("write", []))

    # Reused APIs can have additional effects.
    missing_read = req_read - api_read_union
    missing_write = req_write - api_write_union
    extra_read = api_read_union - req_read
    extra_write = api_write_union - req_write

    passed = not missing_read and not missing_write

    return {
        "passed": passed,
        "missing_in_apis": {
            "read": sorted(missing_read),
            "write": sorted(missing_write)
        },
        "extra_in_apis": {
            "read": sorted(extra_read),
            "write": sorted(extra_write)
        }
    }


def verify_api_obligation(
    api_primitive: dict,
    db_primitives: Dict[str, dict]
) -> Dict:
    """Verify API.obligation = ∪(DBAccess.obligation) for api's callees.

    Returns:
        {
            "passed": bool,
            "missing_in_callees": {"read": [...], "write": [...]},
            "extra_in_callees": {"read": [...], "write": [...]}
        }
    """
    api_obl = api_primitive.get("data_obligation", {})
    api_read = set(api_obl.get("read", []))
    api_write = set(api_obl.get("write", []))

    # Union of callee obligations
    callee_read_union = set()
    callee_write_union = set()

    for callee_id in api_primitive.get("callees", []):
        callee = db_primitives.get(callee_id)
        if callee:
            callee_obl = callee.get("data_obligation", {})
            callee_read_union.update(callee_obl.get("read", []))
            callee_write_union.update(callee_obl.get("write", []))

    # Check equality
    missing_read = api_read - callee_read_union
    missing_write = api_write - callee_write_union
    extra_read = callee_read_union - api_read
    extra_write = callee_write_union - api_write

    unknown = sorted(set(api_primitive.get("callees", [])) - db_primitives.keys())
    passed = (not unknown and not missing_read and not missing_write and
              not extra_read and not extra_write)

    return {
        "passed": passed,
        "unknown_callees": unknown,
        "missing_in_callees": {
            "read": sorted(missing_read),
            "write": sorted(missing_write)
        },
        "extra_in_callees": {
            "read": sorted(extra_read),
            "write": sorted(extra_write)
        }
    }


def format_verification_report(verification: Dict) -> str:
    """Format verification result as text for LLM fix prompt.

    Args:
        verification: Result from verify_primitive_obligations

    Returns:
        Formatted text report
    """
    lines = []

    if verification["passed"]:
        lines.append("✓ All obligation checks passed")
        return "\n".join(lines)

    lines.append("✗ Obligation verification failed\n")

    # Requirement check
    req_check = verification["requirement_check"]
    if not req_check["passed"]:
        lines.append("## Requirement Obligation Check")
        lines.append("Expected: REQ.obligation is covered by API obligations\n")

        missing = req_check["missing_in_apis"]
        if missing["read"] or missing["write"]:
            lines.append("Missing in APIs (must add to APIs):")
            if missing["read"]:
                lines.append(f"  Read: {', '.join(missing['read'])}")
            if missing["write"]:
                lines.append(f"  Write: {', '.join(missing['write'])}")

        extra = req_check["extra_in_apis"]
        if extra["read"] or extra["write"]:
            lines.append("Additional API effects (preserve effects justified by other consumers):")
            if extra["read"]:
                lines.append(f"  Read: {', '.join(extra['read'])}")
            if extra["write"]:
                lines.append(f"  Write: {', '.join(extra['write'])}")

        lines.append("")

    # API checks
    api_checks = verification["api_checks"]
    failed_apis = {aid: check for aid, check in api_checks.items() if not check["passed"]}

    if failed_apis:
        lines.append("## API Obligation Checks")

        for api_id, check in failed_apis.items():
            lines.append(f"\n### API: {api_id}")
            lines.append("Expected: API.obligation = ∪(DBAccess.obligation) for callees\n")

            if check.get("unknown_callees"):
                lines.append(f"Unknown DB access callees: {check['unknown_callees']}")
            missing = check["missing_in_callees"]
            if missing["read"] or missing["write"]:
                lines.append("Missing in callees (must add to DB Access primitives):")
                if missing["read"]:
                    lines.append(f"  Read: {', '.join(missing['read'])}")
                if missing["write"]:
                    lines.append(f"  Write: {', '.join(missing['write'])}")

            extra = check["extra_in_callees"]
            if extra["read"] or extra["write"]:
                lines.append("Extra in callees (not in API, should remove or add to API):")
                if extra["read"]:
                    lines.append(f"  Read: {', '.join(extra['read'])}")
                if extra["write"]:
                    lines.append(f"  Write: {', '.join(extra['write'])}")

    return "\n".join(lines)
