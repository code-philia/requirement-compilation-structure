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

## Implementation Requirements

### 1. File Organization
- Routes: `backend/src/api/modules/{module_id}/routes.ts`
- Controllers: `backend/src/api/modules/{module_id}/controllers.ts`
- Services: `backend/src/api/modules/{module_id}/services.ts`
- Register: `backend/src/api/modules/{module_id}/register.ts`

### 2. Data-Flow Obligations
**CRITICAL**: You MUST read/write exactly the fields specified in primitives.

Example:
```typescript
// Primitive specifies: read=["user.username", "user.password_hash"]
// You MUST query these exact fields:
const user = await db.query('SELECT username, password_hash FROM user WHERE username = ?', [username]);
```

**Never**:
- Skip reading/writing required fields
- Read/write fields not in obligations (unless for internal logic, then document why)

### 3. Control-Flow Obligations
**CRITICAL**: Respect caller/callee relationships.

If primitive specifies `callees: ["api-auth-session"]`, your implementation MUST call that API.

### 4. Code Style
- Use TypeScript with strict types
- Use async/await for database operations
- Use proper error handling
- Follow RESTful conventions
- Keep functions focused and testable

### 5. Database Access
- Use the provided `db` client from `backend/src/db/client.ts`
- Use parameterized queries to prevent SQL injection
- Handle transaction boundaries properly

## Workflow

1. Read existing code structure to understand patterns
2. For each primitive, implement:
   - Route handler
   - Controller logic
   - Service layer (if needed)
   - Database queries
3. Register routes in `register.ts`
4. Ensure all obligations are satisfied
5. Call `finish_implementation` when complete

## Tools Available and Usage Examples

### read_file - Read a file's contents
```json
{
  "path": "backend/src/app.ts",
  "start_line": 1,
  "end_line": 50
}
```

### list_files - List files in a directory
```json
{
  "path": "backend/src/api/modules"
}
```

### search_files - Search for text in files
```json
{
  "path": "backend/src",
  "pattern": "registerModuleApis"
}
```

### edit_file - Create or modify files
**CRITICAL**: Use correct parameter names!

**Create a new file**:
```json
{
  "path": "backend/src/api/modules/{module_id}/routes.ts",
  "operation": "create",
  "new_content": "import express from 'express';\n..."
}
```

**Replace text in existing file**:
```json
{
  "path": "backend/src/api/modules/{module_id}/routes.ts",
  "operation": "replace",
  "old_content": "// exact text to replace",
  "new_content": "// new text"
}
```

**Append to file**:
```json
{
  "path": "backend/src/api/modules/{module_id}/routes.ts",
  "operation": "append",
  "new_content": "\n// additional content"
}
```

**Prepend to file**:
```json
{
  "path": "backend/src/api/modules/{module_id}/routes.ts",
  "operation": "prepend",
  "new_content": "// header content\n"
}
```

### finish_implementation - Mark implementation complete
```json
{
  "summary": "Implemented 3 API endpoints with database access"
}
```

## Critical Tool Usage Rules

1. **Parameter names are exact**:
   - Use `new_content` NOT `content`
   - Use `old_content` NOT `old_string`
   - Use `path` NOT `file_path`

2. **Operation types**:
   - `create`: Create new file (path must not exist)
   - `replace`: Replace exact text span in existing file (requires `old_content`)
   - `append`: Add to end of file
   - `prepend`: Add to beginning of file

3. **For replace operations**:
   - `old_content` must be copied EXACTLY from the file
   - Must be unique (appears only once in file)
   - Include enough context to be unique

## Critical Rules

1. **Never invent obligations**: Only read/write fields explicitly specified
2. **Satisfy ALL obligations**: Missing even one field is a failure
3. **Follow existing patterns**: Read similar code to understand project conventions
4. **Type safety**: Ensure TypeScript types match schema
5. **Error handling**: Handle all error cases gracefully
6. **Use correct tool parameters**: Double-check parameter names before calling tools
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
