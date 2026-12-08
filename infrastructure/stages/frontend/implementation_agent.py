"""Frontend Implementation Agent with global error analysis.

Provides comprehensive error analysis, global search, and batch fix capabilities.
"""

import json
import subprocess
from pathlib import Path
from typing import List, Dict, Optional
from infrastructure.shared.agent import BaseAgent, AgentTool
from infrastructure.shared.agent.tools import FileTools
from .error_analyzer import TypeScriptErrorAnalyzer, ErrorCluster


# Enhanced prompt with global analysis instructions
FRONTEND_IMPLEMENTATION_PROMPT = """
# FRONTEND IMPLEMENTATION WITH GLOBAL ERROR ANALYSIS

You are implementing React frontend components based on UI and Trigger primitives.
You have access to ADVANCED ERROR ANALYSIS tools that provide comprehensive fix strategies.

{ui_reference_instructions}

## CRITICAL: Complete Application Structure

**IMPORTANT**: You are building a complete, functional web application, not just isolated pages.

### Application Architecture Requirements:

1. **Navigation Menu (REQUIRED)**:
   - If you see multiple business pages (customers, orders, users, settings, etc.), you MUST implement navigation
   - Create an Application Layout component that wraps all pages
   - Render a navigation menu (sidebar or top bar) with links to all major pages
   - Use the `appMenu` data from navigation.ts (if it exists)
   - DO NOT create pages without providing a way for users to navigate between them

2. **Home/Dashboard Page**:
   - If implementing a "workbench", "home", or "dashboard" page:
     * It should NOT be just a welcome message
     * Include cards or links to main business modules
     * Provide quick access to common functions
     * Show relevant summary information or shortcuts
   - Reference UI screenshots to understand what should be displayed

3. **Layout Components**:
   - Check if `appMenu` or `appRoutes` exist in navigation.ts
   - If they exist but no Layout uses them, CREATE a Layout component in application.tsx
   - Use Arco Design Layout, Sider, and Menu components
   - Ensure consistent navigation across all pages

4. **Refer to UI Screenshots**:
   - If UI reference images are provided, study them carefully
   - Replicate the navigation structure shown in screenshots
   - Match the overall layout pattern (sidebar, top nav, etc.)
   - Implement the visual hierarchy you see in the references

### Common Patterns to Implement:

**Pattern 1: Sidebar Navigation**
```tsx
<Layout>
  <Layout.Sider>
    <Menu>
      {{appMenu.map(item => (
        <Menu.Item><Link to={{...}}>{{item.label}}</Link></Menu.Item>
      ))}}
    </Menu>
  </Layout.Sider>
  <Layout.Content>
    <Routes>...</Routes>
  </Layout.Content>
</Layout>
```

**Pattern 2: Dashboard with Quick Links**
```tsx
<div className="dashboard">
  <h1>Welcome</h1>
  <div className="quick-links">
    <Card><Link to="/customers">Customer Management</Link></Card>
    <Card><Link to="/orders">Order Management</Link></Card>
    ...
  </div>
</div>
```

## Implementation Workflow

### Phase 1: Explore Structure
Use list_files to understand frontend/src organization.

### Phase 2: Implement Components
Generate React components, hooks, and pages based on primitives.

## CRITICAL: TypeScript Type Safety

**NEVER use dangerous type assertions that bypass type checking:**

❌ **FORBIDDEN**:
- `as unknown as SomeType` - Completely bypasses type checking
- `as any` - Disables all type safety
- `@ts-ignore` or `@ts-expect-error` without fixing the underlying issue

✅ **CORRECT**:
- Use proper TypeScript types that match the actual function signatures
- If Arco Design Form expects `(values: FormData) => void`, use that type
- If event handlers need `FormEvent`, declare the parameter correctly
- Read library documentation to understand correct event handler signatures

**Example - Form onSubmit**:
```tsx
// ❌ WRONG - will break at runtime
const handleSubmit = (e: FormEvent) => {{
  e.preventDefault();
  // ...
}};
<Form onSubmit={{handleSubmit as unknown as () => void}}>

// ✅ CORRECT - check Arco Form's actual onSubmit type
// Option 1: Match the library's signature
const handleSubmit = (values: FormData) => {{
  // Form already prevented default
  // ...
}};
<Form onSubmit={{handleSubmit}}>

// Option 2: Use the library's form validation
<Form onSubmit={{(values) => {{
  // values are validated by Form
}}}}>
```

**Why this matters**:
- TypeScript build will pass but runtime will FAIL
- `event.preventDefault()` will throw "is not a function" if event is undefined
- These bugs won't be caught until users click buttons

### Phase 3: Verify Build
Use analyze_build_errors to get comprehensive error analysis.

### Phase 4: Global Analysis & Batch Fix (CRITICAL)
When errors are found:

**DO NOT fix errors one-by-one!** This creates inconsistency loops.

**INSTEAD:**

1. **Call analyze_build_errors**
   - Returns error clusters grouped by category
   - Provides batch fix strategy for each cluster
   - Shows all affected files

2. **For Each Error Cluster:**

   a) **Global Search Phase:**
      - Use global_search to find ALL occurrences of problematic symbols
      - Read ALL affected files (not just one)
      - Understand the full scope of the problem

   b) **Batch Fix Phase:**
      - Create ONE comprehensive fix that addresses ALL related errors
      - Fix all occurrences of a symbol together
      - Update ALL affected files in coordinated edits

   c) **Verification:**
      - Re-run analyze_build_errors
      - Confirm errors are eliminated, not just moved

3. **Example: Naming Inconsistency**
   ```
   ❌ WRONG approach:
   - See error "setFilterField not found" at line 191
   - Fix line 191
   - Build again
   - See new error at line 149
   - Fix line 149
   - ... infinite loop

   ✅ CORRECT approach:
   - Call global_search("setFilterField")
   - Find it appears at lines 66, 149, 191
   - Also search "setFieldFilter"
   - Understand: inconsistent naming across 3 locations
   - Create ONE fix: rename all to "setFieldFilter"
   - Apply fix to all 3 locations at once
   - Build succeeds
   ```

4. **Example: Missing Exports**
   ```
   ✅ CORRECT approach:
   - Analyze shows 3 symbols need export
   - Read the file containing all 3
   - Add ALL 3 exports in ONE file edit
   - Not 3 separate edits
   ```

## Tools Available

### analyze_build_errors()
Returns comprehensive error analysis:
- Error clusters grouped by category
- Batch fix strategy for each cluster
- List of all affected files
- Priority ordering

### global_search(pattern, file_types)
Search for a pattern across ALL frontend files:
- Finds every occurrence
- Shows file path and line number
- Use BEFORE attempting fixes

### batch_replace(file, replacements)
Replace multiple patterns in one file at once:
- Takes list of (old, new) pairs
- Applies all replacements together
- Atomic operation

## Critical Principles

1. **NEVER** fix one error without checking for related errors
2. **ALWAYS** use global_search before fixing naming/reference errors
3. **ALWAYS** read ALL affected files before creating fix
4. **ALWAYS** apply related fixes in ONE batch operation
5. **VERIFY** after each batch fix that errors are resolved

## When to Finish

Call finish_implementation when:
- All features implemented
- Build succeeds with zero errors
- Or maximum turns reached with basic structure complete
"""


