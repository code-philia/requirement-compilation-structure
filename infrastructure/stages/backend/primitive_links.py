"""Rebuildable links over requirement-owned primitives and their consumers."""

from copy import deepcopy
import json
import re

from infrastructure.shared.agent import AgentTool
from infrastructure.stages.database.obligations.records import check_symbols


CONTRACT_FIELDS = {"request", "response", "input", "output", "precondition", "postcondition", "authorization"}
UPDATE_PROPERTIES = {
    key: {"type": "object", "description": f'{label} JSON Schema, e.g. {{"type":"object","properties":{{}}}}.'}
    for key, label in (("request", "API request"), ("response", "API response"),
                       ("input", "DB input"), ("output", "DB output"))
}
UPDATE_PROPERTIES.update({
    "precondition": {"type": "string", "description": "Required state, e.g. signed-in user."},
    "postcondition": {"type": "string", "description": "Guaranteed effect, e.g. order saved."},
    "authorization": {"type": "object", "description": "API policy, e.g. kind=matrix, resource=order, action=read."},
    "data_obligation": {"type": "object", "description": "Full read/write lists, e.g. read=[order.id], write=[]."},
    **{key: {"type": "array", "items": {"type": "string"},
             "description": f"All {key} in the target requirement, e.g. [{example}]."}
       for key, example in (("callers", "api-list"), ("callees", "db-list"))},
})
EDITABLE_FIELDS = UPDATE_PROPERTIES.keys()
RECALL_LIMIT = 16  # Per primitive type, in both search results and injected context.
REFERENCE_USES = ("reuse", "preserve_invariant", "extend")
POLICY_TABLES = {"user_session", "user_role", "role_permission"}
LINK_INSTRUCTION = """Required entries identify an existing API ID, route or direct reference.
Confirmed entries identify contracts accepted by an earlier design step. Check these contracts
before redeclaring a route or changing behavior.
Use supplied records first. After three consecutive lookups, begin declaring, reusing
or completing records before further searches. Identify critical fields whose prior readers or writers can
constrain the new behavior. search_backend_primitives returns the existing primitive records
directly, including all currently declared contract fields. For a login that reads a password
hash, search for existing writers with write=["user.password_hash"]. To list primitives under a
known requirement, pass its requirement_id alone. To retrieve one known primitive, pass its
primitive_id and its actual owner if known. For a route, use only its HTTP method and path in query.
A single call searches APIs and DB Access records, ranked separately, unless kind restricts
the search. Use include_implementation=true when existing source evidence is needed. For any
follow-up action, copy the returned target object as arguments. target.requirement_id names
the owner of the result. Only external results need confirm_backend_reference to record a real dependency.
If the requirement adds effects to an existing action, search separately by action or exact route,
even when the new fields have no overlap. For example, extend the existing registration contract
and its DB effects if registration must create a passenger. Preserve the route and existing
consumers. Use update_related_primitive for a source-backed correction where available, then
reuse the updated API in the declaration if it delivers the current requirement's effects.
Keep each API's data obligation aligned with its DB Access primitives.
Use usage=reuse for an API only if this requirement must call it. Use preserve_invariant
when another API merely constrains behavior. Search hits are candidates. Preserve failure and cancellation behavior.
"""


ROUTE_RULES = """
Browser navigation and JSON requests use distinct routes in this SPA. Keep GET /
for the HTML document and GET /api/health for the host. Use /api/... for new
JSON endpoints, including any session or home data needed when the browser opens /.
A page URL in a scenario is not a request for a JSON API at the same path.
"""


def check_host_route(signature):
    """Reject collisions with endpoints owned by the application scaffold."""
    method, path = signature.strip().split(maxsplit=1)
    path = path.partition("?")[0].rstrip("/").lower() or "/"
    if method in {"GET", "HEAD"} and path in {"/", "/api/health"}:
        raise ValueError(f"{signature} conflicts with the host route. {ROUTE_RULES.strip()}")


def effects(primitive):
    obligation = primitive.get("data_obligation", primitive.get("obligation", primitive))
    return set(obligation.get("read", [])), set(obligation.get("write", []))


def fields(primitive):
    read, write = effects(primitive)
    return read | write


def identity(primitive):
    return {key: primitive[key] for key in ("id", "type", "signature") if key in primitive}


