"""Frontend Implementation Agent with global error analysis.

Provides comprehensive error analysis, global search, and batch fix capabilities.
"""

import json
import posixpath
import re
import subprocess
from pathlib import Path
from infrastructure.stages.obligations import UI_RULES
from infrastructure.stages.backend.primitive_links import CONTRACT_FIELDS
from infrastructure.config import load_compiler_config
from infrastructure.shared.agent import AgentTool
from infrastructure.shared.agent.implementation_context import ImplementationAgent
from infrastructure.shared.agent.context import compact_source_tree, implementation_sources, related_files
from infrastructure.shared.agent.files import editable_application_path
from infrastructure.shared.agent.implementation_prompt import IMPLEMENTATION_WORKFLOW
from infrastructure.shared.agent.npm_tools import npm_dependency_tool
from infrastructure.shared.agent.tools import FileTools
from infrastructure.shared.models.text import ModelRequestError
from infrastructure.stages.requirements.images import attach_images, read_compressed
from infrastructure.utils.files import read_source
from .error_analyzer import TypeScriptErrorAnalyzer
from .responsibilities import SCOPE_RULE
from .screenshot_guidance import SCREENSHOT_GUIDANCE
from .shared_layout import SHELL_COMPONENT
from .ui_primitives import parse_api_binding


