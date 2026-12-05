"""Backend implementation agent based on API primitives."""

import json
from pathlib import Path
from infrastructure.shared.agent import BaseAgent, AgentLoopExhausted
from infrastructure.shared.agent.tools import FileTools
from infrastructure.stages.backend.obligation_verifier import verify_all_obligations
from infrastructure.shared.tools import (
    create_file_tools_for_agent,
    ToolDefinition,
    ToolParameter
)


IMPLEMENTATION_PROMPT = """
# BACKEND IMPLEMENTATION FROM API PRIMITIVES

You are implementing backend APIs based on pre-designed API primitives that specify exact data-flow and control-flow obligations.

## Your Task

Implement backend code for the given API primitives. Each primitive specifies:
- **signature**: HTTP method and path (e.g., "POST /api/auth/login")
- **input/output**: Request/response schemas
- **read/write**: Database fields that MUST be read/written (data-flow obligations)
- **callers/callees**: Who calls this API and what it calls (control-flow obligations)
- **precondition/postcondition**: Business rules

## Implementation Workflow

### Phase 1: Analyze and Design Architecture

**Analyze API patterns** to identify business domains:
- Group APIs by functionality (auth, users, projects, etc.)
- Choose meaningful module names based on business semantics
- **CRITICAL**: Never use requirement IDs (like `requirement-xxx`) as module names

**Example**:
```
APIs: POST /api/auth/login, POST /api/auth/register, GET /api/users/profile
Modules: auth/ (login, register), user-profile/ (profile operations)
```

### Phase 2: Explore Existing Structure

**Use list_files** to understand current organization:
```json
{"glob": "backend/src/**/*", "max_depth": 2, "show_tree": true}
```

Place new modules consistently with existing patterns.

### Phase 3: Implement Code

**File organization** (adapt to existing structure):
- Routes, controllers, services per module
- Example: `backend/src/api/auth/routes.ts`

**Data-Flow Obligations** (CRITICAL):
- Read/write EXACTLY the fields specified in primitives
- Example: `read=["user.username", "user.password_hash"]` → SELECT those exact fields

**Control-Flow Obligations** (CRITICAL):
- Call APIs specified in `callees`

**Code quality**:
- TypeScript with strict types
- Proper error handling
- RESTful conventions
- Parameterized queries (prevent SQL injection)

### Phase 4: Register and Finish

- Integrate modules into main app
- Call `finish_implementation` when complete

## Critical Rules

1. **Use business-meaningful names**: `auth`, `users`, `projects` NOT `requirement-xxx`
2. **Satisfy ALL obligations**: Every read/write field must be honored
3. **Follow existing patterns**: Check current structure before creating files
4. **Type safety**: Ensure TypeScript types match schema
5. **Use correct tool parameters**: `new_content` NOT `content`, `path` NOT `file_path`
"""


