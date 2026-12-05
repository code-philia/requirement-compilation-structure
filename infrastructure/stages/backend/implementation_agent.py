"""Backend implementation agent based on API primitives."""

import json
from pathlib import Path
from infrastructure.shared.agent import BaseAgent, AgentLoopExhausted
from infrastructure.shared.agent.tools import FileTools
from infrastructure.stages.backend.obligation_verifier import verify_all_obligations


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

## Tools Available

- `read_file`: Read existing code
- `write_file`: Write new files
- `edit_file`: Modify existing files
- `finish_implementation`: Mark implementation complete (triggers obligation verification)

## Critical Rules

1. **Never invent obligations**: Only read/write fields explicitly specified
2. **Satisfy ALL obligations**: Missing even one field is a failure
3. **Follow existing patterns**: Read similar code to understand project conventions
4. **Type safety**: Ensure TypeScript types match schema
5. **Error handling**: Handle all error cases gracefully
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

    def build_system_prompt(self) -> str:
        return IMPLEMENTATION_PROMPT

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
        """Build tools for file manipulation and completion."""
        # Use FileTools for backend directory access
        file_tools = FileTools(
            output=self.output_dir,
            scope=['backend'],
            requirements=[self.requirement_id],
            stage='backend_implementation',
            discovery=True
        )

        tools = file_tools.tools()

        # Add finish_implementation tool
        def finish_handler(summary: str):
            self.implementation_complete = True

            # Collect all written code files
            self.code_files = self._collect_code_files()

            # Verify obligations (TODO: currently placeholder, always returns True)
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

        from infrastructure.shared.agent import AgentTool
        finish_tool = AgentTool(
            "finish_implementation",
            "Complete implementation after all primitives are implemented and obligations are satisfied.",
            {
                "type": "object",
                "properties": {
                    "summary": {
                        "type": "string",
                        "description": "Summary of what was implemented"
                    }
                },
                "required": ["summary"],
                "additionalProperties": False
            },
            finish_handler
        )

        tools.append(finish_tool)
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
