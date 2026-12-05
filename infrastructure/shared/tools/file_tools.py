"""File operation tools for the unified tool system.

This module defines all file-related tools with proper schemas, examples, and handlers.
"""

from pathlib import Path
from typing import Any, Dict, Optional
from infrastructure.shared.tools.registry import (
    ToolDefinition,
    ToolParameter,
    register_tool
)


def create_file_tools(file_tools_instance) -> list[ToolDefinition]:
    """Create file operation tool definitions bound to a FileTools instance.

    Args:
        file_tools_instance: Instance of FileTools to execute operations

    Returns:
        List of ToolDefinition objects
    """

    # read_file tool
    def read_file_handler(path: str, start_line: Optional[int] = None,
                         end_line: Optional[int] = None) -> Dict[str, Any]:
        """Read file contents."""
        call = {"tool": "read_file", "path": path}
        if start_line is not None:
            call["start_line"] = start_line
        if end_line is not None:
            call["end_line"] = end_line

        result = file_tools_instance.execute([call])
        return result[0] if result else {}

    read_file_tool = ToolDefinition(
        name="read_file",
        description="Read the contents of a file. Can read entire file or specific line ranges.",
        category="file",
        handler=read_file_handler,
        parameters=[
            ToolParameter(
                name="path",
                type="string",
                description="Path to the file relative to project root",
                required=True,
                aliases=["file_path", "filepath"]
            ),
            ToolParameter(
                name="start_line",
                type="integer",
                description="Starting line number (1-indexed, inclusive). Omit to read from beginning.",
                required=False,
                aliases=["start", "from_line"]
            ),
            ToolParameter(
                name="end_line",
                type="integer",
                description="Ending line number (1-indexed, inclusive). Omit to read to end.",
                required=False,
                aliases=["end", "to_line"]
            )
        ],
        examples=[
            {
                "description": "Read entire file",
                "arguments": {
                    "path": "backend/src/app.ts"
                }
            },
            {
                "description": "Read specific line range",
                "arguments": {
                    "path": "backend/src/app.ts",
                    "start_line": 1,
                    "end_line": 50
                }
            }
        ]
    )

    # list_files tool
    def list_files_handler(path: str = ".") -> Dict[str, Any]:
        """List files in a directory."""
        call = {"tool": "list_files", "path": path}
        result = file_tools_instance.execute([call])
        return result[0] if result else {}

    list_files_tool = ToolDefinition(
        name="list_files",
        description="List all files in a directory and its subdirectories.",
        category="file",
        handler=list_files_handler,
        parameters=[
            ToolParameter(
                name="path",
                type="string",
                description="Directory path relative to project root. Use '.' for current directory.",
                required=False,
                default=".",
                aliases=["directory", "dir"]
            )
        ],
        examples=[
            {
                "description": "List files in backend/src",
                "arguments": {
                    "path": "backend/src"
                }
            },
            {
                "description": "List all files in project",
                "arguments": {
                    "path": "."
                }
            }
        ]
    )

    # search_files tool
    def search_files_handler(path: str, pattern: str) -> Dict[str, Any]:
        """Search for text pattern in files."""
        call = {"tool": "search_files", "path": path, "pattern": pattern}
        result = file_tools_instance.execute([call])
        return result[0] if result else {}

    search_files_tool = ToolDefinition(
        name="search_files",
        description="Search for a text pattern in files within a directory.",
        category="file",
        handler=search_files_handler,
        parameters=[
            ToolParameter(
                name="path",
                type="string",
                description="Directory path to search in",
                required=True,
                aliases=["directory", "search_path"]
            ),
            ToolParameter(
                name="pattern",
                type="string",
                description="Text pattern to search for (supports regex)",
                required=True,
                aliases=["query", "search_term"]
            )
        ],
        examples=[
            {
                "description": "Search for function name",
                "arguments": {
                    "path": "backend/src",
                    "pattern": "registerModuleApis"
                }
            },
            {
                "description": "Search for import statement",
                "arguments": {
                    "path": "backend/src/api",
                    "pattern": "import.*express"
                }
            }
        ]
    )

    # edit_file tool
    def edit_file_handler(path: str, operation: str, new_content: str,
                         old_content: Optional[str] = None) -> Dict[str, Any]:
        """Create or edit a file."""
        call = {
            "tool": "edit_file",
            "path": path,
            "operation": operation,
            "new_content": new_content
        }
        if old_content is not None:
            call["old_content"] = old_content

        result = file_tools_instance.execute([call])
        return result[0] if result else {}

    edit_file_tool = ToolDefinition(
        name="edit_file",
        description="Create a new file or modify an existing file. Supports create, replace, append, and prepend operations.",
        category="file",
        handler=edit_file_handler,
        parameters=[
            ToolParameter(
                name="path",
                type="string",
                description="Path to the file relative to project root",
                required=True,
                aliases=["file_path", "filepath"]
            ),
            ToolParameter(
                name="operation",
                type="string",
                description="Operation type: 'create' (new file), 'replace' (replace text), 'append' (add to end), 'prepend' (add to beginning)",
                required=True,
                enum=["create", "replace", "append", "prepend"],
                aliases=["op", "action"]
            ),
            ToolParameter(
                name="new_content",
                type="string",
                description="The content to write/add/replace with",
                required=True,
                aliases=["content", "text", "new_string", "new_text"]
            ),
            ToolParameter(
                name="old_content",
                type="string",
                description="For 'replace' operation: the exact text to replace. Must appear exactly once in the file.",
                required=False,
                aliases=["old_string", "old_text", "original_content"]
            )
        ],
        examples=[
            {
                "description": "Create a new file",
                "arguments": {
                    "path": "backend/src/api/modules/auth/routes.ts",
                    "operation": "create",
                    "new_content": "import express from 'express';\n\nexport function setupRoutes() {\n  // Routes\n}\n"
                }
            },
            {
                "description": "Replace text in existing file",
                "arguments": {
                    "path": "backend/src/api/modules/auth/routes.ts",
                    "operation": "replace",
                    "old_content": "export function setupRoutes() {\n  // Routes\n}",
                    "new_content": "export function setupRoutes(app: Express) {\n  app.get('/api/auth/login', loginHandler);\n}"
                }
            },
            {
                "description": "Append to file",
                "arguments": {
                    "path": "backend/src/api/modules/auth/routes.ts",
                    "operation": "append",
                    "new_content": "\n// Additional route\napp.get('/api/auth/logout', logoutHandler);\n"
                }
            },
            {
                "description": "Prepend to file",
                "arguments": {
                    "path": "backend/src/api/modules/auth/routes.ts",
                    "operation": "prepend",
                    "new_content": "// Auth routes module\n"
                }
            }
        ]
    )

    return [
        read_file_tool,
        list_files_tool,
        search_files_tool,
        edit_file_tool
    ]


def register_file_tools(file_tools_instance):
    """Register file operation tools in the global registry.

    Args:
        file_tools_instance: Instance of FileTools to bind to
    """
    for tool in create_file_tools(file_tools_instance):
        register_tool(tool)
