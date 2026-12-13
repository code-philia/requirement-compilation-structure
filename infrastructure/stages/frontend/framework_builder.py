"""UI Framework Builder: Phase 1 of frontend design.

Constructs the global UI framework by incrementally analyzing requirements
and building up pages and UI elements with proper hierarchy.
"""

from copy import deepcopy
from difflib import get_close_matches
import json

from infrastructure.stages.obligations import UI_RULES
from infrastructure.stages.backend.primitive_links import fields
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.ui_primitives import (
    APP_SHELL_ROOT,
    layout_elements,
    page_candidates,
    validate_ui_framework,
    validate_ui_element,
    validate_page,
    build_element_tree
)
from infrastructure.shared.agent.design_repairs import MAX_DESIGN_REPAIRS, proposal_feedback
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
from infrastructure.stages.requirements.images import read_compressed, attach_images, requirement_image_records
from infrastructure.utils.files import save_json

from .screenshot_guidance import SCREENSHOT_GUIDANCE, shared_layout_image_records


# Phase 1 Prompt: UI Framework Construction
FRAMEWORK_ANALYSIS_PROMPT = UI_RULES + """Design the UI structure needed to carry out the requirement's scenarios.
Give users an entry to each required page or dialog and include the controls and feedback
states needed to complete actions and see their results. Read requirement_description
and the ordered Given/When/Then in scenarios. Use API responses to decide which
data-backed fields the UI exposes. Include search/filter controls, pagination, form
actions, status and error states when required.
""" + SCREENSHOT_GUIDANCE + """
Express the observed hierarchy through the existing page roots, parent links, components
and static props. Give required controls stable element IDs. Group visual details that
do not need independent behavior or data as props on their enclosing component.

Inspect existing_pages, relevant_pages and dependency_ui before introducing a route or
control. Use shared_layout as the authoritative reference for application chrome.
When the current source supports a persistent app header or sidebar for the first time,
declare the evidenced regions in new_elements with parent UI-APP-SHELL. The compiler
creates that root on demand and resolves its screenshot evidence. Each direct child
needs a top-level slot. Example new_elements entry follows.
{"id":"UI-PRIMARY-NAV","type":"nav","parent":"UI-APP-SHELL","slot":"primary_navigation",
 "component":{"library":"html","name":"nav"}}
Put nesting and placement in the existing element tree and props. Start with evidenced
chrome and extend the same regions later by ID.
Use primary_navigation for the persistent main menu whether it sits above or beside
the page. Use a separate slot only for a distinct shared region.
Use new_pages[].use_app_shell=true to use it, or list exact existing page IDs in
layout_pages when later evidence supports attaching an earlier page. Authentication,
embedded documents and other independent pages omit the flag. Page roots stay separate.
Page-local tabs, filters and menus are ordinary children of the page; keep only the
app-wide version of app chrome. An existing shared slot must be reused or updated by
its supplied ID. Add new navigation items beneath the accepted region ID. When a
source-backed menu destination has no accepted page yet, keep its local pathname in
prop.target_route for later binding. Give a
home or workbench its source-backed links or shortcuts. Keep routes and navigation
consistent with the source. Keep static labels and component
props in prop, and leave data bindings and event behavior for later design phases.

Use related_requirements when extending existing UI. Preserve their controls and behavior.
To incrementally change an existing element, include update_elements entries with id and
only changed prop, component or mode fields. Keep its identity and hierarchy.

Return a JSON object:
{
  "new_pages": [{"id":"PAGE-LOGIN","name":"Login","route":"/login","root":"UI-LOGIN-ROOT"}],
  "new_elements": [
    {"id":"UI-LOGIN-USERNAME","type":"input","parent":"UI-LOGIN-ROOT",
     "component":{"library":"arco","name":"Input"},"prop":{"label":"Username"},"mode":["user_write"]}
  ],
  "reuse_pages": ["PAGE-HOME"],
  "reuse_elements": ["UI-HEADER-SIGNOUT"]
}

Omit empty collections. Reuse lists contain only existing pages and individual elements
used by this requirement. The compiler automatically associates new elements and the roots
of new or reused pages with the requirement. A route starts with / and its root is a page
element without a parent. The compiler creates a default HTML main for new_pages[].root.
Declare that ID in new_elements only if the root needs custom props or a component.
Other elements use the ID of an existing or newly proposed parent.
Use Arco components or HTML where they cover the control. Omit mode for structure, use
user_read for displayed data and user_write for user input. Use both for an editable display.
Return exactly one JSON object with only the documented proposal fields and no trailing text.
For a repair, submit a complete proposal for the current requirement using this same format.
"""