class BackendImplementationAgent(BaseAgent):
    """Agent for implementing backend code from API primitives."""

    def __init__(self, requirement_id: str, primitives: list, schema: dict,
                 output_dir: Path, module_id: str, *, max_turns: int = 40, **options):
        """Initialize implementation agent.

        Args:
            requirement_id: Requirement ID
            primitives: List of API primitives to implement
            schema: Database schema
            output_dir: Output directory (project root)
            module_id: Module ID for file organization
            max_turns: Maximum implementation iterations
        """
        super().__init__(**options)
        self.requirement_id = requirement_id
        self.primitives = primitives
        self.schema = schema
        self.output_dir = output_dir
        self.module_id = module_id
        self.max_turns = max_turns

        self.implementation_complete = False
        self.code_files = {}
        self.tool_adapter = None  # Unified tool adapter

    def build_system_prompt(self) -> str:
        """Build system prompt with tool usage guide."""
        base_prompt = IMPLEMENTATION_PROMPT

        # If tool adapter is available, append usage guide
        if self.tool_adapter:
            usage_guide = self.tool_adapter.get_usage_guide_for_prompt()
            return base_prompt + "\n\n" + usage_guide

        return base_prompt

    def build_user_prompt(self, task: dict) -> str:
        """Build implementation task prompt."""
        # Build schema inventory for reference
        schema_inventory = {}
        for name, entity in self.schema["entities"].items():
            fields_detail = {}
            for field_name, field_def in entity["fields"].items():
                fields_detail[field_name] = {
                    "type": field_def["type"],
                    "nullable": field_def["nullable"],
                    "references": field_def.get("references")
                }
            schema_inventory[name] = {
                "description": entity["description"],
                "fields": fields_detail
            }

        prompt = {
            "task": f"Implement backend code for requirement {self.requirement_id}",
            "module_id": self.module_id,
            "module_path": f"backend/src/api/modules/{self.module_id}",
            "primitives": self.primitives,
            "schema_inventory": schema_inventory,
            "project_structure": {
                "routes_file": f"backend/src/api/modules/{self.module_id}/routes.ts",
                "controllers_file": f"backend/src/api/modules/{self.module_id}/controllers.ts",
                "services_file": f"backend/src/api/modules/{self.module_id}/services.ts",
                "register_file": f"backend/src/api/modules/{self.module_id}/register.ts"
            }
        }

        return json.dumps(prompt, ensure_ascii=False, indent=2)

    def build_tools(self) -> list:
        """Build tools using unified tool system."""
        # Create FileTools instance
        file_tools = FileTools(
            output=self.output_dir,
            scope=['backend'],
            requirements=[self.requirement_id],
            stage='backend_implementation',
            discovery=True
        )

        # Use unified tool system
        self.tool_adapter = create_file_tools_for_agent(file_tools)

        # Define finish_implementation tool
        def finish_handler(summary: str):
            self.implementation_complete = True

            # Collect all written code files
            self.code_files = self._collect_code_files()

            # Verify obligations
            verification = verify_all_obligations(
                self.code_files,
                self.primitives,
                self.schema
            )

            if not verification["satisfied"]:
                raise ValueError(
                    f"Obligation verification failed:\n"
                    f"{json.dumps(verification, indent=2)}\n"
                    f"Fix the implementation to satisfy all obligations."
                )

            return {
                "status": "complete",
                "summary": summary,
                "primitives_implemented": len(self.primitives),
                "verification": verification
            }

        finish_tool_def = ToolDefinition(
            name="finish_implementation",
            description="Mark implementation complete after all code is written and verified.",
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

        return tools

    def _collect_code_files(self) -> dict:
        """Collect all code files in the module directory."""
        code_files = {}
        module_dir = self.output_dir / "backend/src/api/modules" / self.module_id

        if module_dir.exists():
            for file_path in module_dir.rglob("*.ts"):
                relative_path = file_path.relative_to(self.output_dir)
                try:
                    code_files[str(relative_path)] = file_path.read_text(encoding='utf-8')
                except Exception:
                    pass

        return code_files

    def run(self, task: dict, console=None, max_turns: int = None) -> dict:
        """Run implementation process.

        Args:
            task: Implementation task
            console: Optional console for progress
            max_turns: Override max_turns

        Returns:
            Implementation result with status and verification
        """
        if max_turns is None:
            max_turns = self.max_turns

        if console:
            console.show(
                f"Backend Implementation | {self.requirement_id}",
                f"Implementing {len(self.primitives)} API primitives"
            )

        try:
            self.start(task)
            self.run_loop(max_turns=max_turns)
        except AgentLoopExhausted:
            if not self.implementation_complete:
                return {
                    "status": "INCOMPLETE",
                    "error": f"Implementation loop exhausted after {max_turns} turns"
                }

        result = {
            "status": "COMPLETE",
            "requirement_id": self.requirement_id,
            "primitives_implemented": len(self.primitives),
            "code_files": list(self.code_files.keys())
        }

        if console:
            console.show(
                f"Backend Implementation Complete | {self.requirement_id}",
                f"Implemented {len(self.primitives)} APIs"
            )

        return result

    def run_loop(self, *, max_turns: int):
        """Execute implementation loop until finish_implementation is called."""
        for turn in range(max_turns):
            if self.implementation_complete:
                return

            message = self.step()

            if not message.tool_calls:
                raise AgentLoopExhausted(
                    f"Implementation agent stopped without calling finish_implementation at turn {turn+1}"
                )

            self.execute_tools(message)

            if self.implementation_complete:
                return

        raise AgentLoopExhausted(
            f"Implementation loop reached maximum {max_turns} turns"
        )
