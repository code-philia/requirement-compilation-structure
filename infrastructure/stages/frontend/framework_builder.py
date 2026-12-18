"""UI Framework Builder: Phase 1 of frontend design.

Constructs the global UI framework by incrementally analyzing requirements
and building up pages and UI elements with proper hierarchy.
"""

from copy import copy, deepcopy
from difflib import get_close_matches
import json

from infrastructure.stages.obligations import UI_RULES
from .responsibilities import SCOPE_RULE, assign_rules, rule_context
from .arco import STATIC_PROPS, invalid_static_props
from .recall import page_matches, related_ui
from infrastructure.stages.requirements.batches import compact_source, design_proposals, request_proposals
from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.ui_primitives import (
    APP_SHELL_ROOT, ROOT_TYPES, ROOT_RULE,
    layout_elements,
    page_candidates,
    validate_ui_framework,
    validate_ui_element,
    validate_page,
    build_element_tree
)
from infrastructure.shared.agent.final_design import repair_design
from infrastructure.shared.agent.design_repairs import MAX_DESIGN_REPAIRS, proposal_feedback
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from infrastructure.shared.models.text import ModelRequestError, TextModel
from infrastructure.stages.requirements.images import read_compressed, attach_images, requirement_image_records
from infrastructure.utils.files import save_json
from infrastructure.debug import get_debug_session, set_debug_call_context

from .screenshot_guidance import SCREENSHOT_GUIDANCE, shared_layout_image_records


