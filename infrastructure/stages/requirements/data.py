"""Preserve validation data lifecycles and bind canonical fields without guessing."""

import json
import hashlib
import uuid

from infrastructure.utils.files import read_artifact, save_json

DATA_INSTRUCTIONS = '''
validation_data is the canonical external data contract. SEED records exist before
scenario execution; CREATED records MUST be created by the associated When/API calls;
DERIVED records MUST result from business processing. Never preload CREATED/DERIVED
records or replace them with screenshot rows. Given prerequisites may use separate,
scenario-local fixtures, without stealing the identities/unique keys of CREATED data.
Capture created IDs from real responses or scoped unique-key queries. Use source record
IDs as symbolic references, not invented persisted business keys. Compare expected fields
after the relevant action, including exact decimal strings. An unbound source field or
entity requires semantic resolution against ER, requirement prose and actual DDL.
Preserve source evidence and document the resolution; do not reject label differences
or silently omit records. Seed SQL is implemented after table creation SQL.
Persisted field values have one shared meaning across requirements. Preserve exact
source codes and literals (including their language) in seed data, isolated Given
fixtures, API writes, selectors and filters. Do not silently translate a stored status
or category in one API while another API persists the source literal. Human-readable
English descriptions are not new storage codes. Fixture identifiers may be separate,
but fixture business values must obey the same source-backed field contract.
'''


def source_data_records(raw, *, root_only=False):
    """Give structured and prose data evidence stable IDs without interpreting values."""
    records = []
    seen = set()

    def visit(node):
        data = node.get("data")
        if isinstance(data, dict):
            data = {key: value for key, value in data.items() if key != "requires"}
        entries = data if isinstance(data, list) else [data] if data else []
        for index, item in enumerate(entries):
            if item is None or item == "":
                continue
            record = dict(item) if isinstance(item, dict) else {"evidence": item}
            if not any(key in record for key in ("id", "entity", "lifecycle", "properties", "evidence")):
                record = {"evidence": record}
            digest = hashlib.sha256(f"{node['id']}:{index}".encode()).hexdigest()[:16]
            rid = record.setdefault("id", f"DATA-SOURCE-{digest}")
            if "lifecycle" not in record:
                record["lifecycle_inferred"] = True
            lifecycle = record.setdefault("lifecycle", "SEED")
            if not isinstance(rid, str) or not rid.strip() or rid in seen or lifecycle not in ("SEED", "CREATED", "DERIVED"):
                raise ValueError(f"{node['id']}: invalid or duplicate data record {rid!r}")
            seen.add(rid)
            record.setdefault("entity", "")
            properties = record.get("properties", {})
            if not isinstance(properties, dict):
                record["evidence"] = {"properties": properties, "additional": record.get("evidence")}
                properties = {}
            record["properties"] = properties
            if node is not raw:
                owners = record.get("requirements") or []
                owners = [owners] if isinstance(owners, str) else owners
                record["requirements"] = list(dict.fromkeys([*owners, node["id"]]))
            records.append(record)
        if not root_only:
            for child in node.get("children", []):
                visit(child)

    visit(raw)
    return records


