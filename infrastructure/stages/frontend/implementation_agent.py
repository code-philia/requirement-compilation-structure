"""Frontend Implementation Agent with global error analysis.

Provides comprehensive error analysis, global search, and batch fix capabilities.
"""

import subprocess
from pathlib import Path
from typing import List, Optional
from infrastructure.shared.agent import BaseAgent, AgentTool
from infrastructure.shared.agent.implementation_prompt import IMPLEMENTATION_WORKFLOW
from infrastructure.shared.agent.tools import FileTools
from .error_analyzer import TypeScriptErrorAnalyzer


FRONTEND_IMPLEMENTATION_PROMPT = """
Implement the assigned frontend requirement from its page, element and trigger primitives.
Wire the route, interactive controls, state and backend calls so the user can complete the
specified flow. Preserve the existing app shell, navigation and shared components.

- Follow the project's visual language and use existing components. Use supplied UI
  references for layout, hierarchy and visible states. Keep controls accessible and
  usable on narrow and wide screens.
- Start with the element tree and each element's data, user_read and user_write.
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
                 api_contracts=None, design_warnings=None, **options):
        """Initialize frontend implementation agent.

        Args:
            requirement_id: Requirement ID
            ui_elements: UI elements dict
            triggers: Triggers dict
            pages: Pages dict
            output_dir: Output directory
            arc_dir: Arc directory for loading images
            requirement: Original requirement dict (for images)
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

        # Load compressed images for UI references
        from infrastructure.stages.requirements.images import read_compressed
        self.compressed_images = read_compressed(arc_dir) if arc_dir else {}

    def build_system_prompt(self) -> str:
        return FRONTEND_IMPLEMENTATION_PROMPT

    def build_user_prompt(self, task: dict) -> dict:
        """Build implementation task prompt."""
        elements_by_type = {}
        for elem in self.ui_elements.values():
            elem_type = elem.get("type", "unknown")
            elements_by_type[elem_type] = elements_by_type.get(elem_type, 0) + 1

        triggers_by_event = {}
        for trigger in self.triggers.values():
            event = trigger.get("event", "unknown")
            triggers_by_event[event] = triggers_by_event.get(event, 0) + 1

        page_routes = []
        for page in self.pages.values():
            page_routes.append({
                "id": page.get("id"),
                "name": page.get("name"),
                "route": page.get("route"),
                "root": page.get("root")
            })

        prompt = {
            "task": f"Implement frontend for requirement {self.requirement_id}",
            "requirement_id": self.requirement_id,
            "summary": {
                "total_elements": len(self.ui_elements),
                "elements_by_type": elements_by_type,
                "total_triggers": len(self.triggers),
                "triggers_by_event": triggers_by_event,
                "total_pages": len(self.pages),
                "page_routes": page_routes
            },
            "ui_elements": list(self.ui_elements.values()),
            "triggers": list(self.triggers.values()),
            "pages": list(self.pages.values()),
            "scenario_steps": self.scenario_steps,
            "referenced_api_ids": list(self.api_contracts),
        }

        # Add UI reference images if available
        if self.compressed_images and self.requirement:
            from infrastructure.stages.requirements.images import attach_images
            req_images = self.requirement.get("images", {})
            if req_images:
                attachments = attach_images(self.compressed_images, req_images)
                if attachments:
                    prompt["_images"] = attachments
                    prompt["ui_reference_note"] = "Use the matching UI references for layout, hierarchy and visible states."

        if self.design_warnings:
            prompt["design_warnings"] = self.design_warnings
        if task:
            prompt["repair_feedback"] = task
        return prompt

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
