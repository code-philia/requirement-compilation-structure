"""File operation tools for the unified tool system.

This module defines all file-related tools with proper schemas, examples, and handlers.
"""

from typing import Any, Dict, Optional
from infrastructure.shared.tools.registry import (
    ToolDefinition,
    ToolParameter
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
            if max_depth > 0 and i >= max_depth:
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


def _search_snippets(matches):
    """Show each path and line once, preferring the matching slice over context."""
    files = {}
    for match in matches:
        rows = files.setdefault(match["path"], {})
        for row in match["context"]:
            number = row["line_number"]
            hit = number == match["line_number"]
            if hit or number not in rows:
                marker = ":" if hit else "-"
                suffix = "…" if row["text_truncated"] else ""
                rows[number] = f"{number}{marker}{row['text']}{suffix}"
    return {path: "\n".join(rows.values()) for path, rows in files.items()}


def model_file_result(envelope):
    """Keep cache bookkeeping private and pass only actionable evidence to the agent."""
    if "error" in envelope:
        return {"error": envelope["error"]}
    tool = envelope["tool"]
    result = envelope["result"]
    if tool == "read_file":
        hidden = {"sha256"} if result.get("partial") else {"sha256", "next_action"}
        return {key: value for key, value in result.items() if key not in hidden}
    if tool == "edit_file":
        return result
    if result.get("cached") and "paths" not in result:
        return {"cached": True, "next_action": "Reuse the earlier identical query result."}
    if tool == "search_files":
        view = {"matches": _search_snippets(result["matches"])}
    elif result.get("tree_view"):
        view = {"tree": result["tree_view"]}
    else:
        view = {"paths": result["paths"]}
    if result.get("empty_queries") and not result.get("next_offset"):
        view["next_action"] = "No new evidence. Use the known sources or narrow the search to a missing symbol."
    for key in ("next_offset", "scan_truncated", "skipped_files"):
        if result.get(key):
            view[key] = result[key]
    return view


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
        return model_file_result(result[0])

    read_file_tool = ToolDefinition(
        name="read_file",
        description="Read project sources/config only. No node_modules or build outputs. "
                    "Use package manifests and local usage examples for dependencies. Use list_files for unknown paths. "
                    "Send separate read_file calls in the same response for independent paths or ranges. "
                    "For large files a path alone may return a preview and selected line_index. "
                    "Use explicit start_line and end_line for source. Check end_line and total_lines.",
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
                minimum=1,
                description="Starting line number (1-indexed, inclusive). Omit to read from beginning.",
                required=False,
                aliases=["start", "from_line"]
            ),
            ToolParameter(
                name="end_line",
                type="integer",
                minimum=1,
                description="Inclusive, at least start_line. At most 2000 lines per range, default 400 with start_line.",
                required=False,
                aliases=["end", "to_line"]
            )
        ],
        examples=[
            {
                "description": "Read a file or preview",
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

    rendered = {}

    # list_files tool
    def list_files_handler(glob: str = "**/*", max_depth: int = 0,
                          show_tree: bool = False, exclude_noise: bool = True,
                          offset: int = 0, limit: int = 100) -> Dict[str, Any]:
        """List files with depth control and optional tree view."""
        # Call original list_files
        call = {"tool": "list_files", "glob": glob, "offset": offset, "limit": limit}
        result = file_tools_instance.execute([call])
        envelope = result[0]
        if "error" in envelope:
            return model_file_result(envelope)
        base_result = envelope["result"]
        key = base_result["cache_id"]
        if base_result.get("cached"):
            # The raw cache key excludes display options. Re-render only a new view.
            base_result = file_tools_instance.discovery_cache[key]
        else:
            for expired in rendered.keys() - file_tools_instance.discovery_cache.keys():
                del rendered[expired]
            rendered[key] = set()
        options = (max_depth, show_tree, exclude_noise)
        if options in rendered.setdefault(key, set()):
            return model_file_result(envelope)
        rendered[key].add(options)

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

        return model_file_result({"tool": "list_files", "result": {
            **base_result, "paths": paths, "tree_view": tree_view}})

    list_files_tool = ToolDefinition(
        name="list_files",
        description="Find project files by POSIX glob. Dependencies (node_modules) and build outputs are unavailable. "
                    "Use next_offset for more results. Optional depth and tree settings filter or display the returned page.",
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
                minimum=0,
                description="Maximum path depth from the project root in the returned page. Default 0 leaves the page unfiltered by depth.",
                required=False,
                default=0,
                aliases=["depth"]
            ),
            ToolParameter(
                name="show_tree",
                type="boolean",
                description="Return a tree instead of paths (default: false)",
                required=False,
                default=False,
                aliases=["tree"]
            ),
            ToolParameter(
                name="exclude_noise",
                type="boolean",
                description="Hide noisy paths in the returned page. False cannot expand the authorized inventory.",
                required=False,
                default=True,
                aliases=["filter"]
            ),
            ToolParameter(
                name="offset",
                type="integer",
                minimum=0,
                description="Pagination offset (default: 0)",
                required=False,
                default=0
            ),
            ToolParameter(
                name="limit",
                type="integer",
                minimum=1, maximum=100,
                description="Page size from 1 to 100 (default: 100). Use next_offset for more paths.",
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
        if glob == ".":
            glob = "**/*"
        elif isinstance(glob, str) and glob and not any(ch in glob for ch in "*?["):
            directory = glob.rstrip("/") + "/"
            if any(path.startswith(directory) for path in file_tools_instance.available_paths):
                glob = directory + "**/*"
        call = {
            "tool": "search_files",
            "query": query,
            "glob": glob,
            "offset": offset,
            "limit": limit,
            "context": context
        }
        result = file_tools_instance.execute([call])
        return model_file_result(result[0])

    search_files_tool = ToolDefinition(
        name="search_files",
        description="Find case-insensitive literal text in project files. Dependency and build directories are excluded. "
                    "Each path lists 1-based lines. N: marks hits, N- nearby lines, … clipped text. "
                    "Page with next_offset. Narrow glob if scan_truncated. Use read_file for exact source.",
        category="file",
        handler=search_files_handler,
        parameters=[
            ToolParameter(
                name="query",
                type="string",
                description="Nonempty literal, up to 256 characters, case-insensitive.",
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
                minimum=0,
                description="Pagination offset (default: 0)",
                required=False,
                default=0
            ),
            ToolParameter(
                name="limit",
                type="integer",
                minimum=1, maximum=100, cap_excess=True,
                description="Page size 1-100 (default 20). Continue with next_offset.",
                required=False,
                default=20
            ),
            ToolParameter(
                name="context",
                type="integer",
                description="Nearby lines per match, 0-5 (default 2). Use 0 for locations.",
                minimum=0, maximum=5, cap_excess=True,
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
    def edit_file_handler(path: str, new_content: str, operation: Optional[str] = None,
                         old_content: Optional[str] = None) -> Dict[str, Any]:
        """Create or edit a file."""
        if operation is None:
            # The two forms have the same existing guards as explicit operations.
            # A create on an existing file still fails, and replacement still
            # requires a unique, exact, suitably local old_content.
            operation = "replace" if old_content else "create"
        call = {
            "tool": "edit_file",
            "path": path,
            "operation": operation,
            "new_content": new_content
        }
        if old_content is not None:
            call["old_content"] = old_content

        result = file_tools_instance.execute([call])
        return model_file_result(result[0])

    edit_file_tool = ToolDefinition(
        name="edit_file",
        description="Create a file that does not yet exist, insert at a file boundary, or replace one unique exact span. "
                    "Send separate edit_file calls in one response for related changes. Keep new responsibilities in focused modules. "
                    "Keep existing files intact outside the target span. Never submit a full file as old_content.",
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
                description="Omit for a new file or an exact replacement with old_content. Specify append or prepend for boundary insertion.",
                required=False,
                enum=["create", "replace", "append", "prepend"],
                aliases=["op", "action"]
            ),
            ToolParameter(
                name="new_content",
                type="string",
                description="Literal code or text to write. Include line breaks needed at the insertion boundaries.",
                required=True,
                aliases=["content", "text", "new_string", "new_text"]
            ),
            ToolParameter(
                name="old_content",
                type="string",
                description="For replace, copy the existing text and whitespace exactly. Include enough surrounding text to match once.",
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
