"""Final backend checks over requirement-owned contracts and their local call graphs."""

from copy import deepcopy

from .primitive_links import CONTRACT_FIELDS, effects, route
from .primitive_obligation_verifier import verify_primitive_obligations


def verify_owner(tree, rid, entry):
    review = tree.database_designs[rid]
    return verify_primitive_obligations(
        review.get("direct_obligation", review["obligation"]), entry["primitives"]
    )


def design_issues(report, tree):
    """Index exact conflicts once. A provisional HTTP surface is never a verified declaration."""
    issues = {}
    routes, identities = {}, {}
    for rid, entry in report["requirements"].items():
        if entry["status"] not in {"COMPLETE", "PARTIAL"}:
            continue
        for api in entry.get("primitives", []):
            if api["type"] != "api":
                continue
            endpoint = route(api)
            owner, pid = routes.setdefault(endpoint, (rid, api["id"]))
            if pid != api["id"]:
                issues.setdefault(rid, []).append(
                    {"type": "route_conflict", "route": endpoint, "owner": owner, "expected_id": pid}
                )
            owner, previous = identities.setdefault(api["id"], (rid, api))
            changed = sorted(k for k in CONTRACT_FIELDS | {"signature"} if previous.get(k) != api.get(k))
            if changed:
                issues.setdefault(rid, []).append(
                    {"type": "contract_conflict", "api": api["id"], "owner": owner, "fields": changed}
                )
        if rid not in tree.database_designs:
            continue
        if entry["status"] == "PARTIAL":
            if entry.get("primitives"):
                issues.setdefault(rid, []).append({"type": "provisional_contracts"})
            continue
        verification = verify_owner(tree, rid, entry)
        check = verification["requirement_check"]
        if not check["passed"]:
            issues.setdefault(rid, []).append({"type": "missing_api_effects", **check["missing_in_apis"]})
        for aid, detail in verification["api_checks"].items():
            if not detail["passed"]:
                issues.setdefault(rid, []).append({"type": "callee_effects", "api": aid, **detail})
    return issues


def _compatible(left, right):
    return effects(left) == effects(right) and all(
        left.get(key) == right.get(key) for key in CONTRACT_FIELDS | {"type", "signature"}
    )


def reuse_callees(report, tree, rid, issues):
    """Extend a local graph using a verified copy of the exact same API. Never infer a new effect."""
    target = report["requirements"][rid]
    local = {p["id"]: p for p in target["primitives"]}
    repaired = {}
    for issue in issues:
        if issue["type"] != "callee_effects":
            continue
        aid = issue["api"]
        api = local[aid]
        choices = []
        for owner, entry in report["requirements"].items():
            if owner == rid or entry["status"] != "COMPLETE" or owner not in tree.database_designs:
                continue
            records = {p["id"]: p for p in entry["primitives"]}
            other = records.get(aid)
            if not other or not _compatible(api, other):
                continue
            if not verify_owner(tree, owner, entry)["passed"]:
                continue
            additions = [pid for pid in other.get("callees", [])
                         if pid not in local or pid not in api.get("callees", [])]
            if additions and all(pid not in local or _compatible(local[pid], records[pid]) for pid in additions):
                choices.append((len(additions), owner, additions, records))
        for _, owner, additions, records in sorted(choices):
            proposal = dict(local)
            proposal[aid] = {**api, "callees": list(dict.fromkeys([*api.get("callees", []), *additions]))}
            for pid in additions:
                # Caller lists belong to the local graph, even for an imported contract.
                callers = local.get(pid, {}).get("callers", [])
                proposal[pid] = {**local.get(pid, records[pid]), "callers": list(dict.fromkeys([*callers, aid]))}
            check = verify_owner(tree, rid, {"primitives": list(proposal.values())})
            if check["api_checks"][aid]["passed"]:
                local = proposal
                repaired[aid] = owner
                break
    if repaired:
        return {**target, "primitives": deepcopy(list(local.values())), "reused_callees_from": repaired}


def preserve_contracts(before, after):
    """A final proposal may add local effects, but cannot rewrite another owner's design."""
    updated = {p["id"]: p for p in after}
    for old in before:
        new = updated.get(old["id"])
        if not new or any(
            old.get(k) != new.get(k) for k in CONTRACT_FIELDS | {"signature", "type"} if k in old
        ):
            raise ValueError(f"Preserve the accepted contract of {old['id']}")
        if any(prior - current for prior, current in zip(effects(old), effects(new))):
            raise ValueError(f"Preserve accepted database effects of {old['id']}")
        for key in ("callers", "callees"):
            if set(old.get(key, [])) - set(new.get(key, [])):
                raise ValueError(f"Preserve existing {key} of {old['id']}")
