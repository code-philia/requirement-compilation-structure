"""Bounded source-only repairs for the existing end-of-stage review set."""

from copy import deepcopy

from infrastructure.shared.models.text import ModelRequestError
from infrastructure.stages.verifier import repair_feedback
from infrastructure.utils.files import save_bytes


def _sources(directory):
    return {
        p: p.read_bytes()
        for p in directory.rglob("*")
        if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(directory)
    }


def _restore(directory, baseline):
    current = _sources(directory)
    for path in current.keys() - baseline.keys():
        path.unlink()
    for path, data in baseline.items():
        if current.get(path) != data:
            save_bytes(path, data)


def _regressed(before, after):
    if not before:
        return False
    if not after or (before["status"] == "SATISFIED" and after["status"] != "SATISFIED"):
        return True

    if before["status"] == "VIOLATED" and after["status"] in {"UNKNOWN", "SKIPPED"}:
        return True

    def issues(result):
        return {
            (item["id"], item["status"])
            for item in result.get("findings", [])
            if item["status"] in {"VIOLATED", "DESIGN_CONFLICT"}
        }

    return bool(issues(after) - issues(before))


def _gate(feedback):
    if feedback["type"] == "obligation_error":
        return "obligation"
    return "build" if feedback["type"] in {"build_error", "typecheck_error"} else "test"


def repair_regressions(
    root,
    layer,
    entries,
    scope,
    budgets,
    *,
    make_agent,
    validate,
    console,
    max_turns,
    test_failures=None,
    review_ids=None,
):
    """Only retry failures from the existing final pass, with its remaining budgets."""
    key = "obligation" if layer == "frontend" else "verification"
    directory = (root / layer / "src").resolve()
    for rid in scope:
        entry = entries[rid]
        verdict = entry.get(key, {})
        feedback = (test_failures or {}).get(rid)
        if feedback is None:
            if (review_ids is not None and rid not in review_ids) or entry.get("status") != "COMPLETE":
                continue
            if not verdict.get("repair") or verdict.get("status") != "VIOLATED":
                continue
            feedback = repair_feedback(verdict)
        counts = entry.setdefault("repair_iterations", {})
        if counts.get(_gate(feedback), 0) >= budgets[_gate(feedback)]:
            continue
        baseline = _sources(directory)
        prior = {owner: deepcopy(entries[owner]) for owner in scope}
        attempts = []
        accepted = False
        interrupted = False
        try:
            agent = make_agent(rid, entry)
            agent.source_only = True
            while feedback:
                gate = _gate(feedback)
                if counts.get(gate, 0) >= budgets[gate]:
                    break
                counts[gate] = counts.get(gate, 0) + 1
                attempt = {"gate": gate, "iteration": counts[gate]}
                attempts.append(attempt)
                task = {
                    **feedback,
                    **attempt,
                    "scope": "Minimal source-only repair. Preserve passing behavior. "
                    "Do not change dependencies, tests, or published designs.",
                }
                if layer == "backend" and "test_generation" in entry:
                    task["http_tests"] = entry["test_generation"]["files"]
                result = agent.run(task, console=console, max_turns=max_turns, resume=len(attempts) > 1)
                if result["status"] == "ERROR":
                    attempt["error"] = result.get("error", "Repair failed")
                    break
                if result.get("summary"):
                    attempt["summary"] = result["summary"]
                paths = result.get("changed_paths", result.get("changed_files", []))
                entry["changed_files"] = sorted(set(entry.get("changed_files", [])) | set(paths))
                if _sources(directory) == baseline:
                    attempt["error"] = "No net source change"
                    break
                feedback = validate(rid, entry, counts.get("obligation", 0) < budgets["obligation"])
                if feedback:
                    attempt["failure"] = feedback["type"]
                    if feedback["type"] in {"generated_test_error", "missing_api_coverage"}:
                        break
                    continue
                current = entry.get(key, {})
                attempt["review"] = current.get("status", "NOT_RUN")
                if current.get("repair"):
                    feedback = repair_feedback(current)
                    continue
                # A previously green test must not be risked for an inconclusive review.
                if verdict.get("status") == "VIOLATED" and current.get("status") != "SATISFIED":
                    break
                if current.get("status") == "VIOLATED" and current.get("mode") == "repair":
                    break
                entry["status"] = "COMPLETE"
                for owner in scope:
                    if owner == rid or prior[owner]["status"] != "COMPLETE":
                        continue
                    other = entries[owner]
                    previous = prior[owner].get(key, {})
                    failure = validate(owner, other, bool(previous.get("repair")))
                    if (
                        not failure
                        and previous.get("repair")
                        and previous.get("digest")
                        and previous["digest"] == other.get(key, {}).get("digest")
                    ):
                        other[key] = previous
                    if failure or _regressed(previous, other.get(key)):
                        attempt["regressed"] = owner
                        break
                else:
                    accepted = True
                break
        except Exception as error:
            interrupted = isinstance(error, ModelRequestError) and error.status_code == 402
            if interrupted and attempts:
                counts[attempts[-1]["gate"]] -= 1
            attempts.append({"error": str(error)})
            if interrupted:
                raise
        finally:
            if not accepted:
                _restore(directory, baseline)
                entries.update(prior)
                entries[rid].setdefault("repair_iterations", {}).update(counts)
                if key in entries[rid]:
                    entries[rid][key]["repair"] = False
                if interrupted:
                    for owner in scope:
                        history = entries[owner].get("verification_history", [])
                        if history and entries[owner].get(key, {}).get("status") == "VIOLATED":
                            history[-1] = {**history[-1], "repair": False}
            entries[rid].setdefault("regression_repairs", []).append(
                {"accepted": accepted, "attempts": attempts}
            )
            console.show(
                f"{layer} regression | {rid}", "Accepted" if accepted else "Retained previous source"
            )
