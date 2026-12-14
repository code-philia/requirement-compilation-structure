"""Backend implementation agent based on API primitives."""

import json
from pathlib import Path
from infrastructure.stages.obligations import BACKEND_RULES, schema_context, schema_inventory
from infrastructure.config import load_compiler_config
from infrastructure.stages.backend.primitive_links import reference_local_contracts
from infrastructure.shared.agent import AgentTool, BaseAgent, AgentLoopExhausted
from infrastructure.shared.agent.context import implementation_sources, inline_sources, suite_source_index
from infrastructure.shared.agent.implementation_prompt import IMPLEMENTATION_WORKFLOW
from infrastructure.shared.agent.npm_tools import npm_dependency_tool
from infrastructure.shared.agent.tools import FileTools
from infrastructure.shared.agent.files import editable_application_path
from infrastructure.shared.project.authentication import protected_api_contract
from infrastructure.shared.tools import (
    create_file_tools_for_agent,
    ToolDefinition,
    ToolParameter
)


IMPLEMENTATION_PROMPT = BACKEND_RULES + """
Implement the assigned backend primitives in the generated application. Follow their route
signatures, request and response contracts, preconditions and postconditions. Keep database
reads and writes aligned with each primitive's obligations and wire its declared callees.

- Treat published designs as read-only. Report incompatible constraints in the summary.
- Read related_design and related_implementation before changing existing functions. Reuse existing
  implementations and preserve all related consumers' contracts and pre/postconditions. Apply
  incremental edits and update affected call sites in the same batch.
- Follow each confirmed reference according to its usage. Preserve shared read and write conventions,
  and apply an extension at the existing operation's entry point with its original route and identity.
- Trace the existing route registration, handlers and database client first. Extend the
  business module that owns the behavior. If a new module is needed, name it by its role.
- For each API primitive, wire its actual HTTP entry point to the declared DB-access
  primitives. Implement preconditions before mutations and return the required results
  or errors. Preserve the transaction boundary when several writes must succeed together.
- Register the complete method and URL from primitive.signature. For example, a primitive
  with GET /api/items requires /api/items when passing the Express app to createProtectedApi.
  The helper and app.use('/api', requireSession(...)) do not add a prefix to other routes.
  When using an Express router mounted under a prefix, the mount and child path must
  together produce the primitive's full public URL. Use Express syntax :id for parameters.
- For each DB-access primitive, trace the query projection, predicates and mutations to
  its declared fields. Reuse the same helper for shared callees when their contracts match.
  Check scoped authorization before data access; preserve membership and ownership predicates
  when reusing a query. Use inspect_db_entity for canonical keys and constraints.
- Use parameterized queries and validate inputs at the boundary. In particular, narrow a
  single Express path parameter to a string before passing it to a query helper.
- Read the schema and database client as evidence. Put new query helpers in writable API
  or service modules. Leave database-owned SQL, frontend code and workspace build configuration
  to their respective stages.
- Use http_test_sources for fixtures and expectations. For larger suites use http_test_index
  to read the actual assertions and setup by range, including rejection paths. Case titles alone
  cannot establish behavior. If a test was revised during repair, read the updated file.
  Test files and compiler-owned test helpers remain read-only across implementation rounds.
  Preserve their files and imports.
- Submit the current edits with finish_implementation for host validation. In a
  repair batch, start from the reported paths and errors and submit once the edits are
  ready. Use check_backend_types only when a missing diagnostic blocks the repair.
""" + IMPLEMENTATION_WORKFLOW


