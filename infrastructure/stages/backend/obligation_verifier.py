"""Adapt backend design records to the shared source review gate."""

from infrastructure.stages.verifier import review_task


def verify_all_obligations(gate, tree, schema, rid, primitives, entry, report, *, can_repair):
    return gate.check(entry, lambda: review_task(tree, schema, rid, primitives),
                      entry.get("changed_files", []), tree=tree,
                      consumers=report.get("requirements", {}), can_repair=can_repair)
