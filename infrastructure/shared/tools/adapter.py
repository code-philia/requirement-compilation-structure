"""Adapter to integrate unified tool system with BaseAgent.

This module provides adapters to use the unified tool registry with existing agent infrastructure.
"""

from typing import List, Dict, Any
from infrastructure.shared.agent import AgentTool
from infrastructure.shared.tools.registry import (
    UnifiedToolRegistry,
    ToolExecutionResult,
    get_tool_registry
)


class UnifiedToolAdapter:
    """Adapter to convert unified tools to AgentTool format and handle execution."""

    def __init__(self, registry: UnifiedToolRegistry = None):
        """Initialize adapter with a tool registry.

        Args:
            registry: Tool registry to use. If None, uses global registry.
        """
        self.registry = registry or get_tool_registry()
        self._execution_log: List[ToolExecutionResult] = []

    def get_agent_tools(self, tool_names: List[str] = None) -> List[AgentTool]:
        """Convert unified tools to AgentTool format.

        Args:
            tool_names: List of tool names to convert. If None, converts all tools.

        Returns:
            List of AgentTool instances
        """
        names = tool_names or self.registry.list_tools()
        agent_tools = []

        for name in names:
            tool_def = self.registry.get(name)
            if not tool_def:
                continue

            # Build parameters schema
            properties = {}
            required = []

            for param in tool_def.parameters:
                properties[param.name] = param.to_schema()
                if param.required:
                    required.append(param.name)

            parameters = {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False
            }

            # Create handler that uses unified execution
            def make_handler(tool_name):
                def handler(**kwargs):
                    result = self.registry.execute(tool_name, kwargs)
                    self._execution_log.append(result)

                    if not result.success:
                        if isinstance(result.error_details, dict) and "code" in result.error_details:
                            from infrastructure.shared.agent.tools.files import FileToolError
                            details = dict(result.error_details)
                            code = details.pop("code")
                            message = details.pop("message", result.error)
                            raise FileToolError(code, message, **details)
                        raise ValueError(result.error)

                    return result.result
                return handler

            agent_tool = AgentTool(
                name=name,
                description=tool_def.description,
                parameters=parameters,
                handler=make_handler(name)
            )

            agent_tools.append(agent_tool)

        return agent_tools

    def get_execution_log(self) -> List[ToolExecutionResult]:
        """Get the log of all tool executions."""
        return self._execution_log

    def clear_execution_log(self):
        """Clear the execution log."""
        self._execution_log.clear()

    def get_usage_guide_for_prompt(self, tool_names: List[str] = None) -> str:
        """Generate usage guide suitable for including in agent prompts.

        Args:
            tool_names: List of tool names to include. If None, includes all tools.

        Returns:
            Formatted usage guide
        """
        return self.registry.get_usage_guide(tool_names)

    def format_execution_feedback(self, last_n: int = 1) -> str:
        """Format recent tool executions as feedback for the model.

        Args:
            last_n: Number of recent executions to include

        Returns:
            Formatted feedback string
        """
        if not self._execution_log:
            return ""

        recent = self._execution_log[-last_n:]
        feedback_lines = []

        for result in recent:
            feedback_lines.append(result.to_feedback_message())
            if not result.success:
                feedback_lines.append(f"  Error type: {result.error_type}")
                feedback_lines.append(f"  Details: {result.error}")

        return "\n".join(feedback_lines)

    def get_tool_call_results_for_model(self, tool_call_id: str,
                                        result: ToolExecutionResult) -> Dict[str, Any]:
        """Format tool execution result for model (Anthropic format).

        Args:
            tool_call_id: ID of the tool call
            result: Execution result

        Returns:
            Formatted result for model
        """
        content = result.to_model_message()["content"]

        return {
            "type": "tool_result",
            "tool_use_id": tool_call_id,
            "content": content,
            "is_error": not result.success
        }


def create_file_tools_for_agent(file_tools_instance) -> UnifiedToolAdapter:
    """Create a unified tool adapter with file tools for an agent.

    This is a convenience function that:
    1. Registers file tools in a local registry
    2. Creates an adapter for agent use

    Args:
        file_tools_instance: FileTools instance to bind to

    Returns:
        UnifiedToolAdapter with file tools registered
    """
    from infrastructure.shared.tools.file_tools import create_file_tools

    # Create a local registry for this agent
    local_registry = UnifiedToolRegistry()

    # Register file tools
    for tool in create_file_tools(file_tools_instance):
        local_registry.register(tool)

    # Create adapter
    adapter = UnifiedToolAdapter(local_registry)

    return adapter