# Phase 1 Prompt: UI Framework Construction
FRAMEWORK_ANALYSIS_PROMPT = UI_RULES + ROOT_RULE + SCOPE_RULE + "\n" + """Design the UI structure needed to carry out the complete source-backed behavior.
Before proposing elements, trace requirement_description, every ordered Given/When/Then,
applicable incoming/outgoing shared rules and relevant screenshot states. Give users a
reachable entry to each required page or dialog. Include the controls, data displays,
empty/loading/success/error states and actions needed to perform each behavior and see
its result. Include search/filter controls, pagination, form actions, feedback and
alternate paths when supported by the source. Use requests in api_contracts to align
input fields, required markers and validation. Check response fields and description-only
actions too. For reused pages explicitly reuse the controls needed here:
the page root alone does not assign its children to this requirement.
""" + SCREENSHOT_GUIDANCE + """
Express the observed hierarchy through the existing page roots, parent links, components
and static props. Give required controls stable element IDs. Group visual details that
do not need independent behavior or data as props on their enclosing component.

Inspect existing_pages, relevant_pages and dependency_ui before introducing a route or
control. An element shown in a relevant page tree is omitted from dependency_ui.
Recall lists are partial. Reuse a matching accepted ID. Do not invent IDs for omitted items.
Use shared_layout as the authoritative reference for application chrome.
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
Preserve each field's source label in prop.label separately from placeholders, required
markers and validation text. For icon-only actions preserve the accessible name in
prop.accessibleName when evidenced, without inventing visible text.

existing_rules contains previously assigned incoming and outgoing rules.
feature_owners lists only leaf IDs and names. When the description explicitly applies a
shared rule to other features, add application_rules entries of the form
{"quote":"exact clause from requirement_description text","owners":["other leaf ID"]}.
Include every affected business owner supported by that clause. Do not assign ordinary
local behavior, dependencies or mere navigation destinations. Omit this field otherwise.
Use related_requirements when extending existing UI. Preserve their controls and behavior.
To incrementally change an existing element, include update_elements entries with id and
only changed prop, component or mode fields. Keep its identity and hierarchy.

Return a JSON object:
{
  "new_pages": [{"id":"PAGE-LOGIN","name":"Login","route":"/login","root":"UI-LOGIN-ROOT"}],
  "new_elements": [
    {"id":"UI-LOGIN-USERNAME","type":"input","parent":"UI-LOGIN-ROOT",
     "component":{"library":"html","name":"input"},"prop":{"label":"Username","role":"textbox","inputType":"text"},"mode":["user_write"]}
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
For each explicit role, map the named item to its actual element and record the
expected role in prop.role (an output contract, not an instruction to add redundant
ARIA). Preserve prop.accessibleName when the name is specified. Capture meaningful
visual details in static props. Choose native HTML, custom React, or an available
library component according to the role, behavior and screenshot. Reuse an accepted
control only if it satisfies that contract. Omit mode for structure, use
user_read for displayed data and user_write for user input. Use both for an editable display.
Use one JSON object per leaf with only the documented proposal fields and no trailing text.
Check that each action has a reachable source control and each required value has a
place to appear. Represent row actions, dialog openers and exits, and links between
views even when only the resulting state is pictured. For a repair, submit a complete
proposal for this requirement using the same format.
Static Arco prop choices (omit unneeded props): """ + json.dumps(STATIC_PROPS, separators=(",", ":"))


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


    def build(self, arc_dir, *, batch_size=1, final_checks=True):
        """Build UI framework for all leaf requirements.

        Returns:
            Complete UI framework dict
        """
        if self.console:
            self.console.show("UI Framework Builder | Phase 1: Framework Construction",
                            f"Processing {len(self.tree.leaves)} leaf requirements")

        for idx, (rid, proposed) in enumerate(design_proposals(self.tree, batch_size, self._batch), 1):
            set_debug_call_context(stage="design_frontend", step="ui_structure", requirement_ids=(rid,))
            requirement = self.tree.requirements[rid]

            if self.console:
                self.console.show(f"Framework Builder | {idx}/{len(self.tree.leaves)} | {rid}",
                                f"Analyzing: {requirement['name']}")

            try:
                if not self._accept_batched(proposed, rid):
                    self._analyze_requirement(self._retrieve_context(rid), rid)
            except Exception as error:
                self.framework["proposal_failures"][rid] = {"type": "ui_proposal_rejected",
                    "requirement_id": rid, "diagnostics": [str(error)]}

            # Save intermediate result
            if arc_dir:
                save_json(arc_dir / "ui_framework_intermediate.json", self.framework)
                debug = get_debug_session()
                if debug:
                    debug.checkpoint(f"[design_frontend] UI structure {rid}",
                                     stage="design_frontend", requirement_id=rid,
                                     phase="ui_structure")

        if not final_checks:
            return self.framework
        self.framework = repair_design(
            self.framework, self.tree.leaves, self._issues, self._repair,
            limit=MAX_DESIGN_REPAIRS, console=self.console, label="UI framework")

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

    def _issues(self, framework):
        issues = {rid: [failure] for rid, failure in framework["proposal_failures"].items()}
        for rid in self.tree.leaves:
            if not framework["requirements"].get(rid) and rid not in issues:
                issues[rid] = [{"type": "missing_ui_assignment"}]
        validation = validate_ui_framework(framework, self.tree.requirements)
        for issue in validation["errors"] + validation["warnings"]:
            element = framework["elements"].get(issue.get("element_id"), {})
            page = framework["pages"].get(issue.get("page_id"), {})
            owner = issue.get("requirement_id") or element.get("created_by") or next(iter(page.get("requirements", [])), None)
            issues.setdefault(owner, []).append(issue)
        return issues

    def _repair(self, framework, rid, issues, feedback):
        set_debug_call_context(stage="design_frontend", step="ui_structure_repair", requirement_ids=(rid,))
        builder = copy(self)
        builder.framework = framework
        context = builder._retrieve_context(rid)
        context.update(previous_issues=issues, correction=feedback,
                       retain_elements=framework["requirements"].get(rid, []),
                       instruction="Reuse assigned elements. Preserve existing behavior. Resolve navigation "
                                   "only with source-backed routes. Do not invent pages to silence warnings.")
        response = self.model.generate_json(FRAMEWORK_ANALYSIS_PROMPT, builder._payload(context, rid))
        proposal = builder._parse_proposal(response)
        update = builder._candidate(proposal, rid)
        if not update["requirements"][rid]:
            raise ValueError("Associate the requirement with its existing or new UI elements")
        if not set(context["retain_elements"]).issubset(update["requirements"][rid]):
            raise ValueError("Retain all previously assigned UI elements")
        for item in proposal.get("update_elements", []):
            eid = item["id"]
            old = framework["elements"][eid]
            new = update["elements"][eid]
            if set(old.get("mode", [])) - set(new.get("mode", [])):
                raise ValueError(f"Preserve accepted interaction modes for {eid}")
            if any(eid in ids for owner, ids in framework["requirements"].items() if owner != rid):
                if old["component"] != new["component"] or any(
                        new["prop"].get(k) != v for k, v in old["prop"].items()):
                    raise ValueError(f"Reuse shared element {eid} without replacing its existing properties")
        failures = dict(framework["proposal_failures"])
        failures.pop(rid, None)
        return {**framework, **update, "proposal_failures": failures}

    def _retrieve_context(self, rid):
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

        hits = page_matches(self.framework["pages"], str(source), dependencies)
        relevant_pages = {pid: {**self.framework["pages"][pid],
                                "element_tree": build_element_tree(self.framework, self.framework["pages"][pid]["root"])}
                          for pid in hits[:3]}
        shared = layout_elements(self.framework)
        selected, dependency_ids, recall = related_ui(
            self.framework, self.backend, self.schema, rid, source, dependencies, hits[:3], shared)
        recall["omitted_pages"] = hits[3:]
        # A full element definition is sent once, even if the element also belongs to a recalled page.
        outlined = set()

        def collect(node):
            if node:
                outlined.add(node["id"])
                for child in node["children"]:
                    collect(child)

        for page in relevant_pages.values():
            collect(page["element_tree"])
        recall["omitted_elements"] = sorted(set(recall["omitted_elements"]) - outlined)
        # Keep the root and major regions, then favor task-specific IDs.
        query = str(source).casefold()
        shared_ids = sorted(shared, key=lambda eid: (
            eid != APP_SHELL_ROOT and shared[eid].get("parent") != APP_SHELL_ROOT,
            not any(str(value).casefold() in query for value in (
                eid, shared[eid].get("prop", {}).get("label"),
                shared[eid].get("prop", {}).get("target_route")) if value),
        ))[:48]
        recall["omitted_shared_elements"] = sorted(shared.keys() - set(shared_ids))

        return {
            "existing_pages": existing_pages,
            "recall": recall,
            "relevant_pages": relevant_pages,
            "dependency_ui": {eid: self.framework["elements"][eid] for eid in dependency_ids if eid not in outlined},
            "related_requirements": {owner: self.tree.requirements[owner]["name"] for owner in selected},
            "shared_layout": {"root": APP_SHELL_ROOT, "accepted": bool(shared),
                              "elements": [self._shared_element(shared[eid]) for eid in shared_ids]},
        }

    @staticmethod
    def _shared_element(element):
        return {**{key: element[key] for key in ("id", "type", "parent", "slot") if key in element},
                **{key: element["prop"][key] for key in ("label", "placement", "target_route")
                   if key in element["prop"]}}

    def _payload(self, context, rid):
        api_contracts = {aid: {"signature": api.get("signature"), "response": api.get("response"),
                               **({"request": api["request"]} if api.get("request") else {})}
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
        return {**self.tree.design_source(rid),
                   "feature_owners": {owner: self.tree.requirements[owner]["name"]
                                      for owner in self.tree.leaves if owner != rid},
                   **rule_context(self.framework, rid, key="existing_rules"),
                   "api_contracts": api_contracts, **context,
                   "_images": [*attachments, *shared_images]}

    def _batch(self, members):
        tasks = {rid: compact_source(self._payload(self._retrieve_context(rid), rid)) for rid in members}
        owners = {rid: self.tree.requirements[rid]["name"] for rid in self.tree.leaves}
        for task in tasks.values():
            task["feature_owners"] = owners
        return request_proposals(
            self.model, FRAMEWORK_ANALYSIS_PROMPT + "\nDeclare shared UI once in its first consuming leaf. "
            "Later leaves may reuse those page and element IDs. Apply incoming rules assigned by earlier "
            "leaves in this batch as well as existing_rules.\n", self.tree, tasks,
            shared_fields=("feature_owners", "existing_pages", "shared_layout", "relevant_pages",
                           "dependency_ui", "related_requirements", "api_contracts", "recall"),
            text_limit=120_000,
        )

    def _accept_batched(self, proposed, rid):
        if proposed is None:
            return False
        try:
            candidate = self._candidate(self._parse_proposal(proposed), rid)
            if not candidate["requirements"][rid] or validate_ui_framework(candidate, self.tree.requirements)["errors"]:
                return False
        except (ValueError, KeyError, TypeError):
            return False
        self.framework.update(candidate)
        return True

    def _parse_proposal(self, response):
        proposal = json.loads(response) if isinstance(response, str) else response
        self._validate_proposal(proposal)
        return proposal

    def _analyze_requirement(self, context, rid):
        payload = self._payload(context, rid)
        feedback = {}
        for attempt in range(MAX_DESIGN_REPAIRS + 1):
            response = None
            try:
                response = self.model.generate_json(FRAMEWORK_ANALYSIS_PROMPT, {**payload, **feedback})
                proposal = self._parse_proposal(response)
                candidate = self._candidate(proposal, rid)
                errors = validate_ui_framework(candidate, self.tree.requirements)["errors"]
                if not errors:
                    self.framework.update(candidate)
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
                feedback = proposal_feedback(attempt + 1, errors, response, prior=feedback,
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
        if unknown := proposal.keys() - arrays - {"app_shell", "application_rules"}:
            raise ValueError(f"Unknown UI proposal fields: {sorted(unknown)}")
        for key in arrays:
            if not isinstance(proposal.get(key, []), list):
                raise ValueError(f"{key} must be an array")
        for key in ("reuse_pages", "reuse_elements", "requirement_elements", "layout_pages"):
            if not all(isinstance(value, str) and value.strip() for value in proposal.get(key, [])):
                raise ValueError(f"{key} must contain element or page IDs")

        nested = [f"new_elements[{i}].type ({item.get('id')})"
                  for i, item in enumerate(proposal.get("new_elements", []))
                  if isinstance(item, dict) and item.get("type") in ROOT_TYPES and item.get("parent") is not None]
        if nested:
            raise ValueError(f"{', '.join(nested)}: {ROOT_RULE}")

        for update in proposal.get("update_elements", []):
            if not isinstance(update, dict) or not isinstance(update.get("id"), str):
                raise ValueError("update_elements entries need an accepted element ID")
            self._check_references("update_elements", [update["id"]], self.framework["elements"])
            if update.keys() - {"id", "prop", "component", "mode"}:
                raise ValueError("Element updates may change only prop, component and mode")
            for key in ("prop", "component"):
                if key in update and not isinstance(update[key], dict):
                    raise ValueError(f"{key} must be an object")
            previous = self.framework["elements"][update["id"]]
            merged = {**previous, **update, "prop": {**previous.get("prop", {}), **update.get("prop", {})}}
            validate_ui_element(merged)
            if issue := next(invalid_static_props(merged), None):
                raise ValueError(f"{update['id']}: {issue}")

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
                    if issue := next(invalid_static_props(item), None):
                        raise ValueError(f"{identity}: {issue}")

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
        rules = assign_rules(self.tree, self.framework, rid, proposal)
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
        if rules:
            candidate["application_rules"] = rules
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
