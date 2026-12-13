"""Evidence-backed startup rows, independent of SQL implementation."""

import json

from infrastructure.shared.agent import AgentTool
from infrastructure.shared.project.authentication import contract
from infrastructure.stages.requirements.data import source_data_records
from infrastructure.utils.files import save_json

RULES = """
Maintain database insertion IR alongside the logical schema. IR is data, never SQL.
Each row has a stable id, canonical entity, values, locator, source_refs and reason.
values maps canonical columns to final persisted values. Use real primary/foreign key
values shared across related rows; omit columns only when DDL can supply them. JSON
columns may use JSON objects/arrays. Use numbers for numeric SQLite storage and strings
for TEXT, including exact decimals stored as TEXT. Preserve exact business identifiers.
locator is a non-null primary/unique key (possibly composite), repeated in values.
source_refs requires a matching root SEED ID. Requirement, scenario and evidence
references are optional supporting context only. reason explains the semantic mapping, derived FK/support rows and any
assumptions. Reuse the same row ID to replace its complete definition; use remove
only to consolidate or retract a row with a documented reason.
Never put account secrets or password hashes in IR. Use non-secret identifiers and
profile fields. Credential initialization is handled at implementation time.
Map every explicit root business SEED by its ID, including noncanonical labels.
Only allowed_root_seed_ids authorize startup rows. If root_description is supplied,
its source ID may be used ONLY for explicitly required initial content, including
provided accounts. Explain the supporting statement without copying secrets.
Examples, possible actions and general capabilities never authorize rows.
Cite one of the eligible IDs for each
startup row, including a parent or detail strictly required to materialize that seed.
Map incomplete or prose root data to the canonical schema, keeping known values and
inferring only necessary keys and relationships. Use defaults or NULL where suitable.
Requirements and Given/When/Then describe scenario state and its producer. A Given
may reference a root seed, an earlier requirement, or UI setup in the case. Do not
turn a Given, test selector, scenario-created record or derived state into startup
data. Record missing setup as a prerequisite gap when no source producer is known.
"""

STRING = {"type": "string"}
STRINGS = {"type": "array", "items": STRING}
ROW = {
    "type": "object",
    "properties": {
        "id": {**STRING, "description": "Stable IR row ID. Reusing it replaces the complete row."},
        "entity": {**STRING, "description": "Canonical schema table name."},
        "values": {"type": "object", "description": "Canonical column keys to final persisted JSON values. Never SQL expressions or credentials."},
        "locator": {"type": "object", "description": "Non-null unique column values, exactly duplicated in values, for SQLite verification."},
        "source_refs": {**STRINGS, "description": "At least one root SEED ID, optionally with requirement or scenario evidence."},
        "reason": {**STRING, "description": "Why this startup row is needed and how its values and relationships follow from evidence."},
    },
    "required": ["id", "entity", "values", "locator", "source_refs", "reason"],
    "additionalProperties": False,
}


def stored_value(field, value):
    if value is None:
        return None
    if field["type"] == "json" and not isinstance(value, str):
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    if isinstance(value, (dict, list)):
        raise ValueError("Use structured values only for JSON columns")
    if not isinstance(value, (str, int, float)):
        raise ValueError("Expected a SQLite scalar")
    json.dumps(value, allow_nan=False)
    return int(value) if isinstance(value, bool) else value