def compile_data(raw, schema, insert_rows=(), dispositions=None):
    records, diagnostics = {}, []
    entities = schema["entities"]
    dispositions = dispositions or {}
    rows = source_data_records(raw)
    by_source = {}
    for row in insert_rows:
        for ref in row["source_refs"]:
            by_source.setdefault(ref, []).append({key: row[key] for key in ("id", "entity", "values", "locator")})
    for row in rows:
        if disposition := dispositions.get(row["id"]):
            row = {**row, "lifecycle": disposition["lifecycle"], "lifecycle_rationale": disposition["reason"]}
        rid, entity, lifecycle = row["id"], row["entity"], row["lifecycle"]
        if rid in records or lifecycle not in {"SEED", "CREATED", "DERIVED"}:
            raise ValueError(f"Invalid/duplicate validation record {rid}")
        record = {**row, "fields": {}, "references": {}, "issues": [], "locator": {}}
        if entity == "test account":
            record.update(status="identity_bootstrap", identity_strategy="trusted_username_and_role_bindings")
            records[rid] = record
            continue
        if lifecycle == "SEED" and rid in by_source:
            mapped = by_source[rid]
            primary = next((item for item in mapped if item["id"] == rid), None)
            same_table = [item for item in mapped if item["entity"] == entity]
            primary = primary or (same_table[0] if len(same_table) == 1 else mapped[0] if len(mapped) == 1 else None)
            record.update(status="bound", identity_strategy="reviewed_insert_ir", insertion_rows=mapped)
            if primary:
                record.update(entity=primary["entity"], fields=primary["values"], locator=primary["locator"])
            records[rid] = record
            continue
        if lifecycle in ("CREATED", "DERIVED") and not entity and "evidence" in row:
            record.update(status="semantic_source", identity_strategy="capture_response_or_scoped_locator")
            records[rid] = record
            continue
        if entity not in entities:
            record["issues"].append(f"Unknown canonical entity: {entity}")
        else:
            fields = entities[entity]["fields"]
            for key, value in row.get("properties", {}).items():
                if key not in fields:
                    record["issues"].append(f"Unbound property: {key}")
                elif isinstance(value, dict) and "$ref" in value:
                    if not fields[key].get("references"):
                        record["issues"].append(f"{key}: record reference requires a schema FK")
                    record["references"][key] = value["$ref"]
                else:
                    if value is None and not fields[key]["nullable"]:
                        record["issues"].append(f"Required field cannot be null: {key}")
                    record["fields"][key] = value
            primary = [key for key, value in fields.items() if value["primary_key"]]
            if len(primary) != 1:
                record["issues"].append("Data binding requires one primary key")
            else:
                key = primary[0]
                if lifecycle == "SEED" and key not in record["fields"]:
                    if fields[key]["type"] in {"uuid", "string"}:
                        record["fields"][key] = str(uuid.uuid5(uuid.NAMESPACE_URL, "arc-validation:" + rid))
                    else:
                        record["issues"].append(f"SEED needs explicit primary key {key}")
                for name, definition in fields.items():
                    if definition.get("unique") and name in record["fields"] and record["fields"][name] is not None:
                        record["locator"] = {name: record["fields"][name]}
                        break
                if key in record["fields"]:
                    record["locator"] = {key: record["fields"][key]}
            if lifecycle == "SEED":
                for key, field in fields.items():
                    if not field["nullable"] and key not in record["fields"] and key not in record["references"]:
                        record["issues"].append(f"Required SEED field missing: {key}")
        record["status"] = "unresolved" if record["issues"] else "bound"
        record["identity_strategy"] = "seed_primary_key" if lifecycle == "SEED" else "capture_response_or_scoped_locator"
        if record["issues"]:
            diagnostics.append({"record": rid, "lifecycle": lifecycle, "issues": record["issues"]})
        records[rid] = record
    for rid, record in records.items():
        for key, target in record["references"].items():
            if target not in records:
                raise ValueError(f"{rid}.{key}: unknown data reference {target}")
            reference = schema["entities"][record["entity"]]["fields"][key].get("references")
            target_entity = reference.split(".")[0] if reference else None
            if target_entity != records[target]["entity"] and not (target_entity == "users" and records[target]["entity"] == "test account"):
                record["issues"].append(f"{key}: resolve reference entity from source evidence")
                record["status"] = "unresolved"
            if record["lifecycle"] == "SEED" and records[target]["lifecycle"] != "SEED":
                raise ValueError(f"SEED {rid} cannot reference a later-created record")
    requirements = {}
    def visit(node):
        refs = node.get("data", {}).get("requires", []) if isinstance(node.get("data"), dict) else []
        if not set(refs) <= set(records):
            raise ValueError(f"{node['id']}: unknown data.requires")
        requirements[node["id"]] = list(dict.fromkeys([*refs,*[key for key,row in records.items()
            if node['id'] in row.get('requirements',[])]]))
        for child in node.get("children", []) or []:
            visit(child)
    visit(raw)
    fingerprint = lambda value: hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return {"records": records, "requirements": requirements, "diagnostics": diagnostics,
        "source_sha256":fingerprint(raw),"schema_sha256":fingerprint(schema["entities"]),
        "insertion_sha256": fingerprint({"rows": list(insert_rows), "source_dispositions": dispositions})}


def data_context(catalog, rid):
    selected = set(catalog.get("requirements", {}).get(rid, []))
    pending = list(selected)
    while pending:
        for target in catalog["records"][pending.pop()]["references"].values():
            if target not in selected:
                selected.add(target); pending.append(target)
    records = {}
    for key in sorted(selected):
        row = dict(catalog["records"][key])
        if row["entity"] == "test account":
            # Text contexts carry account names/roles, not duplicate credentials.
            row["properties"] = {k:v for k,v in row["properties"].items() if k != "password"}
        records[key] = row
    return {"records": records, "lifecycle_contract": DATA_INSTRUCTIONS}


def load_data(arc_dir):
    path = arc_dir / "data_bindings.json"
    raw = read_artifact(arc_dir,'requirements.json')
    ir_path = arc_dir / "db_insert_ir.json"
    ir = read_artifact(arc_dir, ir_path.name) if ir_path.is_file() else {}
    current = compile_data(raw, read_artifact(arc_dir, "db_schema.json"), ir.get("rows", {}).values(),
                           ir.get("source_dispositions"))
    if path.is_file():
        existing = read_artifact(arc_dir,path.name)
        if all(existing.get(k)==current[k] for k in ("source_sha256", "schema_sha256", "insertion_sha256")):
            return existing
    save_json(path,current)
    return current