class BackendImplementationAgent(BaseAgent):
    """Agent for implementing backend code with flexible architecture."""

    compact_history = True

    def __init__(self, requirement_id: str, primitives: list, schema: dict,
                 output_dir: Path, *, max_turns: int | None = None, check_types=None,
                 source_context=None, design_links=None,
                 defer_checks=False, **options):
        """Initialize implementation agent.

        Args:
            requirement_id: Requirement ID (for tracking only)
            primitives: List of API primitives to implement
            schema: Database schema
            output_dir: Output directory (project root)
            max_turns: Maximum implementation iterations
        """
        super().__init__(**options)
        self.requirement_id = requirement_id
        self.primitives = primitives
        self.schema = schema
        self.output_dir = output_dir
        self.max_turns = load_compiler_config().agent_max_turns if max_turns is None else max_turns
        self.check_types = check_types
        self.source_only = False
        self.source_context = source_context or {}
        self.design_links = design_links
        self.defer_checks = defer_checks

        self.implementation_complete = False
        self.code_files = {}
        self.tool_adapter = None

    def build_system_prompt(self) -> str:
        return IMPLEMENTATION_PROMPT

    def build_user_prompt(self, task: dict) -> dict:
        """Build implementation task prompt."""
        file_scope = self.file_tools.scope_state()
        existing_files = file_scope.pop("existing_files")
        source = dict(self.source_context)
        if related := source.get("related_design"):
            source["related_design"] = reference_local_contracts(related, self.primitives, "primitives")
        prompt = {
            **schema_context("database_schema", schema_inventory(self.schema, self.source_context, self.primitives)),
            "task": f"Implement backend APIs for {self.source_context.get('name') or self.requirement_id}",
            "requirement_id": self.requirement_id,
            "requirement_source": source,
            "primitives": self.primitives,
            "file_scope": file_scope,
            "existing_files": {path: {"writable": self.file_tools.can_write(path)}
                               for path in existing_files},
            "current_sources": implementation_sources(self.file_tools, (
                "backend/src/api/register.ts", "backend/src/api/endpoint.ts",
                "backend/src/api/types.ts", "backend/src/api/protected.ts",
                "backend/src/app.ts", "backend/src/server.ts", "backend/src/auth-extensions.ts",
                "backend/src/db/client.ts", "backend/src/auth/authorization-matrix.generated.ts",
            ), task),
        }

        if task:
            prompt["implementation_task"] = task
            if task.get("http_tests"):
                prompt["http_test_sources"] = inline_sources(
                    self.file_tools, task["http_tests"], field="http_test_sources", limit=16000)
                if index := suite_source_index(self.file_tools, task["http_tests"]):
                    prompt["http_test_index"] = index
        if self.source_context.get("authorization_matrix"):
            helper = protected_api_contract(self.output_dir)["enabled"]
            prompt["authorization_integration"] = (
                "Read backend/src/auth/authorization-matrix.generated.ts first. For each business route controlled "
                "by the source matrix, enforce matrixPolicy with a trusted server-side principal. "
                + ("Use api.authorized(method, path, matrixPolicy(resource, action), handler). " if helper else
                   "Wire the matrix resolver to source-defined identity in the route middleware. "
                   "The predefined session and protected API helper are unavailable. ")
                + "Use the primitive's matrix "
                "resource/action when supplied. Never replace the matrix with local grants, username checks, "
                "or roles inferred from tests. If policies require record-level scope, explicitly use "
                "matrixPolicy(resource, action, { scoped: true }) and scope.allows with trusted owner, unit and "
                "assignee facts on every returned or mutated record. For creates, validate proposed facts "
                "server-side. For updates, check both existing and changed security-relevant facts in the mutation "
                "transaction. Session-only and public routes require source evidence for that classification. "
                "A local database design summary cannot narrow or replace global role grants."
            )
        return prompt

    def build_tools(self) -> list:
        """Build tools using unified tool system."""
        # Create FileTools instance
        file_tools = FileTools(
            output=self.output_dir,
            scope=['backend'],
            files={"package.json", "package-lock.json"},
            requirements=[self.requirement_id],
            stage='backend_implementation',
            allow_write=lambda path: path.startswith("backend/src/") and editable_application_path(self.output_dir, path),
            discovery=True
        )
        self.file_tools = file_tools

        # Use unified tool system
        self.tool_adapter = create_file_tools_for_agent(file_tools)

        # Define finish_implementation tool
        def finish_handler(summary: str):
            if self.check_types is not None and not self.defer_checks:
                result = self.check_types()
                if result["returncode"]:
                    self.last_diagnostics = result["output"]
                    return {"status": "NEEDS_REPAIR", "diagnostics": self.last_diagnostics,
                            "next_action": "Read the reported locations together and apply local fixes before finishing again."}
            # Collect all written code files
            self.code_files = self.collect_code_files()

            self.submission_summary = summary
            self.implementation_complete = True
            return {
                "status": "complete",
                "summary": summary,
                "primitives_implemented": len(self.primitives),
            }

        finish_tool_def = ToolDefinition(
            name="finish_implementation",
            description=("Submit the backend implementation for host validation." if self.defer_checks else
                         "Typecheck and submit the backend implementation. On NEEDS_REPAIR, fix the reported diagnostics and call again."),
            category="completion",
            handler=finish_handler,
            parameters=[
                ToolParameter(
                    name="summary",
                    type="string",
                    description="Brief summary of what was implemented",
                    required=True
                )
            ],
            examples=[
                {
                    "description": "Complete implementation",
                    "arguments": {
                        "summary": "Implemented 3 API endpoints with database access"
                    }
                }
            ]
        )

        # Register finish tool in adapter's local registry
        self.tool_adapter.registry.register(finish_tool_def)

        # Get all tools (file tools + finish tool)
        tools = self.tool_adapter.get_agent_tools()
        if not self.source_only:
            tools.append(npm_dependency_tool(self.output_dir, "backend"))

        def inspect_db_entity(entity: str):
            if entity not in self.schema["entities"]:
                raise ValueError(f"Unknown database entity {entity!r}; use a name from database_schema")
            return {"entity": entity, "definition": self.schema["entities"][entity]}

        tools.append(AgentTool("inspect_db_entity",
            "Read one canonical database entity, including fields, keys, references and constraints.",
            {"type": "object", "properties": {"entity": {"type": "string"}},
             "required": ["entity"], "additionalProperties": False}, inspect_db_entity))
        if self.check_types is not None:
            def check_backend_types():
                result = self.check_types()
                return {"returncode": result["returncode"], "diagnostics": result["output"]}

            tools.append(AgentTool("check_backend_types",
                "Run the workspace backend TypeScript check and return diagnostics without submitting the requirement.",
                {"type": "object", "properties": {}, "additionalProperties": False}, check_backend_types))
        if self.design_links:
            tools.extend(self.design_links.tools(self.requirement_id, allow_updates=False))
        return tools

    def collect_code_files(self) -> dict:
        """Collect all TypeScript files in backend/src directory."""
        code_files = {}
        backend_src = self.output_dir / "backend/src"

        if backend_src.exists():
            for file_path in backend_src.rglob("*.ts"):
                relative_path = file_path.relative_to(self.output_dir)
                try:
                    code_files[str(relative_path)] = file_path.read_text(encoding='utf-8')
                except Exception:
                    pass

        return code_files

    def run(self, task: dict, console=None, max_turns: int = None, *, resume: bool = False) -> dict:
        """Run implementation process.

        Args:
            task: Implementation task
            console: Optional console for progress
            max_turns: Override max_turns
            resume: Append host validation feedback and continue the current conversation

        Returns:
            Implementation status and changed files for host validation
        """
        if max_turns is None:
            max_turns = self.max_turns
        self.implementation_complete = False
        self.code_files = {}
        self.last_diagnostics = ""

        if console:
            console.show(
                f"Backend Implementation | {self.requirement_id}",
                f"Implementing {len(self.primitives)} API primitives"
            )

        try:
            self.run_loop(task, max_turns=max_turns, resume=resume)
        except AgentLoopExhausted as error:
            if not self.implementation_complete:
                return {
                    "status": "INCOMPLETE",
                    "error": str(error),
                    "diagnostics": self.last_diagnostics,
                    "changed_files": sorted(self.file_tools.changed_paths),
                }

        result = {
            "status": "COMPLETE",
            "requirement_id": self.requirement_id,
            "primitives_implemented": len(self.primitives),
            "code_files": list(self.code_files.keys()),
            "changed_files": sorted(self.file_tools.changed_paths),
            "summary": self.submission_summary,
        }

        if console:
            console.show(
                f"Backend Implementation Complete | {self.requirement_id}",
                f"Implemented {len(self.primitives)} APIs"
            )

        return result

    def run_loop(self, input: dict, *, max_turns: int | None = None, tool_choice: str | dict = "auto",
                 resume: bool = False):
        """Execute implementation loop until finish_implementation is called."""
        max_turns = self.max_turns if max_turns is None else max_turns
        if resume:
            if not self.messages:
                raise RuntimeError("Start backend implementation before resuming it")
            self.messages.append({"role": "user", "content": self._repair_message(input)})
        else:
            self.start(input)
        idle = 0
        for turn in range(max_turns):
            if self.implementation_complete:
                return

            message = self.step(tool_choice=tool_choice)

            if not message.tool_calls:
                idle += 1
                if idle >= 2:
                    raise AgentLoopExhausted("Implementation agent stopped without calling finish_implementation")
                self.messages.append({"role": "user", "content":
                    "Continue with native tools: batch the remaining edits, or call finish_implementation for typecheck feedback."})
                continue

            idle = 0
            results = self.execute_tools(message)

            if self.implementation_complete:
                if (message.tool_calls[-1].function.name == "finish_implementation"
                        and all(json.loads(record["content"])["ok"] for record in results)):
                    return
                self.implementation_complete = False
                self.messages.append({"role": "user", "content":
                    "Resolve failed edits and make finish_implementation the last call in the batch."})

        raise AgentLoopExhausted(
            f"Implementation loop reached maximum {max_turns} turns"
        )

    def _repair_message(self, feedback: dict) -> str:
        message = (
            "LATEST HOST VALIDATION FAILURE — address this before submitting again.\n"
            "Continue the current implementation using the investigation and edits above. "
            "Read a file again only if you need missing or updated evidence. "
            "Make the relevant backend corrections and call finish_implementation.\n\n"
            + json.dumps(feedback, ensure_ascii=False, separators=(",", ":"))
        )
        if feedback.get("type") != "http_test_error":
            return message

        cases = feedback.get("failed_cases", [])
        if cases:
            from infrastructure.stages.frontend.backend_api_sources import BackendApiSources
            locations = BackendApiSources(self.output_dir)
            evidence = locations.context([{"requirement_id": self.requirement_id, "primitive": primitive}
                                          for primitive in self.primitives])
            message += "\nCurrent route and DB source locations: " + json.dumps(
                evidence["primitives"], ensure_ascii=False, separators=(",", ":"))
            budget = 6000
            for ref, excerpt in evidence["excerpts"].items():
                text = str(excerpt)[:min(1600, budget)]
                message += f"\n{ref} (excerpt):\n{text}"
                budget -= len(text)
                if not budget:
                    break
        remaining = 10_000 if cases else 16_000
        workspace = self.output_dir.resolve()
        files = feedback.get("http_tests", [])
        tools = getattr(self, "file_tools", None)
        targets = [(case["file"], case["line"]) for case in cases if case["file"] in files]
        for relative, line in dict.fromkeys(targets or [(name, None) for name in files]):
            path = workspace / relative
            try:
                if not path.resolve().is_relative_to(workspace):
                    continue
                with path.open(encoding="utf-8") as source:
                    if line:
                        from itertools import islice
                        content = "".join(islice(source, max(0, line - 3), line + 40))[:3500]
                    else:
                        content = source.read(remaining + 1)
            except (OSError, UnicodeError):
                continue
            # An exact excerpt in the pinned suite needs only a line pointer.
            # Check the actual current text because the test author can revise it.
            pinned = tools.supplied_contents.get(relative) if tools else None
            if pinned is not None:
                if line:
                    pinned = "".join(pinned.splitlines(keepends=True)[max(0, line - 3):line + 40])[:3500]
                if content and pinned == content and (line or len(content) <= remaining):
                    where = f" at line {line}" if line else ""
                    message += f"\nUnchanged test source already supplied in http_test_sources[{relative}]{where}."
                    continue
            location = f"{relative}:{line}, excerpt" if line else relative
            message += f"\n\nRead-only HTTP test source ({location}):\n{content[:remaining]}"
            if len(content) > remaining:
                message += "\n[Test source truncated. Use read_file if more lines are needed.]"
            remaining -= min(len(content), remaining)
            if not remaining:
                break
        return message
