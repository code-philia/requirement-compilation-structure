"""Frontend Implementation Agent with global error analysis.

Provides comprehensive error analysis, global search, and batch fix capabilities.
"""

import subprocess
from pathlib import Path
from typing import List, Optional
from infrastructure.shared.agent import BaseAgent, AgentTool
from infrastructure.shared.agent.implementation_prompt import IMPLEMENTATION_WORKFLOW
from infrastructure.shared.agent.tools import FileTools
from infrastructure.stages.requirements.images import attach_images, read_compressed
from .error_analyzer import TypeScriptErrorAnalyzer


FRONTEND_IMPLEMENTATION_PROMPT = """
Implement the user-facing feature and scope described in requirement. Start with its
business rules and Given/When/Then flow. Use the screenshots for visual states and use
the design constraints to wire routes, controls, state and real backend calls. Preserve
the existing app shell, navigation and shared components.

- Follow the project's visual language and use existing components. Use supplied UI
  references for layout, hierarchy and visible states. Keep controls accessible and
  usable on narrow and wide screens.
- Use the element tree and each element's data, user_read and user_write to wire the flow.
  Trace user input into the declared state, and map API response fields back to the
  state that drives the required visible result. Keep data bindings distinct from static props.
- For each trigger, wire its source and event, enforce the guard, read the declared
  state, execute actions in order and write the resulting state. For API actions use
  inspect_api_contract to resolve the referenced method, path and request/response shape.
  Keep dependent UI updates and navigation tied to the appropriate outcome of the call.
  If the contract is unavailable or ambiguous, identify the trigger and conflicting API
  ID from the supplied evidence rather than inventing an endpoint.
- Trace the scenario's Given/When/Then through the route and trigger. Implement the
  relevant loading, empty, success and error states. Keep the existing selectors, routes
  and shared navigation relied on by other requirements.
- Treat acceptance_specs as read-only evidence of what users can do and observe. The
  host populates the database with the supplied test data. Render data returned by the
  real API and submit actual user inputs through it. Never hardcode fixture credentials,
  record IDs, observed rows, or expected results in production code. Do not special-case
  the test runner, fake request results, or edit tests. Build behavior that works for
  other inputs and persisted records too. Follow requirement scope if a spec and the
  source requirement disagree, and report the discrepancy.
- If design_warnings are supplied, preserve usable primitives and recover incomplete
  data bindings or triggers from the scenario steps and confirmed API contracts.
  Inspect the listed contracts before wiring missing actions. An optional column with
  no verified response field may be omitted. Preserve fields and actions required by the scenario.
- Use real component and API types. Resolve mismatches at their source using a typed
  adapter, normalizer or guard where appropriate. Do not silence TypeScript errors with casts.
- End the turn by calling finish_implementation as soon as the current batch of edits is
  ready. Skip a final review, repeated reads, and self-initiated builds or test runs. The
  host builds the app and runs the supplied E2E checks after submission.
- In a repair batch, address the host's reported failure and submit the edits immediately
  for the next check. For a shared name or export mismatch, update the affected call sites
  together. Use analyze_build_errors only if the host's build feedback lacks the diagnostic
  needed for the fix.
""" + IMPLEMENTATION_WORKFLOW


