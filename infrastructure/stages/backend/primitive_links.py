"""Rebuildable links over requirement-owned primitives and their consumers."""

from copy import deepcopy

from infrastructure.shared.agent import AgentTool
from infrastructure.stages.database.obligations.records import check_symbols


CONTRACT_FIELDS = {"request", "response", "input", "output", "precondition", "postcondition", "authorization"}
EDITABLE_FIELDS = CONTRACT_FIELDS | {"data_obligation", "callees", "callers"}
LINK_INSTRUCTION = """Related primitives are existing designs with other consumers. Reuse their IDs,
contracts and implementation where applicable. Field overlap is a retrieval hint; compare
purpose, scope and pre/postconditions before reuse. Preserve all supplied consumers' behavior.
Use inspect_related_primitive for full details and update_related_primitive for a source-backed
incremental correction to an earlier design. This also updates matching API contracts.
Put cross-requirement business rules in the responsible primitive's obligations and pre/postconditions.
For example, a record required after registration must be created by registration, even
when that rule is described by a later list requirement. Keep failure/cancel effects explicit.
"""


def fields(primitive):
    obligation = primitive.get("data_obligation", primitive.get("obligation", primitive))
    return set(obligation.get("read", [])) | set(obligation.get("write", []))


def same_primitive(left, right):
    if left.get("type") != right.get("type"):
        return False
    if left.get("id") == right.get("id"):
        return True
    return (left.get("type") == "api" and bool(left.get("signature"))
            and " ".join(left["signature"].split()) == " ".join(right.get("signature", "").split()))


