"""Rank accepted UI evidence without changing the scope of host validation."""
from itertools import zip_longest
import re

from infrastructure.stages.backend.primitive_links import effects


def terms(text):
    text = text.casefold()
    tokens = set(re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text))
    for word in list(tokens):
        if word[0] >= "\u3400":
            tokens.update(word[i:i+2] for i in range(len(word)-1))
    return tokens


def page_matches(pages, query, dependencies=()):
    text = query.casefold()
    words = terms(text)
    dependencies = set(dependencies)
    ranked = []
    for pid, page in pages.items():
        route, name = page["route"].casefold(), page["name"].casefold()
        exact = pid.casefold() in text or (route != "/" and route in text)
        label = bool(name and name in text)
        dependency = bool(dependencies.intersection(page.get("requirements", [])))
        overlap = terms(name + " " + route) & words
        if exact or label or dependency or overlap:
            ranked.append(((not exact, not label, not dependency, -len(overlap), pid), pid))
    return [pid for _, pid in sorted(ranked)]


def fair_ids(groups, limit):
    result = {}
    for row in zip_longest(*groups):
        for value in row:
            if value is not None:
                result[value] = None
                if len(result) == limit:
                    return list(result)
    return list(result)


def related_ui(framework, backend, schema, rid, source, dependencies, pages, shared):
    text = str(source).casefold()
    elements = framework["elements"]
    common = set(schema.get("request_session_read", []))
    apis = backend.get("apis", {})

    def business(owner):
        useful, symbols = set(), set()
        for aid in backend.get("requirements", {}).get(owner, []):
            read, write = effects(apis.get(aid, {}))
            if write or read - common or not read:
                useful.add(aid)
                symbols.update((read - common) | write)
        return useful, symbols

    own, symbols = business(rid)
    tables = {symbol.partition(".")[0] for symbol in symbols}
    page_owners = {owner for pid in pages for owner in framework["pages"][pid].get("requirements", [])}
    def mentioned(eid):
        prop = elements[eid].get("prop", {})
        return any(value and value != "/" and str(value).casefold() in text
                   for value in (eid, prop.get("target_route"), prop.get("label")))

    ranked, reasons, groups = [], {}, {}
    for owner, ids in framework["requirements"].items():
        if owner == rid:
            continue
        aids, other = business(owner)
        local = [eid for eid in ids if eid not in shared and eid in elements]
        hits = {eid for eid in local if mentioned(eid)}
        matches = {"element": bool(hits), "dependency": owner in dependencies,
                   "page": owner in page_owners, "api": bool(own & aids),
                   "field": bool(symbols & other),
                   "entity": any(symbol.partition(".")[0] in tables for symbol in other)}
        if any(matches.values()):
            ranked.append((tuple(not match for match in matches.values()), owner))
            reasons[owner] = [reason for reason, match in matches.items() if match]
            groups[owner] = sorted(local, key=lambda eid: eid not in hits)
    owners = [owner for _, owner in sorted(ranked)]
    selected = owners[:6]
    ids = fair_ids([groups[owner] for owner in selected], 48)
    # Include parent chains even when a highly ranked child came from a large page.
    included = set(ids)
    for eid in list(ids):
        parent = elements[eid].get("parent")
        while parent in elements and parent not in shared and parent not in included:
            ids.append(parent)
            included.add(parent)
            parent = elements[parent].get("parent")
    omitted = sorted({eid for owner in selected for eid in groups[owner]} - included)
    return selected, ids, {"candidate_count": len(owners), "matches": {k: reasons[k] for k in selected},
                           "omitted_owners": owners[6:], "omitted_elements": omitted}