class UIFrameworkBuilder:
    """Builds UI framework incrementally by analyzing requirements."""

    def __init__(self, requirements, schema, backend, arc_dir=None, model=None, console=None):
        """Initialize the builder.

        Args:
            requirements: Parsed requirements.json
            schema: Database schema (db_schema.json)
            backend: Backend endpoints (backend_endpoints.json)
            arc_dir: Arc directory for loading compressed images
            model: Text model for LLM calls
            console: Console for logging
        """
        self.requirements = requirements
        self.schema = schema
        self.backend = backend
        self.arc_dir = arc_dir
        self.tree = RequirementTree(requirements)
        self.model = model or TextModel(json_mode=True)
        self.console = console

        # Load compressed images for UI references
        self.compressed_images = read_compressed(arc_dir) if arc_dir else {}

        # Core data structure
        self.framework = {
            "pages": {},        # {page_id: PAGE}
            "elements": {},     # {element_id: UI_ELEMENT}
            "requirements": {},  # {req_id: [element_ids]}
            "proposal_failures": {}
        }

        # Simple index for retrieval
        self.page_texts = {}  # {page_id: searchable_text}

    def build(self, arc_dir):
        """Build UI framework for all leaf requirements.

        Returns:
            Complete UI framework dict
        """
        if self.console:
            self.console.show("UI Framework Builder | Phase 1: Framework Construction",
                            f"Processing {len(self.tree.leaves)} leaf requirements")

        for idx, rid in enumerate(self.tree.leaves, 1):
            requirement = self.tree.requirements[rid]

            if self.console:
                self.console.show(f"Framework Builder | {idx}/{len(self.tree.leaves)} | {rid}",
                                f"Analyzing: {requirement['name']}")

            # Retrieve relevant UI context
            context = self._retrieve_context(requirement, rid)

            try:
                self._analyze_requirement(context, rid)
            except Exception as error:
                self.framework["proposal_failures"][rid] = {"type": "ui_proposal_rejected",
                    "requirement_id": rid, "diagnostics": [str(error)]}

            # Save intermediate result
            if arc_dir and idx % 10 == 0:
                save_json(arc_dir / "ui_framework_intermediate.json", self.framework)

        # Final validation
        validation = validate_ui_framework(self.framework, self.tree.requirements)

        if self.console:
            self.console.show("UI Framework Builder | Complete",
                            f"Built {validation['stats']['pages']} pages, "
                            f"{validation['stats']['elements']} elements")
            if not validation["valid"]:
                self.console.show("UI Framework Builder | Validation Errors",
                                json.dumps(validation["errors"], indent=2))

        self.framework["validation"] = validation
        return self.framework

    def _retrieve_context(self, requirement, rid):
        """Retrieve relevant UI context for this requirement."""

        source = self.tree.design_source(rid)
        dependencies = self.tree.leaf_dependencies.get(rid, set())
        candidates = page_candidates(self.framework["pages"], source, dependencies)
        existing_pages = [
            {
                "id": pid,
                "name": page["name"],
                "route": page["route"],
                "root": page["root"],
                **({"layout": page["layout"]} if "layout" in page else {}),
            }
            for pid, page in candidates.items()
        ]

        # 2. Semantic search for relevant pages
        relevant_pages = {}
        if self.framework["pages"]:
            # Handle description field (can be dict or string)
            description = requirement.get("description", "")
            desc_text = description.get("text", "") if isinstance(description, dict) else str(description)
            query = requirement["name"] + " " + desc_text
            similar_page_ids = self._search_similar_pages(query, top_k=3)

            for page_id in similar_page_ids:
                page = self.framework["pages"][page_id]
                relevant_pages[page_id] = {
                    **page,
                    "element_tree": build_element_tree(self.framework, page["root"])
                }

        # Recall all data-related requirements in addition to explicit dependencies.
        own_apis = set(self.backend.get("requirements", {}).get(rid, []))
        symbols = set().union(*(fields(self.backend["apis"][aid]) for aid in own_apis if aid in self.backend["apis"]))
        related = set(dependencies)
        for owner, api_ids in self.backend.get("requirements", {}).items():
            if owner != rid and (own_apis.intersection(api_ids) or any(
                    symbols & fields(self.backend["apis"].get(aid, {})) for aid in api_ids)):
                related.add(owner)
        page_owners = dict.fromkeys(owner for page in candidates.values() for owner in page.get("requirements", []))
        selected = [owner for owner in dict.fromkeys([*page_owners, *sorted(related)])
                    if owner in related and owner in self.framework["requirements"]][:6]
        dependency_ids = list(dict.fromkeys(eid for owner in selected
                                           for eid in self.framework["requirements"][owner]))[:48]
        shared = layout_elements(self.framework)
        # Keep insertion order for the root and major regions, then favor task-specific IDs.
        query = str(source).casefold()
        shared_ids = sorted(shared, key=lambda eid: (
            eid != APP_SHELL_ROOT and shared[eid].get("parent") != APP_SHELL_ROOT,
            not any(str(value).casefold() in query for value in (
                eid, shared[eid].get("prop", {}).get("label"),
                shared[eid].get("prop", {}).get("target_route")) if value),
        ))[:48]

        return {
            "existing_pages": existing_pages,
            "relevant_pages": relevant_pages,
            "dependency_ui": {eid: self.framework["elements"][eid] for eid in dependency_ids if eid not in shared},
            "related_requirements": {owner: self.tree.requirements[owner]["name"] for owner in selected},
            "shared_layout": {"root": APP_SHELL_ROOT, "accepted": bool(shared),
                              "elements": [self._shared_element(shared[eid]) for eid in shared_ids]},
        }

    @staticmethod
    def _shared_element(element):
        return {**{key: element[key] for key in ("id", "type", "parent", "slot") if key in element},
                **{key: element["prop"][key] for key in ("label", "placement", "target_route")
                   if key in element["prop"]}}

    def _analyze_requirement(self, context, rid):
        """Use LLM to analyze requirement and generate UI proposal."""

        api_responses = {aid: {"signature": api.get("signature"), "response": api.get("response")}
                         for aid in self.backend.get("requirements", {}).get(rid, [])
                         if (api := self.backend.get("apis", {}).get(aid)) is not None}

        # Prepare UI reference images if available
        records = requirement_image_records(self.tree, rid)
        attachments = attach_images(self.compressed_images, records)
        shared_images = attach_images(self.compressed_images, shared_layout_image_records(
            self.tree, self.framework.get("app_shell", {}), records))
        if shared_images:
            context = {**context, "shared_layout": {
                **context["shared_layout"],
                "layout_only_images": [image["reference"] for image in shared_images],
            }}
        payload = {**self.tree.design_source(rid),
                   "api_responses": api_responses, **context,
                   "_images": [*attachments, *shared_images]}

        feedback = {}
        for attempt in range(MAX_DESIGN_REPAIRS + 1):
            response = None
            try:
                response = self.model.generate_json(FRAMEWORK_ANALYSIS_PROMPT, {**payload, **feedback})
                proposal = json.loads(response) if isinstance(response, str) else response
                self._validate_proposal(proposal)
                candidate = self._candidate(proposal, rid)
                errors = validate_ui_framework(candidate, self.tree.requirements)["errors"]
                if not errors:
                    self.framework.update(candidate)
                    self._update_index(proposal)
                    return
            except ModelRequestError as error:
                if not error.retryable:
                    raise
                errors = [{"type": "model_request", "error": str(error)}]
            except (ValueError, IncompleteModelStreamError) as error:
                if isinstance(error, json.JSONDecodeError) and response is None:
                    response = error.doc
                errors = [{"type": "invalid_ui_proposal", "error": str(error)}]
                if isinstance(error, json.JSONDecodeError):
                    errors[0]["instruction"] = (
                        "Return one complete JSON object using only documented fields. End the response at the closing brace."
                    )

            if self.console:
                self.console.show(f"Framework Builder | {rid} | Proposal rejected",
                                  f"Repair rounds used: {attempt}/{MAX_DESIGN_REPAIRS}\n"
                                  + json.dumps(errors, ensure_ascii=False))
            if attempt < MAX_DESIGN_REPAIRS:
                feedback = proposal_feedback(attempt + 1, errors, response,
                    target={"artifact": "ui_framework_proposal", "requirement_id": rid},
                    response_contract="Return the complete local proposal for this requirement, with all required "
                                      "new_pages, new_elements and reuse associations. update_elements applies "
                                      "only to already accepted element IDs. Re-include any required elements "
                                      "introduced by the rejected proposal in new_elements.")
        self.framework["proposal_failures"][rid] = {"type": "ui_proposal_rejected",
            "requirement_id": rid, "repair_attempts": MAX_DESIGN_REPAIRS, "diagnostics": errors}

    def _validate_proposal(self, proposal):
        """Validate LLM proposal structure."""
        if not isinstance(proposal, dict):
            raise ValueError("UI proposal must be an object")
        arrays = {"reuse_pages", "new_pages", "new_elements", "reuse_elements", "requirement_elements",
                  "update_elements", "layout_pages"}
        if unknown := proposal.keys() - arrays - {"app_shell"}:
            raise ValueError(f"Unknown UI proposal fields: {sorted(unknown)}")
        for key in arrays:
            if not isinstance(proposal.get(key, []), list):
                raise ValueError(f"{key} must be an array")
        for key in ("reuse_pages", "reuse_elements", "requirement_elements", "layout_pages"):
            if not all(isinstance(value, str) and value.strip() for value in proposal.get(key, [])):
                raise ValueError(f"{key} must contain element or page IDs")

        for update in proposal.get("update_elements", []):
            if not isinstance(update, dict) or not isinstance(update.get("id"), str):
                raise ValueError("update_elements entries need an accepted element ID")
            self._check_references("update_elements", [update["id"]], self.framework["elements"])
            if update.keys() - {"id", "prop", "component", "mode"}:
                raise ValueError("Element updates may change only prop, component and mode")
            for key in ("prop", "component"):
                if key in update and not isinstance(update[key], dict):
                    raise ValueError(f"{key} must be an object")
            validate_ui_element({**self.framework["elements"][update["id"]], **update})

        pages = self.framework["pages"]
        elements = self.framework["elements"]
        if "app_shell" in proposal and proposal["app_shell"] != {}:
            raise ValueError(f"Omit app_shell. The compiler creates {APP_SHELL_ROOT} from its first shared regions.")
        for key, accepted, required, validate in (
            ("new_pages", pages, ("id", "name", "route", "root"), validate_page),
            ("new_elements", elements, ("id", "type"), None),
        ):
            seen = set()
            for item in proposal.get(key, []):
                if not isinstance(item, dict):
                    raise ValueError(f"{key} must contain objects")
                for field in required:
                    if not isinstance(item.get(field), str) or not item[field].strip():
                        raise ValueError(f"{key} entry {item.get('id', 'unknown')}: missing or invalid {field}")
                identity = item["id"]
                if identity in seen or identity in accepted:
                    raise ValueError(f"{key}: ID {identity} is already declared; use a reuse or update entry")
                seen.add(identity)
                if validate:
                    validate(item)
                    if item["root"] == APP_SHELL_ROOT:
                        raise ValueError(f"{identity} needs a separate page root. Use use_app_shell to attach the layout.")
                    if "use_app_shell" in item and not isinstance(item["use_app_shell"], bool):
                        raise ValueError(f"{identity}: use_app_shell must be a boolean")
                    if "layout" in item:
                        raise ValueError(f"{identity}: use use_app_shell; the host binds the layout ID")
                else:
                    if identity == APP_SHELL_ROOT:
                        raise ValueError(f"{identity} is created by the compiler. Declare only its shared regions.")
                    if item["type"] != "page" and "parent" not in item:
                        raise ValueError(f"Element {identity} missing required field: parent")
                    props = item.get("prop")
                    if item.get("parent") == APP_SHELL_ROOT and isinstance(props, dict) and "slot" in props:
                        # Normalize this common placement mistake before validating the element.
                        if "slot" in item and item["slot"] != props["slot"]:
                            raise ValueError(f"Element {identity} has conflicting slot values. Use only a top-level slot.")
                        item["prop"] = dict(props)
                        item["slot"] = item["prop"].pop("slot")
                    validate_ui_element({"parent": None, "mode": [], **item})

        self._check_references("reuse_pages", proposal.get("reuse_pages", []), pages)
        if reused := proposal.get("reuse_elements"):
            self._check_references("reuse_elements", reused, elements.keys() | pages.keys())
        self._check_references("layout_pages", proposal.get("layout_pages", []), pages)

    @staticmethod
    def _check_references(field, requested, available):
        unknown = sorted({eid for eid in requested if eid not in available})
        if unknown:
            hints = {eid: get_close_matches(eid, available, n=3, cutoff=0.55) for eid in unknown}
            raise ValueError(f"{field} references unknown accepted IDs. Possible matches: {hints}. "
                             "Use a match only if it represents the intended component or page.")

    def _candidate(self, proposal, rid):
        """Apply only this requirement's changes to a copy of the accepted framework."""
        pages = deepcopy(self.framework["pages"])
        elements = dict(self.framework["elements"])
        shell = self.framework.get("app_shell")
        new_elements = proposal.get("new_elements", [])
        introduces_layout = any(elem.get("parent") == APP_SHELL_ROOT for elem in new_elements)
        if not shell and (introduces_layout or "app_shell" in proposal):
            shell = {"root": APP_SHELL_ROOT, "requirement_id": rid}
            elements[APP_SHELL_ROOT] = {"id": APP_SHELL_ROOT, "type": "layout", "parent": None,
                                        "mode": [], "component": {}, "prop": {}, "data": [], "created_by": rid}
        for update in proposal.get("update_elements", []):
            eid = update["id"]
            previous = elements[eid]
            elements[eid] = {**previous, **update}
            if "prop" in update:
                elements[eid]["prop"] = {**previous.get("prop", {}), **update["prop"]}
        for page in proposal.get("new_pages", []):
            pages[page["id"]] = {key: page[key] for key in ("id", "name", "route", "root")}
            pages[page["id"]]["requirements"] = [rid]
            if page.get("use_app_shell"):
                pages[page["id"]]["layout"] = APP_SHELL_ROOT
        for page_id in proposal.get("layout_pages", []):
            pages[page_id]["layout"] = APP_SHELL_ROOT
        for page_id in proposal.get("reuse_pages", []):
            if rid not in pages[page_id]["requirements"]:
                pages[page_id]["requirements"].append(rid)
        for elem in new_elements:
            elements[elem["id"]] = {
                "id": elem["id"], "type": elem["type"], "parent": elem.get("parent"),
                "mode": elem.get("mode", []), "component": elem.get("component", {}),
                "prop": elem.get("prop", {}), "data": [], "created_by": rid,
                **({"slot": elem["slot"]} if "slot" in elem else {}),
            }
        for page in proposal.get("new_pages", []):
            root = page["root"]
            if root not in elements:
                elements[root] = {"id": root, "type": "page", "parent": None, "mode": [],
                                  "component": {"library": "html", "name": "main"},
                                  "prop": {}, "data": [], "created_by": rid}

        assigned = [page["root"] for page in pages.values() if rid in page["requirements"]]
        assigned.extend(element["id"] for element in new_elements)
        for element_id in [*proposal.get("reuse_elements", []), *proposal.get("requirement_elements", [])]:
            if element_id not in elements and element_id in pages:
                element_id = pages[element_id]["root"]
            assigned.append(element_id)
        candidate = {"pages": pages, "elements": elements, **({"app_shell": shell} if shell else {})}
        shared = layout_elements(candidate)
        updated_shared = [update["id"] for update in proposal.get("update_elements", [])
                          if update["id"] in shared and elements[update["id"]] != self.framework["elements"][update["id"]]]
        assigned.extend(updated_shared)
        created_shared = [eid for eid in shared if eid not in self.framework["elements"]]
        if created_shared or updated_shared:
            candidate["app_shell"] = {**shell, "edits": {**shell.get("edits", {}),
                                      rid: list(dict.fromkeys([*created_shared, *updated_shared]))}}
        candidate["requirements"] = {**self.framework["requirements"], rid: list(dict.fromkeys(assigned))}
        return candidate

    def _update_index(self, proposal):
        """Update search index with new pages."""
        for page in proposal.get("new_pages", []):
            page_id = page["id"]
            # Build searchable text
            search_text = page["name"] + " " + page["route"]
            self.page_texts[page_id] = search_text

    def _search_similar_pages(self, query, top_k=3):
        """Simple text-based similarity search for pages.

        Returns:
            List of page IDs sorted by relevance
        """
        if not self.page_texts:
            return []

        # Simple scoring: count matching words
        query_words = set(query.lower().split())
        scores = []

        for page_id, page_text in self.page_texts.items():
            page_words = set(page_text.lower().split())
            overlap = len(query_words & page_words)
            if overlap > 0:
                scores.append((page_id, overlap))

        scores.sort(key=lambda x: x[1], reverse=True)
        return [page_id for page_id, score in scores[:top_k]]
