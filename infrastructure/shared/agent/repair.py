"""Bound no-progress retries within one failed validation, never across requirements."""
import hashlib

from infrastructure.shared.agent.files import source_paths


def repair_inputs(root, layer):
    digest = hashlib.sha256()
    paths = set(source_paths(root, layer))
    paths.update(("package.json", "package-lock.json", "npm-shrinkwrap.json", "node_modules/.package-lock.json"))
    for name in sorted(paths):
        path = root / name
        if path.is_file() and not path.is_symlink():
            digest.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def repair_once(agent, feedback, *, root, layer, console, max_turns, retry=False):
    """Compare actual bytes, including edits that were undone in the same round."""
    before = repair_inputs(root, layer)
    # Detect returns to an earlier failing implementation even after intervening edits.
    # Keep the repair budget intact and let the agent choose a different correction.
    key = (feedback.get("type"), before)
    history = vars(agent).get("_repair_history", [])
    if key in history and not retry:
        feedback = {**feedback, "progress": "This source and design state already failed the same kind of "
                    "check. Compare the intervening changes and resolve both constraints together. "
                    "Avoid undoing a valid correction."}
    agent._repair_history = [*history[-5:], key]
    if retry:
        feedback = {**feedback, "progress": "No net change since the same failure. Identify a new "
                    "hypothesis and make a minimal correction. Avoid repeating the previous edit."}
    result = agent.run(feedback, console=console, max_turns=max_turns, resume=True)
    changed = (result.get("dependencies_installed") or result["status"] == "ERROR"
               or before != repair_inputs(root, layer))
    return result, changed


def recover_batches(agent, result, *, check, counts, budgets, console, max_turns):
    """Salvage partial edits before rollback. A build alone never completes a batch."""
    if not result.get("pending_batches") or not (result.get("changed_paths") or result.get("changed_files")):
        return result
    while counts["build"] < budgets["build"]:
        failure = check()
        if not failure:
            break
        counts["build"] += 1
        before = repair_inputs(agent.output_dir, agent.file_tools.scope[0])
        result = agent.resume_batch(failure, console=console, max_turns=max_turns)
        if not result.get("pending_batches") or before == repair_inputs(agent.output_dir, agent.file_tools.scope[0]):
            break
    return result
