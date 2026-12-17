"""Requirement-to-file links and the small, common project context for implementation."""

import hashlib
import re
from collections import defaultdict

from infrastructure.shared.agent.source_index import line_index
from infrastructure.utils.files import read_artifact, read_source, save_json


FILE_LINKS = "requirement_files.json"


def compact_source_tree(paths, limit=14_000):
    """Group visible paths by directory in bounded, stable rows."""
    groups = defaultdict(list)
    for path in sorted(paths):
        parent, _, name = path.rpartition("/")
        groups[parent or "."].append(name)
    rows, used, omitted = [], 0, 0
    for parent, names in groups.items():
        prefix = parent + "/ "
        chunk = prefix
        for name in names:
            item = (", " if chunk != prefix else "") + name
            if used + len(chunk) + len(item) > limit:
                omitted += 1
                continue
            if len(chunk) + len(item) > 900:
                rows.append(chunk)
                used += len(chunk) + 1
                chunk = prefix
                item = name
            chunk += item
        if chunk != prefix:
            rows.append(chunk)
            used += len(chunk) + 1
    if omitted:
        rows.append(f"... {omitted} paths omitted; use list_files/search_files for a narrow lookup")
    return rows


def inline_sources(files, paths, *, field, limit):
    """Include complete readable files only. Larger files remain available through read_file."""
    sources = {}
    for path in dict.fromkeys(paths):
        if path not in files.available_paths or not files.can_read(path):
            continue
        target = files.path(path)
        if not target.is_file() or target.stat().st_size > 4 * limit:
            continue
        content = read_source(target)
        if len(content) <= limit:
            sources[path] = content
            files.supplied_contents[path] = content
            files.supplied_content_references[path] = f"{field}[{path}]"
            limit -= len(content)
    return sources


def _index_source(files, path, content, field, limit):
    lines = content.splitlines()
    index = line_index(lines, limit=limit)
    if not index:
        return {}
    files.supplied_indexes[path] = (hashlib.sha256(content.encode()).hexdigest(), f"{field}[{path}]")
    return {"total_lines": len(lines), "line_index": index}


_REQUEST = re.compile(r"""\brequest\s*\(\s*(['"\x60])([^'"\x60\n]+)\1""")


def request_sites(content):
    """Literal test call locations only. These are navigation hints, never coverage evidence."""
    for i, line in enumerate(content.splitlines(), 1):
        for match in _REQUEST.finditer(line):
            yield match[2], i


def suite_source_index(files, paths, limit=2400):
    """Give direct range coordinates for suites too large to attach in full."""
    result = {}
    for path in dict.fromkeys(paths):
        if (path in files.supplied_contents or path not in files.available_paths
                or not files.can_read(path) or limit < 250):
            continue
        target = files.path(path)
        if not target.is_file() or target.stat().st_size > 1_000_000:
            continue
        content = read_source(target)
        entry = _index_source(files, path, content, "http_test_index", min(limit, 1400))
        if entry:
            result[path] = entry
            limit -= len(entry["line_index"])
            sites = defaultdict(list)
            for key, line in request_sites(content):
                sites[key].append(line)
            for key, numbers in sites.items():
                cost = len(key) + len(str(numbers)) + 4
                if cost <= limit:
                    entry.setdefault("request_lines", {})[key] = numbers
                    limit -= cost
    return result


def diagnostic_lines(directory, feedback):
    diagnostics = defaultdict(list)
    location = r"(?P<path>(?:frontend/|backend/)?src/[\w./@-]+)\((?P<line>\d+),\d+\)"
    for match in re.finditer(location, str(feedback).replace("\\", "/")):
        path = match["path"]
        if path.startswith("src/"):
            path = f"{directory}/{path}"
        diagnostics[path].append(int(match["line"]))
    return diagnostics