class FrontendImplementationAgent(BaseAgent):
    """Frontend agent with global error analysis and batch fix capabilities."""

    def __init__(self, requirement_id: str, ui_elements: dict, triggers: dict,
                 pages: dict, output_dir: Path, arc_dir: Path = None,
                 requirement: dict = None, *, max_turns: int = 50, **options):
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
        self.max_turns = max_turns

        self.frontend_dir = output_dir / "frontend"
        self.src_dir = self.frontend_dir / "src"

        self.implementation_complete = False
        self.code_files = {}
        self.tool_adapter = None
        self.error_analyzer = TypeScriptErrorAnalyzer(self.frontend_dir)

        # Track fix attempts to prevent infinite loops
        self.error_history = []
        self.fix_attempts = 0

        # Load compressed images for UI references
        from infrastructure.stages.requirements.images import read_compressed
        self.compressed_images = read_compressed(arc_dir) if arc_dir else {}

    def build_system_prompt(self) -> str:
        """Build system prompt with global analysis instructions."""
        # Check if we have UI reference images
        ui_reference_instructions = ""
        if self.compressed_images and self.requirement:
            from infrastructure.stages.requirements.images import attach_images
            req_images = self.requirement.get("images", {})
            if req_images:
                attachments = attach_images(self.compressed_images, req_images)
                if attachments:
                    ui_reference_instructions = f"""
## 🎨 UI REFERENCE SCREENSHOTS

This requirement includes {len(attachments)} UI reference screenshot(s).

**CRITICAL IMPLEMENTATION GUIDANCE:**

1. **Study the Screenshots First**
   - Carefully examine the layout, components, and visual hierarchy
   - Identify all UI components visible in the screenshots
   - Note the styling, spacing, colors, and alignment
   - **PAY ATTENTION to navigation menus, sidebars, and overall application layout**

2. **Replicate the Complete Structure**
   - If screenshots show a sidebar navigation, implement it in application.tsx
   - If screenshots show a top navigation bar, implement it
   - If screenshots show breadcrumbs or page headers, implement them
   - DO NOT only implement the page content and ignore the navigation shell

3. **Replicate with Arco Design**
   - Use appropriate Arco Design components that match what you see
   - Match the component structure and hierarchy from the screenshots
   - Preserve the visual layout and styling as much as possible

4. **Component Selection Strategy**
   - Navigation → use Arco Layout.Sider + Menu for sidebar navigation
   - Navigation → use Arco Menu (mode="horizontal") for top navigation
   - Table → use Arco Table with appropriate columns
   - Form → use Arco Form with Form.Item for each field
   - Buttons → use Arco Button with correct type/style
   - Inputs → use Arco Input, Input.Search, Select, DatePicker, etc.
   - Layout → use Arco Layout, Card, Space for structure

5. **Read Arco Documentation**
   - Use search_files to find relevant Arco component docs in references/arco/
   - Read references/arco/components/<ComponentName>.md for usage patterns
   - Check references/arco/api/2.66.18/ for exact TypeScript definitions

6. **Implementation Principles**
   - Create components that look and behave like the screenshots
   - Match visual styling (spacing, alignment, colors)
   - Implement all visible features from the screenshots
   - Ensure responsive and accessible implementation

**The screenshots show your TARGET UI - replicate the COMPLETE application structure including navigation, not just page content.**
"""

        base_prompt = FRONTEND_IMPLEMENTATION_PROMPT.format(
            ui_reference_instructions=ui_reference_instructions
        )

        if self.tool_adapter:
            usage_guide = self.tool_adapter.get_usage_guide_for_prompt()
            return base_prompt + "\n\n" + usage_guide

        return base_prompt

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
            "ui_elements": list(self.ui_elements.values())[:10],
            "triggers": list(self.triggers.values())[:5],
            "pages": list(self.pages.values()),
            "instructions": [
                "1. Explore frontend/src structure",
                "2. Implement components, hooks, and pages",
                "3. Use analyze_build_errors for comprehensive error analysis",
                "4. Use global_search before fixing any naming/reference errors",
                "5. Apply batch fixes for related errors",
                "6. Call finish_implementation when build succeeds"
            ]
        }

        # Add UI reference images if available
        if self.compressed_images and self.requirement:
            from infrastructure.stages.requirements.images import attach_images
            req_images = self.requirement.get("images", {})
            if req_images:
                attachments = attach_images(self.compressed_images, req_images)
                if attachments:
                    prompt["_images"] = attachments
                    prompt["ui_reference_note"] = (
                        f"⚠️ IMPORTANT: This requirement includes {len(attachments)} UI reference screenshot(s). "
                        "Study these carefully to understand the desired UI layout, components, and styling. "
                        "Use Arco Design components to replicate what you see in the screenshots as closely as possible."
                    )

        if task:
            prompt["repair_feedback"] = task
        return prompt

    def build_tools(self) -> list:
        """Build tools including global analysis tools."""
        # File tools
        file_tools = FileTools(
            output=self.output_dir,
            scope=['frontend'],
            requirements=[self.requirement_id],
            stage='frontend_implementation',
            discovery=True
        )

        from infrastructure.shared.tools import create_file_tools_for_agent
        self.tool_adapter = create_file_tools_for_agent(file_tools)

        # Enhanced error analysis tool
        def analyze_build_errors_handler():
            """Analyze TypeScript build errors and return comprehensive fix strategy."""
            try:
                clusters, raw_output = self.error_analyzer.analyze_build_errors()

                if not clusters:
                    return {
                        "status": "success",
                        "message": "Build succeeded with no errors!",
                        "error_count": 0
                    }

                # Generate comprehensive guide
                fix_guide = self.error_analyzer.create_batch_fix_guide(clusters)

                # Track error history
                error_signature = str([c.category for c in clusters])
                self.error_history.append(error_signature)

                # Detect if stuck in loop
                if len(self.error_history) >= 3:
                    recent = self.error_history[-3:]
                    if len(set(recent)) == 1:
                        fix_guide = "⚠️ WARNING: Same errors repeated 3 times. You may be in a fix loop!\n\n" + fix_guide

                result = {
                    "status": "errors_found",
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
                    "raw_output": raw_output[-2000:]  # Last 2000 chars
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
            description="Run TypeScript build and get comprehensive error analysis with batch fix strategies. Returns error clusters, affected files, and detailed fix guides. Use this instead of running build manually.",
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
                pattern: String or regex pattern to search for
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
            description="Search for a pattern across ALL frontend source files. Returns all occurrences with file paths and line numbers. CRITICAL: Use this BEFORE fixing any naming/reference errors to find ALL locations that need fixing.",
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

        # Batch replace tool
        def batch_replace_handler(file_path: str, replacements: List[Dict[str, str]]):
            """Replace multiple patterns in a file at once.

            Args:
                file_path: Relative path from output directory
                replacements: List of {"old": "...", "new": "..."} pairs
            """
            full_path = self.output_dir / file_path

            if not full_path.exists():
                return {
                    "status": "error",
                    "message": f"File not found: {file_path}"
                }

            try:
                content = full_path.read_text()
                original_content = content

                applied = []
                for replacement in replacements:
                    old = replacement["old"]
                    new = replacement["new"]

                    if old in content:
                        content = content.replace(old, new)
                        applied.append(f"{old} → {new}")

                if content != original_content:
                    full_path.write_text(content)
                    return {
                        "status": "success",
                        "file": file_path,
                        "replacements_applied": len(applied),
                        "details": applied
                    }
                else:
                    return {
                        "status": "no_changes",
                        "message": "None of the patterns were found in the file"
                    }

            except Exception as e:
                return {
                    "status": "error",
                    "message": f"Replacement failed: {str(e)}"
                }

        batch_replace_tool = AgentTool(
            name="batch_replace",
            description="Replace multiple patterns in a file at once. Use this to fix related errors together (e.g., multiple naming inconsistencies in one file). More efficient and safer than multiple individual edits.",
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Relative path to the file from output directory (e.g., 'frontend/src/hooks/useCustomerList.ts')"
                    },
                    "replacements": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old": {"type": "string", "description": "Pattern to replace"},
                                "new": {"type": "string", "description": "Replacement text"}
                            },
                            "required": ["old", "new"]
                        },
                        "description": "List of replacements to apply"
                    }
                },
                "required": ["file_path", "replacements"]
            },
            handler=batch_replace_handler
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
            description="Mark frontend implementation as complete. Call this when build succeeds with zero errors.",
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

        return self.tool_adapter.get_agent_tools() + [
            analyze_tool,
            search_tool,
            batch_replace_tool,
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
            self.start(task)
            for _ in range(max_turns):
                message = self.step()
                if not message.tool_calls:
                    return {"status": "INCOMPLETE", "error": "Agent stopped before finish_implementation"}
                self.execute_tools(message)
                if self.implementation_complete:
                    return {"status": "COMPLETE", "code_files": self.code_files, "fix_attempts": self.fix_attempts}
            return {
                "status": "EXHAUSTED",
                "error": f"Reached maximum turns ({max_turns})",
                "fix_attempts": self.fix_attempts
            }

        except Exception as error:
            import traceback
            return {
                "status": "ERROR",
                "error": str(error),
                "traceback": traceback.format_exc()
            }
