"""Plan model batches in document order and pack their shared context."""

import json

from infrastructure.debug import batch_scope

from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError


def leaf_batches(tree, size):
    """Chunk each top-level module by its leaves, ignoring dependency edges."""
    if type(size) is not int or not 1 <= size <= 5:
        raise ValueError("A batch must contain between one and five leaves")

    def leaves(rid):
        if not tree.children[rid]:
            yield rid
        for child in tree.children[rid]:
            yield from leaves(child)

    root = next(iter(tree.raw))
    for module in tree.children[root] or [root]:
        members = list(leaves(module))
        for start in range(0, len(members), size):
            yield members[start:start + size]


def module_outline(tree, members):
    """Describe only the ancestors of these leaves, without their scenarios or siblings."""
    selected = set(members)
    branches = set(selected)
    for rid in members:
        while rid in tree.parents:
            rid = tree.parents[rid]
            branches.add(rid)

    def visit(rid, depth):
        if rid not in branches:
            return
        requirement = tree.requirements[rid]
        indent = "  " * depth
        role = "leaf" if rid in selected else "context"
        yield f"{indent}- {rid} [{role}] {requirement['name']}".rstrip()
        if rid not in selected and requirement["description"]:
            for line in requirement["description"].splitlines():
                yield f"{indent}  {line}"
        for child in tree.children[rid]:
            yield from visit(child, depth + 1)

    return "\n".join(visit(next(iter(tree.raw)), 0))


BATCH_RULE = """
The module outline gives context and document order. Only IDs in requirements are work items.
Apply the single-leaf instructions independently to each item, in document order.
Each leaf inherits shared fields. Merge shared and leaf-specific entries of the same
map by ID. Never borrow another leaf's private contracts, controls or evidence.
Return one JSON object keyed by the exact leaf IDs.
Each value follows the single-leaf output format and independently accounts for that
leaf's description, scenarios, source data and evidence. Shared context is reusable
evidence, not a reason to omit leaf-specific behavior. Emit no module entries,
commentary, duplicated evidence, or extra wrapper.
"""


def _identical(values):
    first = values[0]
    if all(value is first for value in values[1:]):
        return True
    # JSON equality must distinguish false from 0, including inside contracts.
    if any(value != first for value in values[1:]):
        return False
    return len({json.dumps(value, sort_keys=True, ensure_ascii=False) for value in values}) == 1


def share_context(tasks, fields):
    """Factor exact repeats only. Keep scoped differences on their owning leaf."""
    shared = {}
    for key in fields:
        if any(key not in task for task in tasks.values()):
            continue
        values = [task[key] for task in tasks.values()]
        if _identical(values):
            shared[key] = values[0]
            for task in tasks.values():
                del task[key]
        elif all(isinstance(value, dict) for value in values):
            common = {k: v for k, v in values[0].items() if all(k in value for value in values)
                      and _identical([value[k] for value in values])}
            if common:
                shared[key] = common
                for task in tasks.values():
                    task[key] = {k: v for k, v in task[key].items() if k not in common}
    return shared


def request_proposals(model, prompt, tree, tasks, *, shared_fields=(), text_limit=240_000):
    """Return proposals, or None to split an oversized group before any request."""
    if len(tasks) < 2:
        return {}
    requirements = {rid: {key: value for key, value in task.items() if key != "_images"}
                    for rid, task in tasks.items()}
    attachments = [{**item, "id": f"{rid}/{item.get('id', item['reference'])}"}
                   for rid, task in tasks.items() for item in task.get("_images", [])]
    shared = share_context(requirements, shared_fields)
    payload = {"module_outline": module_outline(tree, requirements), "requirements": requirements}
    if shared:
        payload["shared"] = shared
    # Keep oversized inputs intact on the single-leaf path.
    image_size = sum(len(data) for data in {item["data"] for item in attachments})
    if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))) > text_limit or image_size > 1_500_000:
        return None
    if attachments:
        payload["_images"] = attachments
    try:
        with batch_scope(tasks):
            result = model.generate_json(prompt + BATCH_RULE, payload)
    except (ValueError, IncompleteModelStreamError, ModelRequestError) as error:
        print(f"Batch request failed for {list(tasks)}, retrying individually: {error}", flush=True)
        return {}
    return {rid: result[rid] for rid in tasks if rid in result} if isinstance(result, dict) else {}


def design_proposals(tree, size, prepare):
    """Prepare each group against the state published by prior groups."""
    def propose(members):
        if len(members) == 1:
            yield members[0], None
            return
        try:
            proposals = prepare(members)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            # Failure to prepare a group must not interrupt its siblings.
            print(f"Batch preparation failed for {members}, retrying individually: {error}", flush=True)
            proposals = {}
        if proposals is None:
            # Build the right half only after the caller has published the left
            # half. It can then reuse the new contracts and UI IDs.
            middle = len(members) // 2
            yield from propose(members[:middle])
            yield from propose(members[middle:])
            return
        for rid in members:
            yield rid, proposals.get(rid)

    for members in leaf_batches(tree, size):
        yield from propose(members)


def compact_source(task):
    """The module outline carries identity and inherited requirement text."""
    return {key: value for key, value in task.items()
            if key not in {"requirement_id", "requirement_name", "ancestor_context"} and value not in ([], {}, "", None)}
