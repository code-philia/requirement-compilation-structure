"""Unified tool system for agents and LLM interactions.

This package provides a centralized tool management system with:
- Consistent tool definitions with schemas and examples
- Automatic parameter validation and normalization
- Unified error handling and feedback
- Support for both Agent and direct LLM usage
"""

from infrastructure.shared.tools.registry import (
    ToolDefinition,
    ToolParameter,
    ToolExecutionResult,
    UnifiedToolRegistry,
    get_tool_registry,
    register_tool
)

from infrastructure.shared.tools.adapter import (
    UnifiedToolAdapter,
    create_file_tools_for_agent
)

__all__ = [
    'ToolDefinition',
    'ToolParameter',
    'ToolExecutionResult',
    'UnifiedToolRegistry',
    'UnifiedToolAdapter',
    'get_tool_registry',
    'register_tool',
    'create_file_tools_for_agent'
]
