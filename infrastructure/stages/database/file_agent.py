"""Native scoped file implementation with real initialization feedback."""

from copy import deepcopy
import hashlib

from infrastructure.shared.agent import AgentTool, BaseAgent
from infrastructure.shared.agent.feedback import compact_feedback
from infrastructure.shared.agent.tools import FileToolError
from infrastructure.shared.tools import (
    create_file_tools_for_agent
)


class DatabaseFileAgent(BaseAgent):
    def __init__(self, instructions, files, gate, *, feedback_filter=None, **options):
        super().__init__(**options)
        self.instructions, self.files, self.gate = instructions, files, gate
        self.feedback_filter = feedback_filter or compact_feedback
        self.accepted = None
        self.last_feedback = None

    def build_system_prompt(self):
        from infrastructure.stages.database.runtime import SQLITE_SEED_RULES
        return self.instructions + "\n" + SQLITE_SEED_RULES + """
Use the advertised NATIVE function tools; do not serialize tool calls in response text.
Implement promptly from supplied files, schema and evidence. Batch independent reads;
do not reread unchanged supplied files or search without a named missing dependency.
Use advertised task-specific writers for their owned files (write_sql for full SQL when
available), and edit_file for remaining shared source wiring. File scope remains enforced.
Use local exact-span replacements in shared files and preserve unrelated behavior.
When implementation is ready call finish_implementation. Its real result decides whether
this task is complete. On failure repair the reported cause and call it again. Do not
claim completion in text, suppress an initialization failure or weaken expected behavior.
Return independent write calls together, rather than limiting each response to one
or two files. When all required files are ready, include finish_implementation as the
LAST call in the SAME response. Do not spend another model turn just to announce completion.
edit_file arguments are path, operation, new_content and optional old_content; they are
native function arguments, never wrapped in an arguments/tool_calls JSON text object.
"""

    def build_user_prompt(self, input):
        self._known_task = deepcopy(input)
        self._known_scope = deepcopy(self.files.scope_state())
        self._known_files = deepcopy(self.files.state())
        return {"task": input, "scope": self._known_scope, "files": self._known_files}

    def _context_updates(self):
        """Retain the conversation; send only newly selected or changed context."""
        files, scope = self.files.state(), self.files.scope_state()
        result = {"files": {path: record for path, record in files.items()
            if self._known_files.get(path) != record},
            "task_updates": {key: value for key, value in self.task.items()
                if key not in self._known_task or self._known_task[key] != value}}
        if scope != self._known_scope:
            result['scope'] = scope
        self._known_files, self._known_scope, self._known_task = deepcopy(files), deepcopy(scope), deepcopy(self.task)
        return {key: value for key, value in result.items() if value}

    def build_tools(self):
        """Build tools using unified tool system with custom tracking for database agent."""
        # Use unified tool system to create base file tools
        tool_adapter = create_file_tools_for_agent(self.files)

        # Get AgentTool instances
        tools = tool_adapter.get_agent_tools()

        # Wrap edit_file tool to add change tracking
        for i, tool in enumerate(tools):
            if tool.name == "edit_file":
                original_handler = tool.handler

                def wrapped_edit_handler(**arguments):
                    self.accepted = None
                    try:
                        result = original_handler(**arguments)
                        # Track file changes
                        if hasattr(self.files, 'last_changes'):
                            for change in self.files.last_changes:
                                if change['before'] != change['after']:
                                    version = (change['path'], hashlib.sha256(change['after'].encode()).hexdigest())
                                    if version not in self._seen_writes:
                                        self._turn_progress = True
                                        self._seen_writes.add(version)
                        # Check for errors in result
                        if isinstance(result, list):
                            if any('error' in item for item in result):
                                self._turn_failed = True
                                self.last_feedback = next(item['error'] for item in result if 'error' in item)
                        elif isinstance(result, dict) and 'error' in result:
                            self._turn_failed = True
                            self.last_feedback = result['error']
                        return result
                    except FileToolError as error:
                        self._turn_failed = True
                        self.last_feedback = error.feedback
                        return {"status": "NEEDS_REPAIR", "feedback": error.feedback}

                # Replace handler
                tools[i] = AgentTool(
                    name=tool.name,
                    description=tool.description,
                    parameters=tool.parameters,
                    handler=wrapped_edit_handler
                )
                break

        # Update edit_file description for replaceable files
        for i, tool in enumerate(tools):
            if tool.name == 'edit_file' and getattr(self.files, 'replaceable_files', None):
                tools[i] = AgentTool(
                    name=tool.name,
                    description=(
                        "Edit shared source/build/client wiring using operation and unique exact old_content for replace. "
                        "If write_sql is advertised, use it for table/seed SQL instead; it needs no operation/old_content. "
                        "Other existing files require local edits."
                    ),
                    parameters=tool.parameters,
                    handler=tool.handler
                )
                break

        # Add finish_implementation tool
        tools.append(AgentTool(
            "finish_implementation",
            "Run the task's real publication/initialization checks and receive repair feedback.",
            {"type": "object", "properties": {}, "additionalProperties": False},
            self.finish
        ))

        return tools

    def finish(self):
        try:
            result = self.gate()
        except (ValueError, RuntimeError) as error:
            self._turn_failed = True
            feedback = self.feedback_filter(getattr(error, "feedback", {"error": str(error)}))
            from infrastructure.stages.database.runtime import sqlite_repair_hint
            hint = sqlite_repair_hint(getattr(error, 'feedback', str(error)))
            if hint:
                feedback = {**feedback, 'repair_hint':hint}
            self.last_feedback = feedback
            self.accepted = None
            return {"status": "NEEDS_REPAIR", "feedback": feedback,
                **self._context_updates()}
        self.accepted = result
        return {"status": "GREEN", "checks": result}
