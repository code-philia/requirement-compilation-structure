"""UI Framework Builder: Phase 1 of frontend design.

Constructs the global UI framework by incrementally analyzing requirements
and building up pages and UI elements with proper hierarchy.
"""

import json

from infrastructure.stages.requirements.tree import RequirementTree
from infrastructure.stages.frontend.ui_primitives import (
    validate_ui_framework,
    build_element_tree
)
from infrastructure.shared.models.text import TextModel
from infrastructure.stages.requirements.images import read_compressed, attach_images, requirement_image_records
from infrastructure.utils.files import save_json


# Phase 1 Prompt: UI Framework Construction
FRAMEWORK_ANALYSIS_PROMPT = """# Task: UI Framework Analysis

You are designing the UI framework for a web application. Your task is to analyze ONE requirement and determine what UI elements it needs, considering the existing UI framework.

## CRITICAL: Infer Complete Application Structure

**IMPORTANT**: Requirements typically focus on business functionality, NOT on overall application structure.
You MUST infer and design the complete frontend framework, including:

1. **Application Shell/Layout**:
   - If multiple business pages exist (customers, orders, settings, etc.), you MUST design an application shell with navigation
   - Create a master layout page (PAGE-APP-LAYOUT or similar) that wraps all business pages
   - Include navigation menu (sidebar or top nav) listing all major pages
   - DO NOT wait for requirements to explicitly mention "navigation" or "menu"

2. **Navigation Menu**:
   - Automatically design a navigation menu when you detect 3+ business pages
   - Menu should include links to: home/dashboard, main business entities, settings, admin functions
   - Consider the visual hierarchy: group related pages (e.g., customer list + detail)

3. **Home/Dashboard Page**:
   - If you create a "workbench", "home", or "dashboard" page, it should NOT be empty
   - Include quick links or cards to main business modules
   - Show summary information or shortcuts to common tasks
   - Reference UI screenshots if available to understand the intended layout

4. **Use UI Screenshots**:
   - If UI reference images are provided, carefully analyze them to understand:
     * Overall page layout and structure
     * Navigation patterns (sidebar, top bar, breadcrumbs)
     * Visual hierarchy and component organization
   - Replicate the navigation structure you see in screenshots
   - Infer missing pages based on what navigation menus show in screenshots

## Key Concepts

**UI Element Primitive**: A UI component with the following properties:
- `id`: Unique identifier (format: UI-<FEATURE>-<TYPE>, e.g., UI-LOGIN-USERNAME-INPUT)
- `type`: Element type (page, container, form, input, button, select, checkbox, table, list, text, heading, link, image, alert, dialog, tabs, card)
- `parent`: Parent element ID (null for page roots)
- `mode`: User interaction mode ([] for structural, ["user_read"] for display, ["user_write"] for input, ["user_read", "user_write"] for both)
- `component`: {{library, name}} - Component specification (library: arco/html/custom)
- `prop`: Static properties (label, placeholder, options, style - FIXED values, NOT dynamic data)
- `data`: Dynamic data bindings (LEAVE EMPTY in this phase - filled in Phase 2)

**Page**: A top-level route with:
- `id`: PAGE-<NAME> (e.g., PAGE-LOGIN, PAGE-CUSTOMER-LIST)
- `name`: Human-readable name
- `route`: URL path (e.g., /login, /customers, /orders/:id)
- `root`: Root element ID (must be a page-type element with parent=null)

**UI Hierarchy**: Elements form a tree structure through parent-child relationships.

## Current Requirement

**Requirement ID**: {requirement_id}
**Requirement Name**: {requirement_name}
**Description**: {requirement_description}

**Scenarios**:
{scenarios}

**Available API response contracts**:
{api_responses}

Use the scenario and requirements to decide which data-backed columns and controls belong
to this page. Use API response fields to ground their data bindings. A reference image can
guide layout and labels. Do not introduce extra persisted fields from examples or templates.

{ui_reference_instructions}

## Existing UI Framework

**Existing Pages** (you can REUSE these):
{existing_pages}

**Relevant Pages Detail** (similar pages that might be reused):
{relevant_pages}

**Dependency UI** (UI elements from prerequisite requirements):
{dependency_ui}

## Your Task

Analyze this requirement and determine:

1. **Can you REUSE existing pages?**
   - If a page already exists for this purpose, reuse it instead of creating a new one
   - Add new elements to existing pages when appropriate

2. **Do you need NEW pages?**
   - Create a new page only if no suitable page exists
   - Define page id, name, route, and root element

3. **What UI ELEMENTS are needed?**
   - Input fields for user input
   - Buttons for actions
   - Tables/lists for displaying collections
   - Text/headings for labels
   - Forms, containers for grouping
   - Dialogs/modals for popups

4. **Element HIERARCHY**?
   - Define parent-child relationships
   - New elements must mount to existing elements (via parent field) OR be roots of new pages

5. **Element PROPERTIES**?
   - Set `mode` appropriately: [] for structure, ["user_read"] for display, ["user_write"] for input
   - Set `prop` for static labels, placeholders, options (FIXED TEXT ONLY)
   - Leave `data` as empty array [] - this will be filled in Phase 2

## Output Format (JSON)

Return a JSON object with these EXACT keys:

```json
{{
  "reuse_pages": ["PAGE-ID-1", "PAGE-ID-2"],
  "new_pages": [
    {{
      "id": "PAGE-LOGIN",
      "name": "Login Page",
      "route": "/login",
      "root": "UI-LOGIN-ROOT"
    }}
  ],
  "new_elements": [
    {{
      "id": "UI-LOGIN-ROOT",
      "type": "page",
      "parent": null,
      "mode": [],
      "component": {{"library": "html", "name": "div"}},
      "prop": {{}},
      "data": []
    }},
    {{
      "id": "UI-LOGIN-FORM",
      "type": "form",
      "parent": "UI-LOGIN-ROOT",
      "mode": [],
      "component": {{"library": "arco", "name": "Form"}},
      "prop": {{"layout": "vertical"}},
      "data": []
    }},
    {{
      "id": "UI-LOGIN-USERNAME-INPUT",
      "type": "input",
      "parent": "UI-LOGIN-FORM",
      "mode": ["user_write"],
      "component": {{"library": "arco", "name": "Input"}},
      "prop": {{"label": "Username", "placeholder": "Enter your username"}},
      "data": []
    }},
    {{
      "id": "UI-LOGIN-PASSWORD-INPUT",
      "type": "input",
      "parent": "UI-LOGIN-FORM",
      "mode": ["user_write"],
      "component": {{"library": "arco", "name": "Input.Password"}},
      "prop": {{"label": "Password", "placeholder": "Enter your password"}},
      "data": []
    }},
    {{
      "id": "UI-LOGIN-SUBMIT-BUTTON",
      "type": "button",
      "parent": "UI-LOGIN-FORM",
      "mode": [],
      "component": {{"library": "arco", "name": "Button"}},
      "prop": {{"label": "Login", "type": "primary"}},
      "data": []
    }},
    {{
      "id": "UI-LOGIN-ERROR-MESSAGE",
      "type": "alert",
      "parent": "UI-LOGIN-ROOT",
      "mode": ["user_read"],
      "component": {{"library": "arco", "name": "Alert"}},
      "prop": {{"type": "error"}},
      "data": []
    }}
  ],
  "requirement_elements": [
    "UI-LOGIN-ROOT",
    "UI-LOGIN-FORM",
    "UI-LOGIN-USERNAME-INPUT",
    "UI-LOGIN-PASSWORD-INPUT",
    "UI-LOGIN-SUBMIT-BUTTON",
    "UI-LOGIN-ERROR-MESSAGE"
  ]
}}
```

## Important Rules

1. **Element IDs**: Use format UI-<FEATURE>-<TYPE> (e.g., UI-LOGIN-USERNAME-INPUT, UI-CUSTOMER-LIST-TABLE)
2. **Page roots**: Must have type="page" and parent=null
3. **Parent references**: Must reference existing elements OR elements created in this same response
4. **Mode array**: Use [] for structural elements (page, container, form), ["user_read"] for display-only, ["user_write"] for input fields, ["user_read", "user_write"] for editable displays
5. **Prop vs Data**:
   - `prop` = STATIC/FIXED values (label text, placeholder text, options list)
   - `data` = DYNAMIC values (ALWAYS empty array [] in Phase 1)
6. **Reuse when possible**: If a suitable page/element exists, reuse it via `reuse_pages`
7. **requirement_elements**: List ALL element IDs that this requirement uses (both reused and newly created)

## Common Patterns

**Login Page**:
- Page root (type=page)
- Form container
- Username input (mode=["user_write"])
- Password input (mode=["user_write"])
- Submit button
- Error message display (mode=["user_read"])

**List Page**:
- Page root
- Search bar (mode=["user_write"])
- Filter controls
- Table/List (mode=["user_read"])
- Action buttons (create, export, etc.)
- Pagination controls

**Detail/Edit Page**:
- Page root
- Form container
- Multiple input fields (mode=["user_write"])
- Display-only fields (mode=["user_read"])
- Save/Cancel buttons
- Status indicators

**Dialog/Modal**:
- Dialog container (parent = page or container element)
- Content elements inside dialog
- Confirm/Cancel buttons

Now analyze the requirement and generate the JSON output.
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
            "requirements": {}  # {req_id: [element_ids]}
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

            # LLM analysis
            ui_proposal = self._analyze_requirement(requirement, context, rid)

            # Validate and merge
            self._merge_proposal(ui_proposal, rid)

            # Update index
            self._update_index(ui_proposal)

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

        # 3. Dependency UI: elements from prerequisite requirements
        dependency_ui = {}
        for dep_rid in self.tree.leaf_dependencies.get(rid, []):
            if dep_rid in self.framework["requirements"]:
                for elem_id in self.framework["requirements"][dep_rid]:
                    if elem_id in self.framework["elements"]:
                        dependency_ui[elem_id] = self.framework["elements"][elem_id]

        return {
            "existing_pages": existing_pages,
            "relevant_pages": relevant_pages,
            "dependency_ui": dependency_ui
        }

    def _analyze_requirement(self, requirement, context, rid):
        """Use LLM to analyze requirement and generate UI proposal."""

        api_responses = {aid: {"signature": api.get("signature"), "response": api.get("response")}
                         for aid in self.backend.get("requirements", {}).get(rid, [])
                         if (api := self.backend.get("apis", {}).get(aid)) is not None}

        # Format requirement description
        description = requirement.get("description", "")
        if isinstance(description, dict):
            requirement_description = description.get("text", "")
        else:
            requirement_description = str(description) if description else ""

        # Prepare UI reference images if available
        ui_reference_instructions = ""
        image_attachments = []

        if self.compressed_images:
            # Get images for this requirement
            req_images = requirement_image_records(self.tree, rid)
            if req_images:
                attachments = attach_images(self.compressed_images, req_images)
                if attachments:
                    image_attachments = attachments
                    ui_reference_instructions = f"""