FRONTEND_IMPLEMENTATION_PROMPT = UI_RULES + SCOPE_RULE + """
Implement the complete user-facing feature described by the requirement, scenarios and
applicable shared rules. Connect menu links and direct routes to the mounted page under
its actual providers. Carry the selected record and filters through navigation, dialog
state and return paths. Ensure edits become visible to other affected views. Keep local
interactions functional without unnecessary requests. Preserve the existing app shell.
For each required outcome, connect the accepted page and control to its trigger, exact
API request, response/error handling and rendered state. Implement mount and refresh
reads, row selection, dialog prefill, confirmation, cancellation and post-save refresh
where the accepted design and source evidence require them. Do not leave a designed
control as decoration or a handler disconnected from its real event.
""" + SCREENSHOT_GUIDANCE + """
- Build the UI with React and CSS. Match the reference's region order, alignment,
  spacing and visual style. Render the observed states from real application data.
- Use native semantic HTML where it yields the required role (e.g. button, link with
  href, search input, checkbox, or select). For a composite widget, expose the role
  and required state on the actual interactive element, with its matching focus and
  keyboard behavior. Render named landmarks and dialogs on their real content.
  Do not put roles on proxy elements or relabel a mismatched widget to pass a selector.
  Preserve applicable native semantics and use ARIA where needed. Check the expected
  role and exact name together, scoped to the relevant region or row if repeated.
  Keep this contract when repairing any appearance or behavior issue.
- For new code and repairs, give each focusable field the exact accessible name from
  props.label or, if missing, its evidenced purpose. Link its visible label via htmlFor
  and a unique id, a wrapping label or aria-labelledby. If needed, forward aria-label
  to the actual control. An Arco Form.Item caption or placeholder alone is insufficient.
  Keep required marks and errors out of the name. Use components/accessibility.tsx
  helpers when available for Select and required marks. Name icon-only actions from
  props.accessibleName or their purpose. Support keyboard access and submit once per gesture.
- Preserve desktop layout. At narrow widths (e.g. 360px) and with long content, keep
  navigation, fields and actions reachable. Let wrapping headers and toolbars grow
  (auto or min-height, no fixed height). Let flex/grid items shrink and reflow.
  Contain wide tables in local scroll regions without clipping the page.
- Reuse the owner of shared state in the app root, shell, provider or store, including
  its loading and error states. One shared load can fulfill multiple mount triggers
  for the same resource, user, parameters and freshness. Avoid duplicate page effects.
  Preserve required revalidation, explicit refresh and distinct reads. After successful
  mutations update or invalidate affected state. Discard stale responses on resource or
  identity changes and isolate data by user.
- Use an existing library widget only when its rendered semantics, behavior and
  styling satisfy the source. If its DOM or default styling prevents a faithful
  implementation, use a native element or a focused custom React component. Keep
  the approved UI IDs, behavior, API connections and shared visual style.
- Use the element tree and each element's data, user_read and user_write to wire the flow.
  Trace user input into the declared state, and map API response fields back to the
  state that drives the required visible result. When a shared display has multiple API sources,
  use the binding for the current flow. Keep data bindings distinct from static props.
- For reuse_only triggers, connect to the existing event and preserve its other actions.
  Only assigned API actions are shown. Never duplicate a target page load on navigation.
- For each trigger, wire its source and event, enforce the guard, read the declared
  state, execute actions in order and write the resulting state. For API actions use
  the supplied backend_implementation beside the API contract brief. Check the real
  handler and its validators for field placement, required fields, allowed values and
  response shape, especially before wiring mutations. An existing frontend client or a
  prose contract may disagree with the server. Match the server's accepted wire values
  while preserving requirement semantics, and report any conflict that cannot be
  resolved in the frontend. Use inspect_api_contract for full excerpts or to locate
  evidence omitted from the initial brief.
  Keep dependent UI updates and navigation tied to the appropriate outcome of the call.
  If the contract is unavailable or ambiguous, identify the trigger and conflicting API
  ID from the supplied evidence. When design is missing, inspect backend/src to discover
  existing routes and their request/response structures before wiring the UI.
- Trace the scenario's Given/When/Then through the route and trigger. Implement the
  relevant loading, empty, success and error states. Keep the existing selectors, routes
  and shared navigation relied on by other requirements.
- Treat supplied acceptance_specs as read-only evidence. When empty, use requirements
  and scenarios directly. Do not generate E2E tests or assume test fixtures. Render data returned by the
  real API and submit actual user inputs through it. Never hardcode fixture credentials,
  record IDs, observed rows, or expected results in production code. Do not special-case
  the test runner, fake request results, or edit tests. Build behavior that works for
  other inputs and persisted records too. Follow requirement scope if a spec and the
  source requirement disagree, and report the discrepancy.
- If design_warnings are supplied, preserve usable primitives and recover incomplete
  data bindings or triggers from the scenario steps and confirmed API contracts. Treat
  warnings as coverage gaps, not permission to drop the affected behavior.
  Inspect the listed contracts before wiring missing actions. An optional column with
  no verified response field may be omitted. Preserve fields and actions required by the scenario.
- Use real component and API types. Resolve mismatches at their source using a typed
  adapter, normalizer or guard where appropriate. Do not silence TypeScript errors with casts.
- End the turn by calling finish_implementation as soon as the current batch of edits is
  ready. Skip a final review, repeated reads, and self-initiated builds or test runs. The
  host builds the app and runs the supplied E2E checks after submission.
- Published UI, trigger and API designs are read-only. Resolve implementation defects in
  frontend source only. Report a conflict with a frozen input in the finish summary.
  For accepted consumers preserve the referenced elements' behavior, state bindings,
  guards, ordered actions and effects. Keep existing contracts and working call sites.
  preserve_bindings are read-only constraints from other flows. Keep their existing behavior.
  Use read_frontend_primitive(kind="requirement", primitive_id=...) for a related owner.
  Include unresolved evidence conflicts, affected behavior and both sources in the finish summary.
- In a repair batch, address the host's reported failure and submit the edits immediately
  for the next check. For a shared name or export mismatch, update the affected call sites
  together. Use analyze_build_errors only if the host's build feedback lacks the diagnostic
  needed for the fix.
""" + IMPLEMENTATION_WORKFLOW


# A ranking hint for direct local imports only. Unrecognized modules remain discoverable.
_LOCAL_IMPORT = re.compile(
    r"""(?m)^[ \t]*import\s+([^;'"]+?)\s+from\s*['"](\.\.?/[^'"\n]+)['"]"""
)
_STATE_SYMBOL = re.compile(r"\b(?:use[A-Z]\w*|\w*(?:Provider|Context|Store|store))\b")


def _state_imports(files, roots):
    for root in roots:
        if root not in files.available_paths:
            continue
        source = files.path(root)
        if not source.is_file():
            continue
        for symbols, specifier in _LOCAL_IMPORT.findall(read_source(source)):
            if not _STATE_SYMBOL.search(symbols):
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(root), specifier))
            if not path.startswith("frontend/src/") or path == "frontend/src/design-system":
                continue
            if path.endswith((".ts", ".tsx", ".js", ".jsx")):
                if path in files.available_paths:
                    yield path
                    continue
                path = path.rsplit(".", 1)[0]
            for suffix in (".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx", "/index.js", "/index.jsx"):
                if path + suffix in files.available_paths:
                    yield path + suffix
                    break


