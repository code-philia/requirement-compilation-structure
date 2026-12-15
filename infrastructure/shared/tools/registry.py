"""Unified tool system for all agents and LLM interactions.

This module provides a centralized tool registry with:
1. Unified tool definitions with schemas and examples
2. Automatic parameter validation and aliasing
3. Consistent error handling and feedback
4. Tool execution tracing
5. Support for both direct LLM and agent usage
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
import json


@dataclass
class ToolParameter:
    """Definition of a single tool parameter."""
    name: str
    type: str  # "string", "integer", "boolean", "array", "object"
    description: str
    required: bool = True
    enum: Optional[List[str | int]] = None
    default: Optional[Any] = None
    aliases: List[str] = field(default_factory=list)  # Alternative parameter names
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    cap_excess: bool = False

    def to_schema(self) -> Dict[str, Any]:
        """Convert to JSON Schema format."""
        schema = {
            "type": self.type,
            "description": self.description
        }
        if self.enum:
            schema["enum"] = self.enum
        if self.minimum is not None:
            schema["minimum"] = self.minimum
        if self.maximum is not None:
            schema["maximum"] = self.maximum
        return schema


@dataclass
class ToolDefinition:
    """Complete definition of a tool with schema, examples, and execution logic."""

    name: str
    description: str
    parameters: List[ToolParameter]
    handler: Callable
    examples: List[Dict[str, Any]] = field(default_factory=list)
    category: str = "general"  # "file", "database", "completion", etc.

    def to_openai_schema(self) -> Dict[str, Any]:
        """Convert to OpenAI function calling schema."""
        properties = {}
        required = []

        for param in self.parameters:
            properties[param.name] = param.to_schema()
            if param.required:
                required.append(param.name)

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                    "additionalProperties": False
                }
            }
        }

    def to_anthropic_schema(self) -> Dict[str, Any]:
        """Convert to Anthropic tool schema."""
        properties = {}
        required = []

        for param in self.parameters:
            properties[param.name] = param.to_schema()
            if param.required:
                required.append(param.name)

        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {
                "type": "object",
                "properties": properties,
                "required": required
            }
        }

    def get_usage_examples(self) -> str:
        """Get formatted usage examples for prompt."""
        if not self.examples:
            return ""

        examples_text = f"\n### {self.name} - Usage Examples\n\n"
        for idx, example in enumerate(self.examples, 1):
            examples_text += f"**Example {idx}**: {example.get('description', '')}\n"
            examples_text += "```json\n"
            examples_text += json.dumps(example.get('arguments', {}), indent=2)
            examples_text += "\n```\n\n"

        return examples_text

    def normalize_arguments(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize arguments by applying aliases and defaults."""
        normalized = {}

        # Build alias map
        alias_map = {}
        for param in self.parameters:
            alias_map[param.name] = param.name
            for alias in param.aliases:
                alias_map[alias] = param.name

        # Apply aliases
        for key, value in arguments.items():
            canonical_name = alias_map.get(key, key)
            normalized[canonical_name] = value

        # Apply defaults
        for param in self.parameters:
            if param.name not in normalized and param.default is not None:
                normalized[param.name] = param.default

        return normalized

    def validate_arguments(self, arguments: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        """Validate arguments against schema.

        Returns:
            (is_valid, error_message)
        """
        normalized = self.normalize_arguments(arguments)

        # Check required parameters
        for param in self.parameters:
            if param.required and param.name not in normalized:
                return False, f"Missing required parameter: {param.name}"

        # Check parameter types (basic validation)
        for param in self.parameters:
            if param.name in normalized:
                value = normalized[param.name]

                # Type checking
                if param.type == "string" and not isinstance(value, str):
                    return False, f"Parameter {param.name} must be a string, got {type(value).__name__}"
                elif param.type == "integer" and type(value) is not int:
                    return False, f"Parameter {param.name} must be an integer, got {type(value).__name__}"
                elif param.type == "boolean" and not isinstance(value, bool):
                    return False, f"Parameter {param.name} must be a boolean, got {type(value).__name__}"
                elif param.type == "array" and not isinstance(value, list):
                    return False, f"Parameter {param.name} must be an array, got {type(value).__name__}"
                elif param.type == "object" and not isinstance(value, dict):
                    return False, f"Parameter {param.name} must be an object, got {type(value).__name__}"

                if param.minimum is not None and value < param.minimum:
                    return False, f"Parameter {param.name} must be >= {param.minimum}"
                if param.maximum is not None and value > param.maximum:
                    return False, f"Parameter {param.name} must be <= {param.maximum}"

                # Enum checking
                if param.enum and value not in param.enum:
                    return False, f"Parameter {param.name} must be one of {param.enum}, got {value}"

        return True, None


@dataclass
class ToolExecutionResult:
    """Result of tool execution with detailed feedback."""

    tool_name: str
    success: bool
    result: Any = None
    error: Optional[str] = None
    error_type: Optional[str] = None
    execution_time_ms: float = 0.0
    error_details: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for logging."""
        return {
            "tool_name": self.tool_name,
            "success": self.success,
            "result": self.result if self.success else None,
            "error": self.error,
            "error_type": self.error_type,
            "execution_time_ms": self.execution_time_ms
        }

    def to_feedback_message(self) -> str:
        """Generate feedback message for the model."""
        if self.success:
            return f"✓ Tool {self.tool_name} executed successfully."
        else:
            return f"✗ Tool {self.tool_name} failed: {self.error}"

    def to_model_message(self) -> Dict[str, Any]:
        """Generate message format for model (Anthropic format)."""
        if self.success:
            # Successful execution
            content = self.result if isinstance(self.result, str) else json.dumps(self.result, ensure_ascii=False)
            return {
                "type": "tool_result",
                "content": content
            }
        else:
            # Failed execution
            return {
                "type": "tool_result",
                "is_error": True,
                "content": f"Error: {self.error}"
            }


class UnifiedToolRegistry:
    """Central registry for all tools used in the system."""

    def __init__(self):
        self._tools: Dict[str, ToolDefinition] = {}
        self._categories: Dict[str, List[str]] = {}

    def register(self, tool: ToolDefinition):
        """Register a tool in the registry."""
        self._tools[tool.name] = tool

        # Update category index
        if tool.category not in self._categories:
            self._categories[tool.category] = []
        self._categories[tool.category].append(tool.name)

    def get(self, name: str) -> Optional[ToolDefinition]:
        """Get a tool by name."""
        return self._tools.get(name)

    def list_tools(self, category: Optional[str] = None) -> List[str]:
        """List all tool names, optionally filtered by category."""
        if category:
            return self._categories.get(category, [])
        return list(self._tools.keys())

    def get_schemas(self, format: str = "anthropic", tools: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Get schemas for specified tools or all tools.

        Args:
            format: "anthropic" or "openai"
            tools: List of tool names to include, or None for all

        Returns:
            List of tool schemas in the specified format
        """
        tool_names = tools if tools else list(self._tools.keys())
        schemas = []

        for name in tool_names:
            tool = self._tools.get(name)
            if tool:
                if format == "openai":
                    schemas.append(tool.to_openai_schema())
                else:
                    schemas.append(tool.to_anthropic_schema())

        return schemas

    def get_usage_guide(self, tools: Optional[List[str]] = None) -> str:
        """Generate a usage guide for specified tools.

        Args:
            tools: List of tool names to include, or None for all

        Returns:
            Formatted usage guide with examples
        """
        tool_names = tools if tools else list(self._tools.keys())

        guide = "## Available Tools and Usage Examples\n\n"

        # Group by category
        by_category = {}
        for name in tool_names:
            tool = self._tools.get(name)
            if tool:
                if tool.category not in by_category:
                    by_category[tool.category] = []
                by_category[tool.category].append(tool)

        # Generate guide by category
        for category, tools_list in sorted(by_category.items()):
            guide += f"### {category.title()} Tools\n\n"
            for tool in tools_list:
                guide += f"**{tool.name}**: {tool.description}\n\n"
                guide += tool.get_usage_examples()

        return guide

    def execute(self, tool_name: str, arguments: Dict[str, Any]) -> ToolExecutionResult:
        """Execute a tool with the given arguments.

        Args:
            tool_name: Name of the tool to execute
            arguments: Tool arguments

        Returns:
            ToolExecutionResult with execution details
        """
        import time

        start_time = time.time()

        # Get tool
        tool = self._tools.get(tool_name)
        if not tool:
            return ToolExecutionResult(
                tool_name=tool_name,
                success=False,
                error=f"Unknown tool: {tool_name}",
                error_type="UnknownTool"
            )

        # Normalize arguments
        try:
            normalized_args = tool.normalize_arguments(arguments)
        except Exception as e:
            return ToolExecutionResult(
                tool_name=tool_name,
                success=False,
                error=f"Failed to normalize arguments: {str(e)}",
                error_type="ArgumentNormalizationError"
            )

        # Keep schema validation strict. Adapt only explicitly bounded page sizes at execution.
        capped = {}
        for param in tool.parameters:
            value = normalized_args.get(param.name)
            if param.cap_excess and type(value) is int and param.maximum is not None and value > param.maximum:
                normalized_args[param.name] = capped[param.name] = param.maximum
        is_valid, error_msg = tool.validate_arguments(normalized_args)
        if not is_valid:
            return ToolExecutionResult(
                tool_name=tool_name,
                success=False,
                error=error_msg,
                error_type="ValidationError"
            )

        # Execute tool
        try:
            result = tool.handler(**normalized_args)
            if capped and isinstance(result, dict):
                result = {**result, "capped": capped}
            execution_time = (time.time() - start_time) * 1000

            return ToolExecutionResult(
                tool_name=tool_name,
                success=True,
                result=result,
                execution_time_ms=execution_time
            )
        except Exception as e:
            execution_time = (time.time() - start_time) * 1000

            return ToolExecutionResult(
                tool_name=tool_name,
                success=False,
                error=str(e),
                error_type=type(e).__name__,
                execution_time_ms=execution_time,
                error_details=getattr(e, "feedback", None),
            )


# Global registry instance
_global_registry = UnifiedToolRegistry()


def get_tool_registry() -> UnifiedToolRegistry:
    """Get the global tool registry instance."""
    return _global_registry


def register_tool(tool: ToolDefinition):
    """Register a tool in the global registry."""
    _global_registry.register(tool)