def implementation_sources(files, entry_points, feedback, *, recent=()):
    """Pin fresh local code near compiler diagnostics and likely edit points."""
    directory = files.scope[0]
    diagnostics = diagnostic_lines(directory, feedback)
    related = sorted(path for path in files.related_files if path.endswith((".ts", ".tsx", ".js", ".jsx")))
    files.implementation_entries = tuple(entry_points)
    candidates = dict.fromkeys((*diagnostics, *recent, *files.implementation_entries, *related))
    sources, remaining = {}, 36_000
    index_budget = 4_000
    for path in candidates:
        if remaining < 1:
            break
        if path not in files.available_paths or not path.startswith(f"{directory}/src/") or not files.can_read(path):
            continue
        target = files.path(path)
        if not target.is_file():
            continue
        content = read_source(target)
        if len(content) <= min(9000, remaining):
            sources[path] = {"content": content, "writable": files.can_write(path)}
            files.supplied_contents[path] = content
            files.supplied_content_references[path] = f"current_sources[{path}]"
            remaining -= len(content)
        elif path in diagnostics:
            lines = content.splitlines(keepends=True)
            excerpts = []
            windows = []
            for number in sorted(set(diagnostics[path])):
                start, end = max(1, number - 8), min(len(lines), number + 8)
                if start > end:
                    continue
                if windows and start <= windows[-1][1] + 1:
                    first = windows[-1][0]
                    if sum(map(len, lines[first - 1:end])) <= min(2500, remaining):
                        windows[-1] = (first, end)
                        continue
                windows.append((start, end))
            for start, end in windows:
                excerpt = "".join(lines[start - 1:end])
                if excerpt and len(excerpt) <= min(2500, remaining):
                    excerpts.append({"start_line": start, "end_line": end, "content": excerpt})
                    remaining -= len(excerpt)
            if excerpts:
                sources[path] = {"excerpts": excerpts, "writable": files.can_write(path)}
                digest = hashlib.sha256(content.encode()).hexdigest()
                files.read_excerpts.setdefault(path, []).extend(
                    {"sha256": digest, "start_line": item["start_line"], "end_line": item["end_line"]}
                    for item in excerpts)
        elif min(remaining, index_budget) >= 300:
            # Avoid a discovery round for a large page, shell or handler.
            entry = _index_source(files, path, content, "current_sources", min(1200, remaining, index_budget))
            if entry:
                sources[path] = {**entry, "writable": files.can_write(path)}
                remaining -= len(entry["line_index"])
                index_budget -= len(entry["line_index"])
    return sources