def requirement_apis(design, diagnostics=None):
    """Resolve owned APIs and explicit reuse against the named owner, including older designs."""
    owned = {
        rid: dict.fromkeys(p["id"] for p in entry.get("primitives", []) if p.get("type") == "api" and p.get("id"))
        for rid, entry in design.get("requirements", {}).items()
        if entry.get("status") in {"COMPLETE", "PARTIAL"}
    }
    result = {}
    for rid, local in owned.items():
        ids = dict(local)
        for ref in design["requirements"][rid].get("primitive_references", []):
            if ref.get("type") != "api" or ref.get("usage") != "reuse":
                continue
            owner, aid = ref["requirement_id"], ref["primitive_id"]
            if aid in owned.get(owner, {}):
                ids[aid] = None
            elif diagnostics is not None:
                diagnostics.append({"type": "missing_reused_api", "requirement": rid, "owner": owner, "api": aid})
        result[rid] = list(ids)
    return result


def implementation_primitives(design, rid):
    """Resolve explicit reuse for HTTP tests, implementation and review without editing owners."""
    entries = design["requirements"]
    entry = entries.get(rid, {})
    if entry.get("status") not in {"COMPLETE", "PARTIAL"}:
        return []
    records = {p["id"]: p for p in entry.get("primitives", [])}
    for ref in entry.get("primitive_references", []):
        if ref.get("usage") != "reuse":
            continue
        owner = entries.get(ref["requirement_id"], {})
        if owner.get("status") not in {"COMPLETE", "PARTIAL"}:
            continue
        external = {p["id"]: p for p in owner.get("primitives", [])}
        target = external.get(ref["primitive_id"])
        if not target or target["type"] != ref.get("type"):
            continue
        local = records.setdefault(target["id"], target)
        for key in local.get("callees", []):
            if key in external:
                records.setdefault(key, external[key])
    return list(records.values())


def reference_local_contracts(related, primitives, collection):
    """Point only identical contracts at the local copy. Keep each owner's usage and reason."""
    def key(primitive, contract):
        # JSON equality distinguishes boolean and numeric literals in wire schemas.
        return json.dumps([identity(primitive), contract], sort_keys=True, ensure_ascii=False)

    local = {key(p, {k: v for k, v in p.items() if k in EDITABLE_FIELDS}): index
             for index, p in enumerate(primitives)}

    def reference(row):
        if not row.get("id") or not row.get("contract") or "contract_ref" in row:
            return row
        index = local.get(key(row, row["contract"]))
        if index is None:
            return row
        return {**{k: v for k, v in row.items() if k != "contract"},
                "contract_ref": f"{collection}[{index}]"}

    result = dict(related)
    for group in ("required", "confirmed"):
        if group in result:
            result[group] = [reference(row) for row in result[group]]
    return result


def route(primitive):
    if primitive.get("type") == "api":
        parts = primitive.get("signature", "").split(maxsplit=1)
        if len(parts) == 2:
            method, path = parts
            path = re.sub(r"(?<=/)(?::\w+|\{\w+\})(?=/|$)", "{}", path.rstrip("/") or "/")
            return f"{method.upper()} {path}"
    return ""


def same_primitive(left, right):
    if left.get("type") != right.get("type"):
        return False
    if left.get("id") == right.get("id"):
        return True
    return (left.get("type") == "api" and bool(left.get("signature"))
            and left["signature"].split() == right.get("signature", "").split())