class FrontendImplementationAgent(BaseAgent):
    """Frontend agent with global error analysis and batch fix capabilities."""

    def __init__(self, requirement_id: str, ui_elements: dict, triggers: dict,
                 pages: dict, output_dir: Path, arc_dir: Path = None,
                 requirement: dict = None, *, max_turns: int = 50, scenario_steps=None,
                 api_contracts=None, design_warnings=None, image_records=None,
                 acceptance_specs=None, **options):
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
        self.requirement_id = requirement_id
        self.ui_elements = ui_elements
        self.triggers = triggers
        self.pages = pages
        self.output_dir = output_dir
        self.arc_dir = arc_dir
        self.requirement = requirement or {}
        self.scenario_steps = scenario_steps or []
        self.api_contracts = api_contracts or {}
        self.design_warnings = design_warnings or []
        self.acceptance_specs = acceptance_specs or []
        self.max_turns = max_turns

        self.frontend_dir = output_dir / "frontend"
        self.src_dir = self.frontend_dir / "src"

        self.implementation_complete = False
        self.code_files = {}
        self.file_tools = None
        self.tool_adapter = None
        self.error_analyzer = TypeScriptErrorAnalyzer(self.frontend_dir)

        # Track fix attempts to prevent infinite loops
        self.error_history = []
        self.fix_attempts = 0

        image_records = image_records or []
        self.images = attach_images(read_compressed(arc_dir), image_records) if arc_dir else []
        attached = {image["reference"] for image in self.images}
        self.image_references = [{key: record[key] for key in ("id", "reference", "name", "page", "description")
                                  if record.get(key)}
                                 for record in image_records if isinstance(record, dict)
                                 and record.get("reference") in attached]

    def build_system_prompt(self) -> str:
        return FRONTEND_IMPLEMENTATION_PROMPT

    def build_user_prompt(self, task: dict) -> dict:
        """Build implementation task prompt."""
        prompt = {
            "task": f"Implement {self.requirement.get('name') or self.requirement_id}",
            "requirement": {
                "id": self.requirement_id,
                "name": self.requirement.get("name", ""),
                "description": self.requirement.get("description", ""),
                "scenario_steps": self.scenario_steps,
                "visual_references": self.image_references,
            },
            "acceptance_specs": self.acceptance_specs,
            "design_constraints": {
                "pages": [{key: page[key] for key in ("id", "name", "route", "root") if key in page}
                          for page in self.pages.values()],
                "elements": [self._element_constraints(element) for element in self.ui_elements.values()],
                "triggers": [{key: trigger[key] for key in
                              ("id", "source", "event", "guard", "read", "action", "write", "control_flow_obligations")
                              if trigger.get(key)}
                             for trigger in self.triggers.values()],
                "api_signatures": {api_id: list(dict.fromkeys(
                    item["primitive"]["signature"] for item in contracts if item["primitive"].get("signature")
                )) for api_id, contracts in self.api_contracts.items()},
            },
        }
        if self.images:
            prompt["_images"] = self.images
        if self.design_warnings:
            prompt["design_warnings"] = self.design_warnings
        if task:
            prompt["repair_feedback"] = task
        return prompt

    def _element_constraints(self, element):
        """Keep hierarchy, semantic props and data-flow constraints."""
        result = {key: element[key] for key in
                  ("id", "type", "parent", "component", "mode", "data", "user_read", "user_write", "api_mapping")
                  if element.get(key)}
        props = {key: value for key, value in element.get("prop", {}).items()
                 if key not in {"style", "className", "width", "size", "layout", "direction", "autoSize"}}
        if props:
            result["props"] = props
        if owner := element.get("created_by"):
            if owner != self.requirement_id:
                result["shared_owner"] = owner
        return result

    def build_tools(self) -> list:
        """Build tools including global analysis tools."""
        # File tools
        self.file_tools = FileTools(
            output=self.output_dir,
            scope=['frontend'],
            requirements=[self.requirement_id],
            stage='frontend_implementation',
            discovery=True
        )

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

        # Global search tool
        def global_search_handler(pattern: str, file_types: Optional[List[str]] = None):
            """Search for pattern across all frontend files.

            Args:
                pattern: Literal, case-sensitive text to find
                file_types: List of file extensions (default: ['ts', 'tsx'])
            """
            if file_types is None:
                file_types = ['ts', 'tsx']

            results = []

            for ext in file_types:
                for file_path in self.src_dir.rglob(f"*.{ext}"):
                    try:
                        content = file_path.read_text()
                        for line_num, line in enumerate(content.split('\n'), 1):
                            if pattern in line:
                                rel_path = str(file_path.relative_to(self.output_dir))
                                results.append({
                                    "file": rel_path,
                                    "line": line_num,
                                    "content": line.strip()
                                })
                    except Exception:
                        continue

            if not results:
                return {
                    "found": False,
                    "message": f"Pattern '{pattern}' not found in any .{'/'.join(file_types)} files"
                }

            return {
                "found": True,
                "pattern": pattern,
                "occurrence_count": len(results),
                "files_affected": len(set(r['file'] for r in results)),
                "occurrences": results[:50],  # Limit to first 50
                "summary": f"Found {len(results)} occurrences in {len(set(r['file'] for r in results))} files"
            }

        search_tool = AgentTool(
            name="global_search",
            description="Find literal, case-sensitive text in frontend/src. Returns the first 50 matches plus total counts. Use to locate shared references before a rename or export repair.",
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "The string pattern to search for (e.g., 'setFilterField', 'CustomerFilterField')"
                    },
                    "file_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "File extensions to search (default: ['ts', 'tsx'])"
                    }
                },
                "required": ["pattern"]
            },
            handler=global_search_handler
        )

        # Finish tool
        def finish_handler(summary: str):
            self.code_files = self._collect_code_files()
            self.implementation_complete = True

            return {
                "status": "complete",
                "summary": summary,
                "ui_elements_implemented": len(self.ui_elements),
                "triggers_implemented": len(self.triggers),
                "pages_implemented": len(self.pages),
                "files_created": len(self.code_files),
                "fix_attempts": self.fix_attempts
            }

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
            if api_id not in self.api_contracts:
                raise ValueError(f"API {api_id!r} is not referenced by this task's triggers")
            contracts = self.api_contracts[api_id]
            if not contracts:
                return {"status": "UNAVAILABLE", "api_id": api_id,
                        "message": "No completed API design matches this trigger. Do not infer a replacement route."}
            status = "AMBIGUOUS" if any(item["primitive"] != contracts[0]["primitive"] for item in contracts) else "FOUND"
            return {"status": status, "api_id": api_id, "contracts": contracts}

        api_tool = AgentTool("inspect_api_contract",
            "Look up a trigger's backend API ID and return its canonical signature, input/output and pre/postconditions.",
            {"type": "object", "properties": {"api_id": {"type": "string"}},
             "required": ["api_id"], "additionalProperties": False}, inspect_api_contract)
        return self.tool_adapter.get_agent_tools() + [
            analyze_tool,
            search_tool,
            api_tool,
            finish_tool
        ]

    def _collect_code_files(self) -> dict:
        """Collect all code files created."""
        code_files = {}

        if self.src_dir.exists():
            for file_path in self.src_dir.rglob("*.tsx"):
                rel_path = str(file_path.relative_to(self.output_dir))
                code_files[rel_path] = file_path.read_text()
            for file_path in self.src_dir.rglob("*.ts"):
                rel_path = str(file_path.relative_to(self.output_dir))
                code_files[rel_path] = file_path.read_text()

        return code_files

    def run(self, task: dict, console=None, max_turns: int = None) -> dict:
        """Run the implementation loop."""
        max_turns = self.max_turns if max_turns is None else max_turns
        self.implementation_complete = False
        self.code_files = {}

        try:
            status = "EXHAUSTED"
            error_message = f"Reached maximum turns ({max_turns})"
            self.start(task)
            for _ in range(max_turns):
                message = self.step()
                if not message.tool_calls:
                    status = "INCOMPLETE"
                    error_message = "Agent stopped before finish_implementation"
                    break
                self.execute_tools(message)
                if self.implementation_complete:
                    return {"status": "COMPLETE", "code_files": self.code_files, "fix_attempts": self.fix_attempts}
            changed = {path: self.file_tools.path(path).read_text(encoding="utf-8")
                       for path in sorted(self.file_tools.changed_paths)}
            return {
                "status": status,
                "error": error_message,
                "code_files": changed,
                "fix_attempts": self.fix_attempts
            }

        except Exception as error:
            import traceback
            return {
                "status": "ERROR",
                "error": str(error),
                "traceback": traceback.format_exc()
            }