def related_files(output, requirements):
    """Load requirement files and already implemented shared pages/interactions."""
    index = output / ".arc" / FILE_LINKS
    links = read_artifact(output / ".arc", FILE_LINKS) if index.is_file() else {}
    result = set()
    for rid in requirements:
        for paths in links.get(rid, {}).values():
            result.update(paths)
    outline_path = output / ".arc/frontend_plan.json"
    if outline_path.is_file():
        outline = read_artifact(output / ".arc", outline_path.name)
        bindings = outline.get("requirements", {})
        pages = {pid for rid in requirements for pid in bindings.get(rid, [])}
        for rid, ids in bindings.items():
            if pages.intersection(ids):
                for stage in ("ui", "frontend"):
                    result.update(links.get(rid, {}).get(stage, []))
    for filename, stages in (("ui_design.json", ("ui", "frontend")),
            ("frontend_triggers.json", ("frontend",))):
        path = output / ".arc" / filename
        if outline_path.is_file() or not path.is_file():
            continue
        design = read_artifact(output / ".arc", filename)
        bindings = design.get("requirements", {})
        symbols = {symbol for rid in requirements for symbol in bindings.get(rid, [])}
        if filename == "ui_design.json":
            # Different controls on one page still share the same component files.
            roots = {}
            for uid in design.get("elements", {}):
                current, visited = uid, set()
                while current in design["elements"] and current not in visited:
                    visited.add(current)
                    parent = design["elements"][current].get("parent")
                    if parent is None:
                        break
                    current = parent
                roots[uid] = current
            symbols = {roots.get(symbol, symbol) for symbol in symbols}
            bindings = {rid: [roots.get(symbol, symbol) for symbol in ids]
                for rid, ids in bindings.items()}
        for rid, ids in bindings.items():
            if not symbols.intersection(ids):
                continue
            for stage in stages:
                result.update(links.get(rid, {}).get(stage, []))
    backend_graph = output / '.arc/backend_graph.json'
    if backend_graph.is_file():
        from infrastructure.stages.backend.graph import closure, roots
        graph = read_artifact(output / '.arc', backend_graph.name)
        for rid in requirements:
            for record in closure(graph, roots(graph, rid)).values():
                location = record.get('implementation')
                if isinstance(location, str):
                    target = output / location
                    if target.resolve().is_relative_to(output.resolve()) and target.is_file() and not target.is_symlink():
                        result.add(location)
    backend_plan = output / '.arc/backend_plan.json'
    module_map = output / '.arc/backend_module_implementation_files.json'
    if backend_plan.is_file() and module_map.is_file():
        from infrastructure.shared.agent.outlines import backend_items
        plan = read_artifact(output / '.arc', backend_plan.name)
        locations = read_artifact(output / '.arc', module_map.name)
        for rid in requirements:
            for identity in backend_items(plan, rid):
                location = locations.get(identity)
                if isinstance(location, str):
                    target = output / location
                    if target.resolve().is_relative_to(output.resolve()) and target.is_file() and not target.is_symlink():
                        result.add(location)
    schema = output / ".arc/db_schema.json"
    if schema.is_file():
        design = read_artifact(output / ".arc", "db_schema.json")
        entities = {field.split(".", 1)[0] for rid in requirements
            for field in design.get("requirements", {}).get(rid, [])
            if design.get('entities', {}).get(field.split('.', 1)[0], {}).get('origin') not in {'backend_platform', 'reference_target'}}
        for entity in entities:
            for folder in ("tables", "seeds"):
                relative = f"backend/src/db/{folder}/{entity}.sql"
                if (output / relative).is_file():
                    result.add(relative)
    return result


def project_files(output, scope):
    """Use actual configuration and fixture paths; do not infer business filenames."""
    paths = {"package.json"}
    if any(directory.startswith("frontend") for directory in scope):
        paths.update(("frontend/package.json", "frontend/tsconfig.json", "frontend/vite.config.ts",
            "frontend/src/main.tsx", "frontend/src/App.tsx", "frontend/src/style.css",
            "frontend/src/ui-runtime.ts", "frontend/tests/e2e/support/context.ts"))
        paths.update(path.relative_to(output).as_posix()
            for path in (output / "frontend").glob("playwright*.config.*")
            if path.is_file() and not path.is_symlink())
    if any(directory.startswith("backend") for directory in scope):
        paths.update(("backend/package.json", "backend/tsconfig.json", "backend/tsconfig.test.json",
            "backend/src/app.ts", "backend/src/server.ts", "backend/src/api/register.ts",
            "backend/src/api/types.ts", "backend/src/db/client.ts", "backend/src/db/initialize.ts",
            "backend/src/db/seed.ts", "backend/tests/support/context.ts", "backend/scripts/test-api.mjs"))
    return {path for path in paths if (output / path).is_file()}


def record_files(output, requirements, stage, paths):
    """Record edited files; references alone must not imply implementation ownership."""
    if not requirements or not paths:
        return
    path = output / ".arc" / FILE_LINKS
    links = read_artifact(output / ".arc", FILE_LINKS) if path.is_file() else {}
    for rid in requirements:
        stages = links.setdefault(rid, {})
        stages[stage] = sorted(set(stages.get(stage, [])) | set(paths))
    save_json(path, links)