class PrimitiveLinks:
    """Keep source records authoritative; never create a separate global primitive."""

    def __init__(self, design, tree, schema, *, source_lookup=None):
        self.design = design
        self.tree = tree
        self.source_lookup = source_lookup
        self.schema = schema
        session_fields = set(schema.get("request_session_read", []))
        policy_tables = POLICY_TABLES | {field.split(".", 1)[0] for field in session_fields}
        self.shared_reads = session_fields | {
            f"{table}.{field}" for table, entity in schema.get("entities", {}).items()
            if table in policy_tables for field in entity["fields"]
        }

    def records(self):
        return [{"requirement_id": rid, "primitive": primitive}
                for rid, entry in self.design.get("requirements", {}).items()
                for primitive in entry.get("primitives", [])]

    def iter_recall_records(self):
        for rid, entry in self.design.get("requirements", {}).items():
            if entry.get("status") in {None, "PRIMITIVES_DECLARED", "COMPLETE", "PARTIAL"}:
                for primitive in entry.get("primitives", []):
                    yield {"requirement_id": rid, "primitive": primitive}

    def recall_records(self):
        return list(self.iter_recall_records())

    def _business_effects(self, primitive):
        read, write = effects(primitive)
        # Keep policy reads on the tables the operation is actually changing.
        written_tables = {field.split(".", 1)[0] for field in write}
        return {field for field in read if field not in self.shared_reads
                or field.split(".", 1)[0] in written_tables}, write

    def candidate_apis(self, rid, obligation):
        """Small single-leaf reuse index when the batch catalog is absent."""
        wanted = set(obligation.get("read", [])) | set(obligation.get("write", []))
        candidates = {}
        for row in self.iter_recall_records():
            api = row["primitive"]
            if api["type"] != "api" or row["requirement_id"] == rid:
                continue
            read, write = self._business_effects(api)
            if overlap := len(wanted & (read | write)):
                candidates.setdefault(api["id"], (overlap, row["requirement_id"], api["signature"]))
        ranked = sorted(candidates, key=lambda key: -candidates[key][0])
        return {key: candidates[key][1:] for key in ranked[:RECALL_LIMIT]}

    def references(self, rid):
        return deepcopy(self.design.get("requirements", {}).get(rid, {}).get("primitive_references", []))

    def confirm(self, references, rid, requirement_id, primitive_id, usage, reason):
        primitive = self.locate(requirement_id, primitive_id)
        if usage not in REFERENCE_USES:
            raise ValueError(f"Unsupported usage {usage!r}. Choose {', '.join(REFERENCE_USES)}.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("Supply a nonempty reason linking the reference to the source requirement.")
        if requirement_id == rid:
            return None
        reference = {"requirement_id": requirement_id, "primitive_id": primitive_id,
                     "type": primitive["type"], "usage": usage, "reason": reason.strip()}
        for index, previous in enumerate(references):
            if (previous["requirement_id"], previous["primitive_id"]) == (requirement_id, primitive_id):
                if previous["usage"] == "reuse" and usage == "extend":
                    return previous
                references[index] = reference
                return reference
        if sum(ref["type"] == primitive["type"] for ref in references) >= RECALL_LIMIT:
            raise ValueError(f"At most {RECALL_LIMIT} confirmed {primitive['type']} references are allowed")
        references.append(reference)
        return reference

    def related(self, rid, primitives=()):
        records = self.recall_records()
        own = list(primitives) or [row["primitive"] for row in records if row["requirement_id"] == rid]
        own_ids = {p["id"] for p in own}
        own_api_ids = {p["id"] for p in own if p["type"] == "api"}
        own_routes = {route(p) for p in own} - {""}
        direct = {target for p in own for key in ("callers", "callees")
                  for target in p.get(key, [])} - own_ids
        confirmed = {(ref["requirement_id"], ref["primitive_id"]): ref for ref in self.references(rid)}
        ranked = []
        for row in records:
            owner, primitive = row["requirement_id"], row["primitive"]
            if owner == rid:
                continue
            pid = primitive["id"]
            reference = confirmed.get((owner, pid))
            if reference:
                reason = reference["reason"]
            elif pid in direct:
                reason = "direct_reference"
            elif primitive["type"] != "api":
                continue
            elif pid in own_api_ids:
                reason = "same_api_id"
            elif route(primitive) in own_routes:
                reason = "same_route"
            else:
                continue
            priority = (reference is None, pid not in direct, "response" not in primitive, owner, pid)
            ranked.append((priority, {**row, "reason": reason, "usage": reference["usage"] if reference else None}))

        selected, seen = [], set()
        counts = dict.fromkeys(("api", "db_access"), 0)
        for _, row in sorted(ranked, key=lambda item: item[0]):
            primitive = row["primitive"]
            kind = primitive["type"]
            key = (kind, primitive["id"], route(primitive) or primitive["signature"])
            if key in seen or counts[kind] >= RECALL_LIMIT:
                continue
            seen.add(key)
            counts[kind] += 1
            selected.append(row)
        return selected

    def context(self, rid, primitives=(), *, related=None, include_instruction=True):
        related = self.related(rid, primitives) if related is None else related
        context = {"required": [], "confirmed": []}
        if include_instruction:
            context["instruction"] = LINK_INSTRUCTION
        for row in related:
            primitive = row["primitive"]
            entry = {"requirement_id": row["requirement_id"], **identity(primitive), "reason": row["reason"],
                     "contract": {key: value for key, value in primitive.items() if key in EDITABLE_FIELDS}}
            if row["usage"]:
                context["confirmed"].append({**entry, "usage": row["usage"]})
            else:
                context["required"].append(entry)
        context["changes"] = [
            {key: change[key] for key in ("requirement_id", "primitive_id", "fields")}
            for change in self.design.get("changes", []) if rid in change["affected_requirements"]
        ][-RECALL_LIMIT:]
        return context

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

    def locate(self, requirement_id, primitive_id):
        owners = []
        for row in self.iter_recall_records():
            if row["primitive"]["id"] == primitive_id:
                if row["requirement_id"] == requirement_id:
                    return row["primitive"]
                owners.append(row["requirement_id"])
        hint = f" Existing owners: {', '.join(sorted(set(owners))[:8])}." if owners else ""
        raise ValueError(f"Unknown primitive {requirement_id}/{primitive_id}.{hint} Use search_backend_primitives.")

    def tools(self, rid, *, allow_updates=True, references=None):
        def search(query="", obligation_fields=(), read=(), write=(), kind=None, offset=0,
                   requirement_id=None, include_implementation=False, primitive_id=None):
            query = " ".join(query.split())
            requirement_id = (requirement_id or "").strip()
            primitive_id = (primitive_id or "").strip()
            exact_route = ""
            # Models sometimes append a description after the method and path.
            if kind != "db_access" and (route_prefix := re.fullmatch(r"([A-Za-z]+ /\S*)(?: .+)?", query)):
                exact_route = route({"type": "api", "signature": route_prefix[1]})
            query = query.casefold()
            read, write, symbols = set(read), set(write), set(obligation_fields)
            has_search_terms = bool(query or read or write or symbols)
            if not (requirement_id or primitive_id or has_search_terms):
                raise ValueError('Provide a requirement_id to list an owner, a primitive_id for exact lookup, '
                                 'a query such as "GET /api/auth/session", or nonempty read, write, or obligation_fields.')
            list_owner = bool(requirement_id) and not (primitive_id or has_search_terms)
            if offset < 0:
                raise ValueError("offset must be nonnegative")
            if read or write or symbols:
                check_symbols([{"read": sorted(read | symbols), "write": sorted(write)}], self.schema)
            terms = re.findall(r"[^\W_]+", query)
            dependencies = set(self.tree.leaf_dependencies.get(rid, []))
            hits = []
            for row in self.iter_recall_records():
                primitive = row["primitive"]
                if kind is not None and primitive["type"] != kind:
                    continue
                if requirement_id and row["requirement_id"] != requirement_id:
                    continue
                if primitive_id and primitive["id"] != primitive_id:
                    continue
                names = [primitive[key].casefold() for key in ("id", "signature")]
                if exact_route and exact_route != route(primitive):
                    continue
                exact = bool(primitive_id or exact_route or (query and query in names))
                candidate_read, candidate_write = self._business_effects(primitive)
                matched_read, matched_write = read & candidate_read, write & candidate_write
                matched_fields = symbols & (candidate_read | candidate_write)
                matches = matched_read | matched_write | matched_fields
                names_text = " ".join(names)
                contract_text = " ".join(str(primitive.get(key, "")) for key in ("precondition", "postcondition")).casefold()
                name_match = bool(terms) and all(term in names_text for term in terms)
                action_match = bool(terms) and all(term in names_text or term in contract_text for term in terms)
                if not (list_owner or exact or action_match or matches):
                    continue
                coverage = len(matches) / max(1, len(candidate_read | candidate_write))
                score = (exact, name_match, len(matched_read) + len(matched_write), len(matches),
                         action_match, coverage, row["requirement_id"] != rid,
                         row["requirement_id"] in dependencies, "response" in primitive)
                hit = {"requirement_id": row["requirement_id"], **identity(primitive),
                       "matched_read": sorted(matched_read), "matched_write": sorted(matched_write),
                       "matched_fields": sorted(matched_fields)}
                hits.append((score, hit, primitive))
            hits.sort(key=lambda item: (item[1]["requirement_id"], item[1]["id"]))
            hits.sort(key=lambda item: item[0], reverse=True)
            grouped = {"api": {}, "db_access": {}}
            for _, hit, primitive in hits:
                grouped[hit["type"]].setdefault((hit["id"], route(hit) or hit["signature"]), (hit, primitive))
            page_end = offset + RECALL_LIMIT
            page = [item for group in grouped.values() for item in list(group.values())[offset:page_end]]
            results = []
            for hit, primitive in page:
                owner = hit["requirement_id"]
                hit = {key: value for key, value in hit.items() if key.startswith("matched_") and value}
                hit.update(target={"requirement_id": owner, "primitive_id": primitive["id"]},
                           scope="local" if owner == rid else "external",
                           primitive=deepcopy(primitive))
                if include_implementation:
                    hit["implementation"] = (self.source_lookup(primitive) if self.source_lookup
                                             else {"status": "NOT_LOCATED", "excerpts": []})
                results.append(hit)
            page_info = {"next_offset": page_end} if any(len(group) > page_end for group in grouped.values()) else {}
            return {"primitives": results, **page_info}

        def confirm(requirement_id, primitive_id, usage, reason):
            reference = self.confirm(references, rid, requirement_id, primitive_id, usage, reason)
            if reference is None:
                return {"status": "local", "message": "This primitive belongs to the current requirement. "
                        "Its declaration is already available, so no external reference was recorded."}
            return {"status": "confirmed", "reference": reference}

        def update(requirement_id, primitive_id, changes, reason):
            if not isinstance(changes, dict):
                raise ValueError("changes must be an object of editable fields")
            if unsupported := changes.keys() - EDITABLE_FIELDS:
                raise ValueError(f"Cannot update {sorted(unsupported)}. Use only {sorted(EDITABLE_FIELDS)}")
            if not reason.strip() or not changes:
                raise ValueError("Supply a source-backed reason and only contract, obligation or caller/callee changes")
            primitive = self.locate(requirement_id, primitive_id)
            candidate = {**primitive, **deepcopy(changes)}
            if "data_obligation" in candidate:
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
            if references is not None and requirement_id != rid:
                self.confirm(references, rid, requirement_id, primitive_id, "extend", reason)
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

        identity_params = {
            "requirement_id": {"type": "string", "description": "Owner from the result's target.requirement_id."},
            "primitive_id": {"type": "string", "description": "ID from the result's target.primitive_id."},
        }
        tools = [AgentTool("search_backend_primitives",
                          "Find and read existing API and DB Access records in one call. Provide an owner "
                          "requirement_id, an exact primitive_id, a query, or nonempty obligation fields. "
                          "A requirement_id alone lists that owner's records. Returns up to 16 ranked "
                          "matches per type with their primitive record, matching fields, target owner and ID, "
                          "and scope (local or external). next_offset advances each type's page and is omitted "
                          "when there are no further results.",
                          {"type": "object", "properties": {
                              "query": {"type": "string", "description": 'Action keywords, a primitive ID, or HTTP method and path, e.g. "GET /api/auth/session".'},
                              "primitive_id": {"type": "string", "description": "Exact primitive ID. Add requirement_id to select its owner."},
                              **{key: {"type": "array", "items": {"type": "string"}, "description": description}
                                 for key, description in (
                                     ("obligation_fields", "Qualified table.field names matched in either direction."),
                                     ("read", "Qualified table.field names the existing candidate reads."),
                                     ("write", "Qualified table.field names the existing candidate writes."))},
                              "kind": {"type": "string", "enum": ["api", "db_access"], "description": "Optional type filter. Omit to search both."},
                              "offset": {"type": "integer", "minimum": 0, "description": "next_offset from a previous search."},
                              "requirement_id": {"type": "string", "description": "Exact owner ID. Pass alone to list its records or combine with search criteria to filter by owner."},
                              "include_implementation": {"type": "boolean", "description": "Also return located source excerpts, if available."},
                          }, "additionalProperties": False}, search)]
        if references is not None:
            tools.append(AgentTool("confirm_backend_reference", "Record an external dependency using the returned target fields. "
                          "Returns the confirmed reference. Local hits already belong to this requirement.",
                          {"type": "object", "properties": {**identity_params,
                           "usage": {"type": "string", "enum": list(REFERENCE_USES)}, "reason": {"type": "string"}},
                           "required": [*identity_params, "usage", "reason"], "additionalProperties": False}, confirm))
        if allow_updates:
            tools.append(AgentTool("update_related_primitive", "Propagate changed fields to matching primitives. "
                          "Omit unchanged fields. ID, type and signature are immutable.",
                          {"type": "object", "properties": {**identity_params,
                           "changes": {"type": "object", "properties": UPDATE_PROPERTIES, "minProperties": 1,
                                       "additionalProperties": False, "description": "Replace each supplied field in full."},
                           "reason": {"type": "string", "description": "Source evidence, e.g. step S1 needs order status."}},
                           "required": [*identity_params, "changes", "reason"], "additionalProperties": False}, update))
        return tools
