"""Validate the whole design in memory, but propose changes for one owner at a time."""

from collections import Counter
import json

from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError


def _key(issue):
    return json.dumps(issue, sort_keys=True, ensure_ascii=False, default=str)


def repair_design(state, owners, inspect, propose, *, limit, retry_rejected=True, console=None, label="Design"):
    """Callbacks must keep candidates isolated until their diagnostics are accepted.

    inspect returns {owner: [issue, ...]}. Only listed owners are actionable.
    Each accepted candidate removes at least one issue without adding any.
    """
    if not limit:
        return state
    issues = inspect(state)
    history = {}
    for rid in owners:
        if not issues.get(rid):
            continue
        attempts = history[rid] = []
        previous = None
        feedback = []
        for _ in range(limit):
            if not issues.get(rid):
                break
            if console:
                console.show(f"{label} | Final repair | {rid}", f"Attempt {len(attempts) + 1}/{limit}")
            try:
                candidate = propose(state, rid, issues[rid], feedback)
                updated = inspect(candidate)
                added = []
                for owner, items in updated.items():
                    known = Counter(map(_key, issues.get(owner, [])))
                    for item in items:
                        key = _key(item)
                        if known[key]:
                            known[key] -= 1
                        else:
                            added.append({"owner": owner, "issue": item})
                if not added and len(updated.get(rid, [])) < len(issues[rid]):
                    state, issues = candidate, updated
                    attempts.append({"accepted": True, "remaining": len(issues.get(rid, []))})
                    previous, feedback = None, []
                    continue
                feedback = added[:5] or [
                    {"error": "No target issue resolved. Preserve all accepted constraints."}
                ]
            except ModelRequestError as error:
                attempts.append({"accepted": False, "error": str(error)})
                break
            except (ValueError, IncompleteModelStreamError) as error:
                feedback = [{"error": str(error)[:1500]}]
            except Exception as error:
                attempts.append({"accepted": False, "error": f"{type(error).__name__}: {error}"})
                break
            attempts.append({"accepted": False, "diagnostics": feedback})
            signature = _key(feedback)
            if not retry_rejected or signature == previous:
                break
            previous = signature
    if history:
        state = {**state, "final_repairs": history}
    return state