class InsertIR:
    def __init__(self, arc_dir, schema, raw, document=None):
        from infrastructure.stages.requirements.tree import RequirementTree
        tree = RequirementTree(raw)
        self.step_ids = tree.own_steps
        self.arc_dir, self.schema = arc_dir, schema
        self.document = document if document is not None else {
            "version": 1, "rows": {}, "requirement_reviews": {}, "changes": []}
        managed = {ref: account["id"] for account in contract(arc_dir.parent).get("bootstrap_accounts", [])
                   for ref in account.get("source_refs", [])}
        self.bootstrap_sources = managed
        self.seed_sources = {}
        for row in source_data_records(raw, root_only=True):
            if row["lifecycle"] != "SEED" or row["entity"] == "test account":
                continue
            if account_id := managed.get(row["id"]):
                row = {**row, "bootstrap_user_id": account_id,
                       "properties": {key: value for key, value in row["properties"].items() if key != "password"}}
            self.seed_sources[row["id"]] = row
        self.source_ids = set(self.seed_sources)
        # Plain trees can declare initial content in prose. Unlike structured
        # SEED records, a description alone never requires an insertion.
        self.root_description = {}
        text = tree.requirements[raw["id"]]["description"]
        if "spec_version" not in raw and not raw.get("data") and text.strip():
            ref = raw["id"] + ".description"
            self.root_description = {"id": ref, "text": text}
            self.source_ids.add(ref)

    def save(self):
        save_json(self.arc_dir / "db_insert_ir.json", self.document)

    def select(self, entities=(), ids=()):
        rows = self.document["rows"]
        if not entities and not ids:
            return {"row_index": [{"id": key, "entity": row["entity"], "locator": row["locator"]}
                                  for key, row in list(rows.items())[:150]], "total": len(rows)}
        return {"rows": {key: row for key, row in rows.items() if key in ids or row["entity"] in entities
                         or any(ref in ids for ref in row["source_refs"])}}

    def missing_sources(self):
        covered = set(self.document.get("source_dispositions", {}))
        for row in self.document["rows"].values():
            for ref in row["source_refs"]:
                source = self.seed_sources.get(ref)
                if source and (row["id"] == ref or source["entity"] not in self.schema["entities"]
                               or row["entity"] == source["entity"]):
                    covered.add(ref)
        return self.seed_sources.keys() - covered

    def classify_source(self, id, lifecycle, reason):
        source = self.seed_sources.get(id)
        if not source or not source.get("lifecycle_inferred") or lifecycle not in ("CREATED", "DERIVED"):
            raise ValueError("Only an unlabelled data source can be classified as CREATED or DERIVED")
        if any(id in row["source_refs"] for row in self.document["rows"].values()) or not reason.strip():
            raise ValueError("Remove any already-mapped startup rows and provide evidence for this lifecycle")
        self.document.setdefault("source_dispositions", {})[id] = {"lifecycle": lifecycle, "reason": reason}
        self.save()
        return {"source": id, "lifecycle": lifecycle}

    def upsert(self, id, entity, values, locator, source_refs, reason):
        if not id.strip() or not reason.strip() or not source_refs or any(not ref.strip() for ref in source_refs):
            raise ValueError("Supply a stable ID, evidence and a concrete mapping rationale")
        if set(source_refs) & self.document.get("source_dispositions", {}).keys():
            raise ValueError("A source classified as CREATED or DERIVED cannot be inserted as startup data")
        row = dict(id=id, entity=entity, values=values, locator=locator, source_refs=source_refs, reason=reason)
        self.assertion(row)
        self.document["rows"][id] = row
        self.save()
        return {"saved": id, "entity": entity}

    def remove(self, id, reason):
        if id not in self.document["rows"] or not reason.strip():
            raise ValueError("Supply an existing row ID and a removal rationale")
        del self.document["rows"][id]
        self.document["changes"].append({"removed": id, "reason": reason})
        self.save()
        return {"removed": id}

    def startup_context(self):
        """Separate evidence that authorizes inserts from references to existing rows."""
        return {
            "allowed_root_seed_ids": sorted(self.source_ids - self.document.get("source_dispositions", {}).keys()),
            "existing_ir_rows": {key: row["entity"] for key, row in self.document["rows"].items()},
            "bootstrap_source_to_account": self.bootstrap_sources,
            "scenario_data": "Scenario, test and action-created facts alone never authorize startup inserts.",
        }

    def assertion(self, row):
        id, entity = row["id"], row["entity"]
        if not (set(row["source_refs"]) & (self.source_ids - self.document.get("source_dispositions", {}).keys())):
            allowed = sorted(self.source_ids - self.document.get("source_dispositions", {}).keys())
            raise ValueError(f"{id}: missing root SEED in source_refs. Eligible IDs: {allowed}. "
                             "Only use a matching source. Otherwise omit the row.")
        table = self.schema["entities"].get(entity)
        if table is None:
            raise ValueError(f"{id}: unknown table {entity}")
        fields, values, locator = table["fields"], row["values"], row["locator"]
        if not values or not locator or set(values) - fields.keys():
            raise ValueError(f"{id}: use canonical fields and a nonempty unique locator")
        keys = [{key for key, field in fields.items() if field["primary_key"]}]
        keys += [{key} for key, field in fields.items() if field["unique"] and not field["primary_key"]]
        keys += [set(group) for group in table.get("unique_constraints", [])]
        if set(locator) not in keys or any(not isinstance(value, (str, int, float)) or key not in values or values[key] != value
                                            for key, value in locator.items()):
            raise ValueError(f"{id}: locator must match a non-null primary or unique key in values")
        for key, value in values.items():
            if value is None and not fields[key]["nullable"]:
                raise ValueError(f"{id}: {entity}.{key} cannot be null")
        return {"id": id, "entity": entity, "lifecycle": "SEED",
            "locator": {key: stored_value(fields[key], value) for key, value in locator.items()},
            "fields": {key: stored_value(fields[key], value) for key, value in values.items()}}

    def validate(self):
        rows = list(self.document["rows"].values())
        missing = self.missing_sources()
        if missing:
            raise ValueError(f"Root SEED IDs missing from insertion IR: {sorted(missing)}")
        assertions = [self.assertion(row) for row in rows]
        seen = set()
        for item in assertions:
            key = (item["entity"], json.dumps(item["locator"], sort_keys=True))
            if key in seen:
                raise ValueError(f"{item['id']}: consolidate duplicate startup row locators")
            seen.add(key)
        for rid, review in self.document["requirement_reviews"].items():
            if set(review["rows"]) - self.document["rows"].keys():
                raise ValueError(f"{rid}: review references removed IR rows")
        return assertions

    def tools(self, *, allow_source_classification=False):
        def tool(name, description, properties, handler):
            return AgentTool(name, description, {"type": "object", "properties": properties,
                "required": list(properties), "additionalProperties": False}, handler)
        tools = [
            tool("read_insert_rows", "Read rows by canonical table, IR ID or source data ID. Use the returned row IDs in reviews. "
                 "With both selectors empty, list available row IDs and unique locators.",
                {"entities": STRINGS, "ids": STRINGS}, self.select),
            tool("upsert_insert_row", "Create or fully replace one evidence-backed IR row.", ROW["properties"], self.upsert),
            tool("remove_insert_row", "Remove a superseded IR row and record the reason.", {"id": STRING, "reason": STRING}, self.remove),
        ]
        if allow_source_classification:
            tools.append(tool("classify_data_source", "Record why an unlabelled source describes CREATED or DERIVED data that must not be preloaded.",
                              {"id": STRING, "lifecycle": {"type": "string", "enum": ["CREATED", "DERIVED"]},
                               "reason": STRING}, self.classify_source))
        return tools