def reference_local_triggers(consumers, triggers):
    """Retain extra owner metadata and variants alongside the exact local trigger."""
    shared = consumers.get("triggers")
    if not shared:
        return consumers
    result = dict(shared)
    for trigger in triggers:
        tid = trigger.get("id")
        other = shared.get(tid)
        if not other or not tid or "trigger_ref" in other:
            continue
        projection = {k: other[k] for k in trigger if k in other}
        if json.dumps(projection, sort_keys=True) == json.dumps(trigger, sort_keys=True):
            result[tid] = {**{k: v for k, v in other.items() if k not in trigger},
                           "trigger_ref": tid}
    return {**consumers, "triggers": result}


def merge_excerpts(excerpts):
    """Union intersecting ranges from one frozen source snapshot after priority selection."""
    groups = []
    for ref, item in sorted(excerpts.items(), key=lambda pair: (pair[1]["path"], pair[1]["start_line"])):
        path, start, end = item["path"], item["start_line"], item["end_line"]
        if not groups or groups[-1]["path"] != path or start > groups[-1]["end"]:
            groups.append({"path": path, "start": start, "end": end, "source": item["source"], "refs": [ref]})
            continue
        group = groups[-1]
        group["refs"].append(ref)
        if end > group["end"]:
            # Split at the first shared line so blank lines and trailing newlines survive.
            prefix = group["source"].split("\n")[:start - group["start"]]
            group.update(end=end, source="\n".join([*prefix, item["source"]]))
    bodies, aliases = {}, {}
    for group in groups:
        ref = f'{group["path"]}:{group["start"]}-{group["end"]}'
        bodies[ref] = group["source"]
        aliases.update(dict.fromkeys(group["refs"], ref))
    return bodies, aliases


# Only describe files present in this project. These hints do not grant edit access.
SOURCE_ROLES = {
    "main.tsx": "browser entry",
    "auth-options.ts": "login labels and links",
    "app-layout.generated.tsx": "generated layout wrapper for application.tsx",
    "frame-routing.tsx": "embedded documents and frame routing",
    "auth/client.ts": "session-aware HTTP transport",
    "auth/SessionProvider.tsx": "session state and actions",
    "api/transport.generated.ts": "generated endpoint registry and request/response types",
    "components/accessibility.tsx": "accessible control helpers",
}


