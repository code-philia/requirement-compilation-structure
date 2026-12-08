"""Normalize published pages, states and recipes as evidence, never executable fixtures."""

import hashlib
import json

from infrastructure.stages.requirements.images import input_file, requirement_nodes

UI_EVIDENCE_INSTRUCTIONS = '''
ui_evidence supplies the source page/menu/state graph, contracts, recipes and capture
associations. Keep one page for multiple states, not a route for each screenshot.
For each page using source captures add source_page=canonical source page ID and
source_states={STATE_ID:{elements:[ELEMENT_ID],reason:"mapping to real controls/state"}}.
Map the current requirement's cited states, preserving earlier accepted mappings.
Use the source route unless explicit requirement evidence requires another; record an
alternative in route_decision={requirements:[REQ_ID],reason:"source conflict resolution"}.
State visibility belongs to declared frontend variables and actual component state.
Recipes describe observed user actions and popup/row identity, not executable code or
production business records. Do not replay original IDs, copy observed table values,
or inherit unrelated menus/features. Missing/uncollected states remain coverage gaps;
never remove a required feature because its screenshot was not collected. Source
framework/library detections describe the old application; generate React/Arco.
Source-library DOM roles and CSS classes are observed hints. Preserve names and roles
explicitly required by business prose/scenarios, while translating observed controls
into equivalent accessible Arco interactions. Do not require private Element Plus DOM.
'''


def compile_ui_evidence(raw, input_dir):
    result = {"enabled": False, "pages": {}, "states": {}, "links": [], "menu": [],
        "capture_states": {}, "source_hashes": {}, "diagnostics": []}
    def read(relative):
        p = input_file(input_dir, relative)
        data = p.read_bytes()
        result["source_hashes"][relative] = hashlib.sha256(data).hexdigest()
        return json.loads(data.decode("utf-8-sig"))
    if not (input_dir / "reference/ui/pages.json").is_file():
        return result
    pages = read("reference/ui/pages.json")
    index = read("reference/ui/index.json")
    result.update(enabled=True, menu=pages.get("menu", []), origin=pages.get("origin"))
    nodes = {n["id"] for n in requirement_nodes(raw)}
    for page in pages["pages"]:
        pid = page["id"]
        if pid in result["pages"]:
            raise ValueError(f"Duplicate UI source page {pid}")
        result["pages"][pid] = {key:page.get(key) for key in ("id","title","route","menu_path","status","reason")}
        result["pages"][pid]["states"] = []
        for state in page.get("states", []):
            sid = state["id"]
            if sid in result["states"]:
                raise ValueError(f"Duplicate UI source state {sid}")
            result["pages"][pid]["states"].append(sid)
            item = {**state, "page":pid, "captures":[], "observed_only":True}
            for folder in ("states", "recipes"):
                relative = f"reference/ui/{folder}/{sid}.json"
                if (input_dir / relative).is_file():
                    value = read(relative)
                    if value.get("state") != sid:
                        raise ValueError(f"UI {folder} file has wrong state: {sid}")
                    if folder == "states":
                        if value.get("page") != pid:
                            raise ValueError(f"UI state/page mismatch: {sid}")
                        item["contract"] = value.get("contract", {})
                        item["depends_on"] = value.get("depends_on", [])
                    else:
                        item["recipe"] = value
            result["states"][sid] = item
    for capture in index["captures"]:
        sid, cid = capture["state_id"], capture["id"]
        if sid not in result["states"]:
            raise ValueError(f"UI capture has an undeclared page state: {cid}/{sid}")
        result["capture_states"][cid] = sid
        result["states"][sid]["captures"].append(cid)
    for sid, state in result["states"].items():
        if state.get("parent") and state["parent"] not in result["states"]:
            result["diagnostics"].append({"code":"UI_PARENT_OUTSIDE_PUBLISHED_SCOPE","state":sid,"parent":state["parent"]})
        if not state.get("collected") or not state["captures"]:
            result["diagnostics"].append({"code":"UI_STATE_COVERAGE_GAP","state":sid})
    for link in index["node_links"]:
        if link["node_id"] not in nodes or link["capture_id"] not in result["capture_states"]:
            raise ValueError("UI link refers to an unknown requirement/capture")
        result["links"].append(link)
    path = "reference/ui/design-system.json"
    if (input_dir / path).is_file():
        observed = read(path)
        result["source_design_system"] = {**observed,"observed_only":True}
    return result