class PrimitiveLinks:
    """Keep source records authoritative; never create a separate global primitive."""

    def __init__(self, design, tree, schema):
        self.design = design
        self.tree = tree
        self.schema = schema
        self.dependencies = {}
        for owner in tree.leaves:
            direct = set(tree.leaf_dependencies.get(owner, []))
            self.dependencies[owner] = direct | set().union(*(self.dependencies.get(dep, set()) for dep in direct))

    def records(self):
        return [{"requirement_id": rid, "primitive": primitive}
                for rid, entry in self.design.get("requirements", {}).items()
                for primitive in entry.get("primitives", [])]

    def related(self, rid, primitives=()):
        own = list(primitives) or [row["primitive"] for row in self.records() if row["requirement_id"] == rid]
        symbols = set().union(*(fields(p) for p in own)) if own else set()
        symbols |= fields(self.schema.get("requirement_support", {}).get(rid, {}))
        tables = {symbol.split(".")[0] for symbol in symbols}
        references = {target for p in own for key in ("callers", "callees") for target in p.get(key, [])}
        related = []
        for row in self.records():
            if row["requirement_id"] == rid:
                continue
            primitive = row["primitive"]
            overlap = symbols & fields(primitive)
            direct = primitive["id"] in references or any(same_primitive(p, primitive) for p in own)
            same_table = tables & {symbol.split(".")[0] for symbol in fields(primitive)}
            dependency = (row["requirement_id"] in self.dependencies.get(rid, set())
                          or rid in self.dependencies.get(row["requirement_id"], set()))
            if direct or overlap or same_table or dependency:
                related.append({**row, "overlap": sorted(overlap), "direct": direct})
        return sorted(related, key=lambda row: (not row["direct"], -len(row["overlap"]),
                                                row["requirement_id"], row["primitive"]["id"]))

    def context(self, rid, primitives=()):
        related = self.related(rid, primitives)
        symbols = fields(self.schema.get("requirement_support", {}).get(rid, {}))
        tables = {symbol.split(".")[0] for symbol in symbols}
        owners = {row["requirement_id"] for row in related}
        # Include later requirements before their primitives exist, including module dependencies.
        dependencies = self.dependencies.get(rid, set())
        for other in self.tree.leaves:
            obligation = self.schema.get("requirement_support", {}).get(other, {})
            same_table = tables & {symbol.split(".")[0] for symbol in fields(obligation)}
            if same_table or other in dependencies or rid in self.dependencies.get(other, set()):
                owners.add(other)
        owners.discard(rid)
        return {
            "instruction": LINK_INSTRUCTION,
            "primitives": [{"requirement_id": row["requirement_id"], "overlap": row["overlap"],
                            **{key: row["primitive"][key] for key in
                               ("id", "type", "signature", "data_obligation", "precondition", "postcondition")
                               if key in row["primitive"]}} for row in related],
            "requirements": {owner: self.tree.design_source(owner) for owner in sorted(owners)},
            "changes": [change for change in self.design.get("changes", [])
                        if rid in change["affected_requirements"]],
        }

    def matching(self, primitive):
        return [row for row in self.records() if same_primitive(row["primitive"], primitive)]

    def affected(self, primitive):
        """Follow explicit callers transitively, including copies under other requirements."""
        records = self.records()
        selected = [row for row in records if same_primitive(row["primitive"], primitive)]
        identities = {row["primitive"]["id"] for row in selected}
        while True:
            callers = [row for row in records if identities.intersection(row["primitive"].get("callees", []))]
            expanded = identities | {row["primitive"]["id"] for row in callers}
            if expanded == identities:
                break
            identities = expanded
        return sorted({row["requirement_id"] for row in records if row["primitive"]["id"] in identities})

    def publish(self, primitive):
        """Propagate an accepted wire contract to every existing copy, preserving local call graphs."""
        contract = {key: deepcopy(primitive[key]) for key in CONTRACT_FIELDS if key in primitive}
        for row in self.matching(primitive):
            row["primitive"].update(deepcopy(contract))

    def tools(self, rid):
        def locate(requirement_id, primitive_id):
            for row in self.records():
                if row["requirement_id"] == requirement_id and row["primitive"]["id"] == primitive_id:
                    return row["primitive"]
            raise ValueError(f"Unknown primitive {requirement_id}/{primitive_id}")

        def inspect(requirement_id, primitive_id):
            primitive = locate(requirement_id, primitive_id)
            return {"primitive": deepcopy(primitive), "consumers": [
                {"requirement_id": row["requirement_id"], "primitive_id": row["primitive"]["id"]}
                for row in self.matching(primitive)], "requirement": self.tree.design_source(requirement_id)}

        def update(requirement_id, primitive_id, changes, reason):
            if not reason.strip() or not changes or changes.keys() - EDITABLE_FIELDS:
                raise ValueError("Supply a source-backed reason and only contract, obligation or caller/callee changes")
            primitive = locate(requirement_id, primitive_id)
            candidate = {**primitive, **deepcopy(changes)}
            check_symbols([candidate["data_obligation"]], self.schema)
            for key in changes.keys() & CONTRACT_FIELDS:
                expected = str if key in {"precondition", "postcondition"} else dict
                if not isinstance(changes[key], expected) or (expected is str and not changes[key].strip()):
                    raise ValueError(f"Invalid {key}")
            available = {p["id"] for p in self.design["requirements"][requirement_id].get("primitives", [])}
            for key in ("callees", "callers"):
                if key in changes and (not isinstance(changes[key], list)
                                       or any(not isinstance(value, str) or value not in available for value in changes[key])):
                    raise ValueError(f"{key} must reference primitives declared in {requirement_id}")
            if candidate == primitive:
                return {"status": "unchanged"}
            affected = self.affected(primitive)
            primitive.update(candidate)
            self.publish(primitive)
            if "data_obligation" in changes:
                for row in self.matching(primitive):
                    row["primitive"]["data_obligation"] = deepcopy(candidate["data_obligation"])
            self.design.setdefault("changes", []).append({"by": rid, "requirement_id": requirement_id,
                "primitive_id": primitive_id, "fields": sorted(changes), "reason": reason,
                "affected_requirements": affected})
            return {"status": "updated", "primitive": deepcopy(primitive), "affected_requirements": affected,
                    "instruction": "Inspect affected callers and update their contracts if this change alters their behavior."}

        identity = {"requirement_id": {"type": "string"}, "primitive_id": {"type": "string"}}
        return [AgentTool("inspect_related_primitive", "Read an existing primitive and all matching consumers.",
                          {"type": "object", "properties": identity, "required": list(identity),
                           "additionalProperties": False}, inspect),
                AgentTool("update_related_primitive", "Apply a justified partial update and propagate its contract to matching primitives.",
                          {"type": "object", "properties": {**identity, "changes": {"type": "object"},
                                                             "reason": {"type": "string"}},
                           "required": [*identity, "changes", "reason"], "additionalProperties": False}, update)]

