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


def _build_tree_view(paths: list, max_depth: int = 3) -> str:
    """Build a tree view from a list of file paths.

    Args:
        paths: List of file paths
        max_depth: Maximum depth to display

    Returns:
        Tree-formatted string
    """
    # Build tree structure
    tree = {}
    for path in paths:
        parts = path.split('/')
        current = tree
        for i, part in enumerate(parts):
            if i >= max_depth:
                break
            if part not in current:
                current[part] = {} if i < len(parts) - 1 else None
            if current[part] is not None:
                current = current[part]

    # Format as tree
    def format_tree(node: dict, prefix: str = "", is_last: bool = True) -> list:
        lines = []
        items = sorted(node.items(), key=lambda x: (x[1] is None, x[0]))
        for i, (name, children) in enumerate(items):
            is_last_item = (i == len(items) - 1)
            connector = "└── " if is_last_item else "├── "
            suffix = "" if children is None else "/"
            lines.append(f"{prefix}{connector}{name}{suffix}")

            if children is not None:
                extension = "    " if is_last_item else "│   "
                lines.extend(format_tree(children, prefix + extension, is_last_item))
        return lines

    return "\n".join(format_tree(tree))


def _smart_filter_paths(paths: list, exclude_large_dirs: bool = True) -> list:
    """Filter out noise directories like node_modules.

    Args:
        paths: List of file paths
        exclude_large_dirs: Whether to exclude large dependency directories

    Returns:
        Filtered list of paths
    """
    if not exclude_large_dirs:
        return paths

    exclude_patterns = [
        'node_modules/',
        'dist/',
        'build/',
        '.git/',
        '__pycache__/',
        '.pytest_cache/',
        'coverage/',
        '.next/',
        '.nuxt/',
        'vendor/',
        '.venv/',
        'venv/',
    ]

    filtered = []
    for path in paths:
        if not any(pattern in path for pattern in exclude_patterns):
            filtered.append(path)

    return filtered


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
    def list_files_handler(glob: str = "**/*", max_depth: int = 3,
                          show_tree: bool = True, exclude_noise: bool = True,
                          offset: int = 0, limit: int = 100) -> Dict[str, Any]:
        """List files with depth control and optional tree view."""
        # Call original list_files
        call = {"tool": "list_files", "glob": glob, "offset": offset, "limit": limit}
        result = file_tools_instance.execute([call])
        base_result = result[0] if result else {}

        if "paths" not in base_result:
            return base_result

        paths = base_result["paths"]

        # Filter by depth
        if max_depth > 0:
            filtered_paths = []
            for path in paths:
                depth = len(path.split('/'))
                if depth <= max_depth:
                    filtered_paths.append(path)
            paths = filtered_paths

        # Filter noise directories
        if exclude_noise:
            paths = _smart_filter_paths(paths)

        # Build tree view if requested
        tree_view = None
        if show_tree and paths:
            tree_view = _build_tree_view(paths, max_depth=max_depth)

        return {
            **base_result,
            "paths": paths,
            "filtered_count": len(paths),
            "tree_view": tree_view,
            "max_depth_applied": max_depth,
            "noise_filtered": exclude_noise
        }

    list_files_tool = ToolDefinition(
        name="list_files",
        description="List files in project directories with depth control and tree visualization. Use this to understand project structure before creating new modules.",
        category="file",
        handler=list_files_handler,
        parameters=[
            ToolParameter(
                name="glob",
                type="string",
                description="POSIX glob pattern to match files. Use '**/*' for all files, 'backend/src/**/*' for backend source files.",
                required=False,
                default="**/*",
                aliases=["pattern"]
            ),
            ToolParameter(
                name="max_depth",
                type="integer",
                description="Maximum directory depth to traverse (default: 3). Set to 0 for unlimited depth.",
                required=False,
                default=3,
                aliases=["depth"]
            ),
            ToolParameter(
                name="show_tree",
                type="boolean",
                description="Display results as a tree structure (default: true)",
                required=False,
                default=True,
                aliases=["tree"]
            ),
            ToolParameter(
                name="exclude_noise",
                type="boolean",
                description="Exclude large dependency directories like node_modules, dist, .git (default: true)",
                required=False,
                default=True,
                aliases=["filter"]
            ),
            ToolParameter(
                name="offset",
                type="integer",
                description="Pagination offset (default: 0)",
                required=False,
                default=0
            ),
            ToolParameter(
                name="limit",
                type="integer",
                description="Maximum number of files to return (default: 100)",
                required=False,
                default=100
            )
        ],
        examples=[
            {
                "description": "Get overview of backend source structure (tree view)",
                "arguments": {
                    "glob": "backend/src/**/*",
                    "max_depth": 2,
                    "show_tree": True
                }
            },
            {
                "description": "List all TypeScript files in api directory",
                "arguments": {
                    "glob": "backend/src/api/**/*.ts",
                    "max_depth": 3
                }
            },
            {
                "description": "See full project structure without depth limit",
                "arguments": {
                    "glob": "backend/**/*",
                    "max_depth": 0,
                    "exclude_noise": True
                }
            }
        ]
    )

    # search_files tool
    def search_files_handler(query: str, glob: str = "**/*", offset: int = 0,
                            limit: int = 20, context: int = 2) -> Dict[str, Any]:
        """Search for text pattern in files matching glob pattern.

        Args:
            query: Text to search for (case-insensitive)
            glob: POSIX glob pattern to filter files (default: "**/*")
            offset: Pagination offset (default: 0)
            limit: Maximum results to return (default: 20)
            context: Lines of context around each match (default: 2)
        """
        call = {
            "tool": "search_files",
            "query": query,
            "glob": glob,
            "offset": offset,
            "limit": limit,
            "context": context
        }
        result = file_tools_instance.execute([call])
        return result[0] if result else {}

    search_files_tool = ToolDefinition(
        name="search_files",
        description="Search for a text pattern in files matching a glob pattern. Returns file paths, line numbers, and context around matches.",
        category="file",
        handler=search_files_handler,
        parameters=[
            ToolParameter(
                name="query",
                type="string",
                description="Text to search for (case-insensitive literal search, not regex)",
                required=True,
                aliases=["pattern", "search_term", "text"]
            ),
            ToolParameter(
                name="glob",
                type="string",
                description="POSIX glob pattern to filter files. Use '**/*' for all files, 'backend/src/**/*.ts' for TypeScript files in backend/src",
                required=False,
                default="**/*",
                aliases=["path", "file_pattern"]
            ),
            ToolParameter(
                name="offset",
                type="integer",
                description="Pagination offset (default: 0)",
                required=False,
                default=0
            ),
            ToolParameter(
                name="limit",
                type="integer",
                description="Maximum number of matches to return (default: 20)",
                required=False,
                default=20
            ),
            ToolParameter(
                name="context",
                type="integer",
                description="Number of context lines around each match (0-5, default: 2)",
                required=False,
                default=2
            )
        ],
        examples=[
            {
                "description": "Search for function name in backend TypeScript files",
                "arguments": {
                    "query": "registerModuleApis",
                    "glob": "backend/src/**/*.ts"
                }
            },
            {
                "description": "Search for import in all frontend files with context",
                "arguments": {
                    "query": "import",
                    "glob": "frontend/src/**/*",
                    "limit": 10,
                    "context": 1
                }
            },
            {
                "description": "Search across all project files",
                "arguments": {
                    "query": "handleSubmit",
                    "glob": "**/*"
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
