"""UI Framework Builder: Phase 1 of frontend design.

Constructs the global UI framework by incrementally analyzing requirements
and building up pages and UI elements with proper hierarchy.
"""

from copy import deepcopy
import json

from infrastructure.stages.backend.primitive_links import fields
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.ui_primitives import (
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


# Phase 1 Prompt: UI Framework Construction
FRAMEWORK_ANALYSIS_PROMPT = """Design the UI structure needed to carry out the requirement's scenarios.
Give users an entry to each required page or dialog and include the controls and feedback
states needed to complete actions and see their results. Use screenshots for the visual
hierarchy, layout, navigation, labels and component choices. Use the requirement and API
responses to decide which behavior and data-backed fields the UI exposes. Example values
in screenshots are visual reference and belong outside static component props.
Read requirement_description and the ordered Given/When/Then in scenarios. Include
search/filter controls, pagination, form actions, status and error states when required.

Inspect existing_pages, relevant_pages and dependency_ui before introducing a route or
control. For related business pages that share navigation, plan a shared shell and reuse
its menu, header or sidebar. If the scenario describes only business operations, use the
reference navigation to recover the shell and the entry to each supported page. Give a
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
    {"id":"UI-LOGIN-ROOT","type":"page","component":{"library":"html","name":"main"}},
    {"id":"UI-LOGIN-USERNAME","type":"input","parent":"UI-LOGIN-ROOT",
     "component":{"library":"arco","name":"Input"},"prop":{"label":"Username"},"mode":["user_write"]}
  ],
  "reuse_pages": ["PAGE-HOME"],
  "reuse_elements": ["UI-HEADER-SIGNOUT"]
}

Omit empty collections. Reuse lists contain only existing pages and individual elements
used by this requirement. The compiler automatically associates new elements and the roots
of new or reused pages with the requirement. A route starts with / and its root is a page
element without a parent. Other elements use the ID of an existing or newly proposed parent.
Use Arco components or HTML where they cover the control. Omit mode for structure, use
user_read for displayed data and user_write for user input. Use both for an editable display.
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

            self._analyze_requirement(context, rid)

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

        # 1. Global summary: all existing pages (compact)
        existing_pages = [
            {
                "id": pid,
                "name": page["name"],
                "route": page["route"],
                "requirements": page.get("requirements", [])
            }
            for pid, page in self.framework["pages"].items()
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
        related = set(self.tree.leaf_dependencies.get(rid, []))
        for owner, api_ids in self.backend.get("requirements", {}).items():
            if owner != rid and (own_apis.intersection(api_ids) or any(
                    symbols & fields(self.backend["apis"].get(aid, {})) for aid in api_ids)):
                related.add(owner)
        dependency_ui = {}
        for dep_rid in sorted(related):
            if dep_rid in self.framework["requirements"]:
                for elem_id in self.framework["requirements"][dep_rid]:
                    if elem_id in self.framework["elements"]:
                        dependency_ui[elem_id] = self.framework["elements"][elem_id]

        return {
            "existing_pages": existing_pages,
            "relevant_pages": relevant_pages,
            "dependency_ui": dependency_ui,
            "related_requirements": {owner: self.tree.design_source(owner) for owner in sorted(related)}
        }

    def _analyze_requirement(self, context, rid):
        """Use LLM to analyze requirement and generate UI proposal."""

        api_responses = {aid: {"signature": api.get("signature"), "response": api.get("response")}
                         for aid in self.backend.get("requirements", {}).get(rid, [])
                         if (api := self.backend.get("apis", {}).get(aid)) is not None}

        # Prepare UI reference images if available
        attachments = attach_images(self.compressed_images, requirement_image_records(self.tree, rid)) if self.compressed_images else []
        payload = {**self.tree.design_source(rid),
                   "api_responses": api_responses, **context, "_images": attachments}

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
        fields = {"reuse_pages", "new_pages", "new_elements", "reuse_elements", "requirement_elements", "update_elements"}
        if unknown := proposal.keys() - fields:
            raise ValueError(f"Unknown UI proposal fields: {sorted(unknown)}")
        for key in fields:
            if not isinstance(proposal.get(key, []), list):
                raise ValueError(f"{key} must be an array")
        for key in ("reuse_pages", "reuse_elements", "requirement_elements"):
            if not all(isinstance(value, str) and value.strip() for value in proposal.get(key, [])):
                raise ValueError(f"{key} must contain element or page IDs")

        for update in proposal.get("update_elements", []):
            if (not isinstance(update, dict) or not isinstance(update.get("id"), str)
                    or update["id"] not in self.framework["elements"]):
                raise ValueError("update_elements must reference existing element IDs")
            if update.keys() - {"id", "prop", "component", "mode"}:
                raise ValueError("Element updates may change only prop, component and mode")
            for key in ("prop", "component"):
                if key in update and not isinstance(update[key], dict):
                    raise ValueError(f"{key} must be an object")
            validate_ui_element({**self.framework["elements"][update["id"]], **update})

        pages = self.framework["pages"]
        elements = self.framework["elements"]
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
                else:
                    if item["type"] != "page" and "parent" not in item:
                        raise ValueError(f"Element {identity} missing required field: parent")
                    validate_ui_element({"parent": None, "mode": [], **item})

        if unknown := set(proposal.get("reuse_pages", [])) - pages.keys():
            raise ValueError(f"reuse_pages references unknown page IDs: {sorted(unknown)}")

    def _candidate(self, proposal, rid):
        """Apply only this requirement's changes to a copy of the accepted framework."""
        pages = deepcopy(self.framework["pages"])
        elements = dict(self.framework["elements"])
        for update in proposal.get("update_elements", []):
            elements[update["id"]] = {**elements[update["id"]], **update}
        for page in proposal.get("new_pages", []):
            pages[page["id"]] = {key: page[key] for key in ("id", "name", "route", "root")}
            pages[page["id"]]["requirements"] = [rid]
        for page_id in proposal.get("reuse_pages", []):
            if rid not in pages[page_id]["requirements"]:
                pages[page_id]["requirements"].append(rid)
        for elem in proposal.get("new_elements", []):
            elements[elem["id"]] = {
                "id": elem["id"], "type": elem["type"], "parent": elem.get("parent"),
                "mode": elem.get("mode", []), "component": elem.get("component", {}),
                "prop": elem.get("prop", {}), "data": [], "created_by": rid,
            }

        assigned = [page["root"] for page in pages.values() if rid in page["requirements"]]
        assigned.extend(element["id"] for element in proposal.get("new_elements", []))
        for element_id in [*proposal.get("reuse_elements", []), *proposal.get("requirement_elements", [])]:
            if element_id not in elements and element_id in pages:
                element_id = pages[element_id]["root"]
            assigned.append(element_id)
        return {"pages": pages, "elements": elements,
                "requirements": {**self.framework["requirements"], rid: list(dict.fromkeys(assigned))}}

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