## UI Reference Images

This requirement includes {len(attachments)} UI reference screenshot(s).
**IMPORTANT**: Analyze these screenshots carefully to understand:
1. The overall page layout and structure
2. What UI components are used (tables, forms, buttons, inputs, etc.)
3. The visual hierarchy and component relationships
4. Labels, placeholders, and static text
5. Interactive elements and their purposes

When designing the UI framework:
- **Replicate the layout and components** you see in the screenshots
- Use appropriate Arco Design components that match what you see
- Maintain the same visual hierarchy and component structure
- Extract labels and static text from the screenshots
- Identify all interactive elements (buttons, inputs, etc.)

The screenshots show the DESIRED UI that you should aim to create.
"""

        # Build prompt
        prompt = FRAMEWORK_ANALYSIS_PROMPT.format(
            requirement_id=rid,
            requirement_name=requirement["name"],
            requirement_description=requirement_description,
            scenarios=self.tree.concatenated_steps(rid),
            api_responses=json.dumps(api_responses, ensure_ascii=False),
            ui_reference_instructions=ui_reference_instructions,
            existing_pages=json.dumps(context["existing_pages"], ensure_ascii=False, indent=2),
            relevant_pages=json.dumps(context["relevant_pages"], ensure_ascii=False, indent=2),
            dependency_ui=json.dumps(context["dependency_ui"], ensure_ascii=False, indent=2)
        )

        # Call LLM with images if available
        try:
            if image_attachments:
                # Use image-aware model call
                response = self.model.generate_json(prompt, {"_images": image_attachments})
            else:
                # Regular text-only call
                response = self.model.generate_json(prompt, {})

            response_text = json.dumps(response) if isinstance(response, dict) else response
            proposal = response if isinstance(response, dict) else json.loads(response_text)

            # Validate proposal structure
            self._validate_proposal(proposal)

            return proposal

        except json.JSONDecodeError as e:
            if self.console:
                self.console.show(f"Framework Builder | ERROR | {rid}",
                                f"Failed to parse LLM response: {e}\nResponse: {response_text[:500]}")
            # Return empty proposal
            return {
                "reuse_pages": [],
                "new_pages": [],
                "new_elements": [],
                "requirement_elements": []
            }
        except Exception as e:
            if self.console:
                self.console.show(f"Framework Builder | ERROR | {rid}", f"Analysis failed: {e}")
            return {
                "reuse_pages": [],
                "new_pages": [],
                "new_elements": [],
                "requirement_elements": []
            }

    def _validate_proposal(self, proposal):
        """Validate LLM proposal structure."""
        required_keys = ["reuse_pages", "new_pages", "new_elements", "requirement_elements"]
        for key in required_keys:
            if key not in proposal:
                raise ValueError(f"Proposal missing required key: {key}")

        # Validate new_pages structure
        for page in proposal["new_pages"]:
            required_page_fields = ["id", "name", "route", "root"]
            for field in required_page_fields:
                if field not in page:
                    raise ValueError(f"Page missing required field: {field}")

        # Validate new_elements structure
        for elem in proposal["new_elements"]:
            required_elem_fields = ["id", "type", "parent", "mode"]
            for field in required_elem_fields:
                if field not in elem:
                    raise ValueError(f"Element {elem.get('id', 'unknown')} missing required field: {field}")

    def _merge_proposal(self, proposal, rid):
        """Merge LLM proposal into the framework."""

        # 1. Add new pages
        for page in proposal.get("new_pages", []):
            page_id = page["id"]
            if page_id not in self.framework["pages"]:
                self.framework["pages"][page_id] = {
                    "id": page_id,
                    "name": page["name"],
                    "route": page["route"],
                    "root": page["root"],
                    "requirements": [rid]
                }
                if self.console:
                    self.console.show(f"Framework Builder | New Page | {page_id}",
                                    f"Route: {page['route']}, Root: {page['root']}")
            else:
                # Page exists, add requirement association
                if rid not in self.framework["pages"][page_id]["requirements"]:
                    self.framework["pages"][page_id]["requirements"].append(rid)

        # 2. Mark reused pages
        for page_id in proposal.get("reuse_pages", []):
            if page_id in self.framework["pages"]:
                if rid not in self.framework["pages"][page_id]["requirements"]:
                    self.framework["pages"][page_id]["requirements"].append(rid)
                if self.console:
                    self.console.show(f"Framework Builder | Reuse Page | {page_id}",
                                    f"Adding requirement {rid}")

        # 3. Add new elements
        for elem in proposal.get("new_elements", []):
            elem_id = elem["id"]
            if elem_id not in self.framework["elements"]:
                self.framework["elements"][elem_id] = {
                    "id": elem_id,
                    "type": elem["type"],
                    "parent": elem["parent"],
                    "mode": elem["mode"],
                    "component": elem.get("component", {}),
                    "prop": elem.get("prop", {}),
                    "data": elem.get("data", []),  # Should be empty in Phase 1
                    "created_by": rid
                }
                if self.console:
                    self.console.show(f"Framework Builder | New Element | {elem_id}",
                                    f"Type: {elem['type']}, Parent: {elem['parent']}, Mode: {elem['mode']}")
            else:
                # Element exists - this shouldn't happen, but log it
                if self.console:
                    self.console.show(f"Framework Builder | WARNING | {elem_id}",
                                    f"Element already exists, skipping")

        # 4. Record requirement-element associations
        self.framework["requirements"][rid] = proposal.get("requirement_elements", [])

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