class FrontendImplementationAgent(ImplementationAgent):
    """Frontend agent with global error analysis and batch fix capabilities."""

    def __init__(self, requirement_id: str, ui_elements: dict, triggers: dict,
                 pages: dict, output_dir: Path, arc_dir: Path = None,
                 requirement: dict = None, *, max_turns: int | None = None, scenario_steps=None,
                 api_contracts=None, api_implementations=None, design_warnings=None, image_records=None,
                 acceptance_specs=None, related_consumers=None, design_links=None, shared_layout=None,
                 canonical_fields=None, inherited_obligations=None, shared_contracts=None, **options):
        """Initialize frontend implementation agent.

        Args:
            requirement_id: Requirement ID
            ui_elements: UI elements dict
            triggers: Triggers dict
            pages: Pages dict
            output_dir: Output directory
            arc_dir: Arc directory for loading images
            requirement: Business requirement title and description
            max_turns: Maximum turns
            **options: Additional options
        """
        super().__init__(**options)
        self.related_consumers = related_consumers or {}
        self.source_only = False
        self.design_links = design_links
        self.shared_layout = shared_layout
        self.requirement_id = requirement_id
        self.ui_elements = ui_elements
        self.triggers = triggers
        self.pages = pages
        self.output_dir = output_dir
        self.arc_dir = arc_dir
        self.requirement = requirement or {}
        self.scenario_steps = scenario_steps or []
        self.api_contracts = api_contracts or {}
        self.shared_contracts = shared_contracts or {}
        self.canonical_fields = canonical_fields or {}
        self.inherited_obligations = inherited_obligations or {}
        self.api_implementations = api_implementations or {}
        self.design_warnings = design_warnings or []
        self.acceptance_specs = acceptance_specs or []
        self.max_turns = load_compiler_config().implementation_batch_turns if max_turns is None else max_turns

        self.frontend_dir = output_dir / "frontend"
        self.src_dir = self.frontend_dir / "src"

        self.implementation_complete = False
        self.code_files = []
        self.build_repair = False
        self.dependencies_installed = False
        self.file_tools = None
        self.tool_adapter = None
        self.error_analyzer = TypeScriptErrorAnalyzer(self.frontend_dir)

        # Track fix attempts to prevent infinite loops
        self.error_history = []
        self.fix_attempts = 0

        image_records = image_records or []
        self.images = attach_images(read_compressed(arc_dir), image_records) if arc_dir else []
        attached = {image["reference"] for image in self.images}
        self.image_references = []
        for record in image_records:
            if isinstance(record, dict) and record.get("reference") in attached:
                info = {key: record[key] for key in ("id", "reference", "name", "page", "description")
                        if record.get(key)}
                if info not in self.image_references:
                    self.image_references.append(info)

    def build_system_prompt(self) -> str:
        return FRONTEND_IMPLEMENTATION_PROMPT

    def build_user_prompt(self, task: dict) -> dict:
        """Build implementation task prompt."""
        prompt = {
            "requirement": {
                "id": self.requirement_id,
                "name": self.requirement.get("name", ""),
                "description": self.requirement.get("description", ""),
                "ancestor_context": self.requirement.get("ancestor_context", []),
                "scenario_steps": self.scenario_steps,
                "visual_references": self.image_references,
            },
            "acceptance_specs": self.acceptance_specs,
            "backend_implementation": self._implementation_brief(),
            "design_constraints": {
                "pages": [{key: page[key] for key in ("id", "name", "route", "root", "layout") if key in page}
                          for page in self.pages.values()],
                "elements": [self._element_constraints(element) for element in self.ui_elements.values()],
                "triggers": [{key: trigger[key] for key in
                              ("id", "mode", "source", "event", "guard", "read", "action", "write", "control_flow_obligations")
                              if key in trigger and trigger[key] is not None}
                             for trigger in self.triggers.values()],
                "canonical_fields": self.canonical_fields,
                "inherited_obligations": self.inherited_obligations,
                "api_contracts": {api_id: self._contract_brief(contracts)
                                  for api_id, contracts in self.api_contracts.items()},
            },
        }
        if "application_rules" in self.requirement:
            prompt["application_rules"] = self.requirement["application_rules"]
        if self.file_tools:
            prompt["current_sources"] = implementation_sources(self.file_tools, self._entry_points(), task)
            paths = {p for p in self.file_tools.available_paths if p.startswith("frontend/src/")}
            remaining = paths.difference(prompt["current_sources"])
            roles = {f"frontend/src/{name}": role for name, role in SOURCE_ROLES.items()
                     if f"frontend/src/{name}" in remaining}
            prompt["source_roles"] = roles
            prompt["source_tree"] = compact_source_tree(remaining.difference(roles))
            inline_specs = {spec["path"]: spec["source"] for spec in self.acceptance_specs if "source" in spec}
            self.file_tools.supplied_contents.update(inline_specs)
            self.file_tools.supplied_content_references.update({
                path: f"acceptance_specs entry for {path}" for path in inline_specs
            })
        if self.images:
            prompt["_images"] = self.images
        if self.shared_layout:
            if not self.shared_layout["editable"]:
                action = "Reuse the shared shell without editing it."
            elif (self.output_dir / SHELL_COMPONENT).is_file():
                action = "Update only assigned regions of the existing AppShell and preserve other consumers."
            else:
                action = f"Before finishing, create {SHELL_COMPONENT} with a named AppShell export accepting children."
            prompt["shared_layout"] = {
                **self.shared_layout,
                "component_file": SHELL_COMPONENT,
                "instruction": action + " The compiler mounts AppShell around assigned routes. "
                               "The shell renders children once. Keep business pages "
                               "free of their own app chrome. Use the existing route registry for links, derive "
                               "selection from the current route and keep unresolved destinations inactive until "
                               "registered. If adapting an older Application that renders default chrome itself, "
                               "honor hideDefaultNavigation when the shared wrapper is active. Keep relevant "
                               "session and logout behavior when moving existing chrome.",
            }
        if self.design_warnings:
            prompt["design_warnings"] = self.design_warnings
        if any(item["primitive"].get("authorization", {}).get("kind") == "matrix"
               for contracts in self.api_contracts.values() for item in contracts):
            prompt["authorization_integration"] = (
                "The backend matrix authorizes resource access. Use the actual API; any UI visibility rules "
                "are presentation only. Handle a forbidden response as a permission denial while preserving "
                "the authenticated session."
            )
        prompt["related_consumers"] = reference_local_triggers(
            self.related_consumers, prompt["design_constraints"]["triggers"])
        if task:
            prompt["repair_feedback"] = task
        return self.prepare_context(prompt, repair=bool((task or {}).get("type") or self.source_only))

    def _entry_points(self):
        """Keep mounted state owners ahead of unrelated pages in the source budget."""
        roots = ["frontend/src/App.tsx", "frontend/src/application.tsx",
                 "frontend/src/auth/ApplicationRoot.tsx", "frontend/src/public-routes.tsx"]
        if self.shared_layout:
            roots.append(SHELL_COMPONENT)
        yield from roots
        yield from ("frontend/src/navigation.ts", "frontend/src/main.tsx", "frontend/src/auth/client.ts",
                    "frontend/src/auth/SessionProvider.tsx")
        yield from _state_imports(self.file_tools, [*roots, "frontend/src/main.tsx"])
        if any(element.get("user_write") or "user_write" in (element.get("mode") or [])
               or element.get("type") == "select" for element in self.ui_elements.values()):
            yield "frontend/src/components/accessibility.tsx"
        if self.api_contracts:
            yield from ("frontend/src/api/client.ts", "frontend/src/ui-api.ts")

    def _implementation_brief(self):
        """Attach a bounded source brief, sharing excerpt bodies across API IDs."""
        apis, excerpts = {}, {}
        for api_id, implementation in self.api_implementations.items():
            references = []
            for excerpt in implementation["excerpts"]:
                ref = f'{excerpt["path"]}:{excerpt["start_line"]}-{excerpt["end_line"]}'
                excerpts.setdefault(ref, excerpt)
                references.append(ref)
            apis[api_id] = {"status": implementation["status"], "source_refs": list(dict.fromkeys(references))}
        remaining = 16000
        selected = {}
        priority = {"validator": 0, "route": 1, "helper": 2}
        for ref, excerpt in sorted(excerpts.items(), key=lambda item: priority[item[1]["kind"]]):
            size = len(excerpt["source"])
            if size <= remaining:
                selected[ref] = excerpt
                remaining -= size
        bodies, aliases = merge_excerpts(selected)
        for api in apis.values():
            api["source_refs"] = list(dict.fromkeys(aliases.get(ref, ref) for ref in api["source_refs"]))
        return {"apis": apis, "excerpts": bodies}

    @staticmethod
    def _contract_brief(contracts):
        """Group identical wire contracts within one API, preserving all owners and variants."""
        variants = {}
        for item in contracts:
            contract = {key: value for key, value in item["primitive"].items()
                        if key in CONTRACT_FIELDS or key == "signature"}
            key = json.dumps(contract, sort_keys=True, ensure_ascii=False)
            owners = variants.setdefault(key, {**contract, "owners": []})["owners"]
            if item["requirement_id"] not in owners:
                owners.append(item["requirement_id"])
        return list(variants.values())

    def _element_constraints(self, element):
        """Keep hierarchy, semantic props and data-flow constraints."""
        result = {key: element[key] for key in
                  ("id", "type", "parent", "slot", "component", "mode", "data", "user_read", "user_write", "api_mapping")
                  if element.get(key)}
        mappings = result.get("api_mapping", {})
        preserved = {var: path for var, path in mappings.items()
                     if parse_api_binding(path)[0] in self.shared_contracts}
        if preserved:
            result["preserve_bindings"] = preserved
            result["api_mapping"] = {var: path for var, path in mappings.items() if var not in preserved}
            for key in ("user_read", "user_write"):
                if key in result:
                    result[key] = [var for var in result[key] if var not in preserved]
            if "data" in result:
                result["data"] = [field for field in result["data"] if field["var"] not in preserved]
            result = {key: value for key, value in result.items() if value not in ([], {})}
        props = {key: value for key, value in element.get("prop", {}).items()
                 if key not in {"style", "className", "width", "size"}}
        if props:
            result["props"] = props
        if owner := element.get("created_by"):
            if owner != self.requirement_id:
                result["shared_owner"] = owner
        return result

    def build_tools(self) -> list:
        """Build tools including global analysis tools."""
        def can_write(path):
            if path.startswith(("frontend/tests/", "backend/")):
                return False
            if self.shared_layout and path.startswith(SHELL_COMPONENT.removesuffix(".tsx") + "."):
                return self.shared_layout["editable"]
            return editable_application_path(self.output_dir, path)

        # File tools
        self.file_tools = FileTools(
            output=self.output_dir,
            scope=['frontend', 'backend/src'],
            files={"package.json", "package-lock.json"} | {
                   excerpt["path"] for implementation in self.api_implementations.values()
                   for excerpt in implementation["excerpts"]},
            requirements=[self.requirement_id],
            stage='frontend_implementation',
            discovery=True,
            allow_write=can_write,
        )

        self.file_tools.related_files.update(related_files(self.output_dir, self.related_consumers.get("requirements", {})))

        from infrastructure.shared.tools import create_file_tools_for_agent
        self.tool_adapter = create_file_tools_for_agent(self.file_tools)

        # Enhanced error analysis tool
        def analyze_build_errors_handler():
            """Analyze TypeScript build errors and return comprehensive fix strategy."""
            try:
                clusters, raw_output, returncode = self.error_analyzer.analyze_build_errors()
                diagnostics = (raw_output if len(raw_output) <= 4000
                               else raw_output[:2000] + "\n[Middle of build output omitted]\n" + raw_output[-2000:])

                if returncode == 0:
                    return {
                        "status": "success",
                        "message": "Build succeeded with no errors!",
                        "error_count": 0
                    }
                if not clusters:
                    return {"status": "build_failed", "returncode": returncode, "raw_output": diagnostics,
                            "message": "Build failed without parsed TypeScript diagnostics. Inspect the build output."}

                # Generate comprehensive guide
                fix_guide = self.error_analyzer.create_batch_fix_guide(clusters)

                # Track error history
                error_signature = tuple(sorted((error.file, error.line, error.message)
                                               for cluster in clusters for error in cluster.errors))
                self.error_history.append(error_signature)

                # Detect if stuck in loop
                if len(self.error_history) >= 3:
                    recent = self.error_history[-3:]
                    if len(set(recent)) == 1:
                        fix_guide = "The same diagnostics repeated. Check the source or assumption behind the last edit.\n\n" + fix_guide

                result = {
                    "status": "errors_found",
                    "returncode": returncode,
                    "error_count": sum(len(c.errors) for c in clusters),
                    "cluster_count": len(clusters),
                    "clusters": [
                        {
                            "category": c.category,
                            "description": c.description,
                            "error_count": len(c.errors),
                            "affected_files": c.affected_files,
                            "priority": c.priority,
                            "fix_strategy": c.fix_strategy,
                            "errors": [
                                {
                                    "file": e.file,
                                    "line": e.line,
                                    "message": e.message,
                                    "suggestion": e.suggestion
                                }
                                for e in c.errors[:5]  # Show first 5 of each cluster
                            ]
                        }
                        for c in clusters
                    ],
                    "comprehensive_guide": fix_guide,
                    "raw_output": diagnostics,
                }

                return result

            except subprocess.TimeoutExpired:
                return {
                    "status": "timeout",
                    "message": "Build timeout after 60s"
                }
            except Exception as e:
                return {
                    "status": "error",
                    "message": f"Analysis failed: {str(e)}"
                }

        analyze_tool = AgentTool(
            name="analyze_build_errors",
            description="Run the frontend build and group TypeScript diagnostics by cause. Use the affected paths and lines to select repairs.",
            parameters={
                "type": "object",
                "properties": {},
                "required": []
            },
            handler=analyze_build_errors_handler
        )

        # Finish tool
        def finish_handler(summary: str):
            if pending := self.next_batch(summary):
                return pending
            self.submission_summary = " ".join([*self.batch_summaries, summary])
            self.code_files = sorted(self.file_tools.changed_paths)
            self.implementation_complete = True

            return {"status": "complete", "summary": summary}

        finish_tool = AgentTool(
            name="finish_implementation",
            description="End the current batch and hand its edits to the host for build and E2E checks.",
            parameters={
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "Summary of what was implemented"
                    }
                },
                "required": ["summary"]
            },
            handler=finish_handler
        )

        def inspect_api_contract(api_id: str):
            if api_id in self.shared_contracts:
                variants = self._contract_brief(self.shared_contracts[api_id])
                return {"status": "PRESERVE_ONLY" if variants else "UNAVAILABLE", "api_id": api_id,
                        "contracts": variants, "scope": "Shared binding only. Preserve its other consumers."}
            if api_id not in self.api_contracts:
                raise ValueError(f"Use an assigned or preserve_bindings API ID. Unknown ID {api_id!r}")
            contracts = self.api_contracts[api_id]
            implementation = self.api_implementations.get(api_id, {"status": "NOT_LOCATED", "excerpts": []})
            if not contracts:
                return {"status": "UNAVAILABLE", "api_id": api_id,
                        "implementation": implementation,
                        "message": "No completed API design matches this trigger. Do not infer a replacement route."}
            contracts = self._contract_brief(contracts)
            status = "AMBIGUOUS" if len(contracts) > 1 else "FOUND"
            return {"status": status, "api_id": api_id, "contracts": contracts, "implementation": implementation}

        api_tool = AgentTool("inspect_api_contract",
            "Read a task API with backend excerpts, or a preserve_bindings API's read-only contract.",
            {"type": "object", "properties": {"api_id": {"type": "string"}},
             "required": ["api_id"], "additionalProperties": False}, inspect_api_contract)
        dependency_tool = npm_dependency_tool(self.output_dir, "frontend",
                                              lambda: setattr(self, "dependencies_installed", True))
        tools = self.tool_adapter.get_agent_tools() + [api_tool, finish_tool]
        if not self.source_only:
            tools.append(dependency_tool)
        if self.design_links:
            tools.extend(self.design_links.tools())
        if self.build_repair:
            tools.append(analyze_tool)
        return tools

    def request_messages(self, definitions):
        messages = super().request_messages(definitions)
        # Project only this request. A later visual or obligation repair needs the originals.
        if self.build_repair and len(messages) > 1:
            parts = messages[1]["content"]
            if isinstance(parts, list) and parts and any(p.get("type") == "image_url" for p in parts):
                note = "Build repair only. Preserve the visual design. Reference images omitted for this repair."
                messages = [messages[0], {**messages[1], "content": parts[0]["text"] + "\n" + note}, *messages[2:]]
        return messages

    def run(self, task: dict, console=None, max_turns: int = None, *, resume: bool = False, continuing=False) -> dict:
        """Run implementation or append validation feedback to its current session."""
        self.implementation_complete = False
        self.code_files = []
        self.dependencies_installed = False
        self.build_repair = task.get("type") == "build_error" or task.get("status") == "BUILD_FAILED"

        try:
            if resume and not continuing:
                if not self.messages:
                    raise RuntimeError("Start frontend implementation before resuming it")
                self.focus_repair(task)
                self.file_tools.changed_paths.clear()
                self.messages.append({"role": "user", "content": (
                    "Latest host validation failure. Continue the current implementation, preserve the supplied "
                    "tests, and submit edits for validation.\n\n" + json.dumps(task, ensure_ascii=False, separators=(",", ":"))
                )})
            elif not continuing:
                self.start(task)
            error_message = self.implementation_loop(max_turns, continuing=continuing)
            if not error_message:
                return {"status": "COMPLETE", "code_files": self.code_files, "summary": self.submission_summary,
                        "implementation_batches": self.context.progress(), "batch_turns": self.context.turns,
                        "changed_paths": sorted(self.file_tools.changed_paths), "fix_attempts": self.fix_attempts,
                        "dependencies_installed": self.dependencies_installed}
            status = "EXHAUSTED" if error_message.startswith("Reached maximum") else "INCOMPLETE"
            changed = sorted(self.file_tools.changed_paths)
            return {
                "status": status,
                "error": error_message,
                "implementation_batches": self.context.progress(), "batch_turns": self.context.turns,
                "pending_batches": self.context.pending,
                "code_files": changed,
                "changed_paths": changed,
                "dependencies_installed": self.dependencies_installed,
                "fix_attempts": self.fix_attempts
            }

        except Exception as error:
            if isinstance(error, ModelRequestError) and error.status_code == 402:
                # The stage can checkpoint once and stop dispatching more requirements.
                raise
            import traceback
            return {
                "status": "ERROR",
                "error": str(error),
                "traceback": traceback.format_exc()
            }
