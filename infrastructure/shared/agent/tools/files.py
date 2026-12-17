"""Workspace-relative file reading and exact local editing operations."""

from infrastructure.shared.agent.files import EXCLUDED, unchanged_placeholder
from infrastructure.shared.agent.source_index import LARGE_SOURCE, PREVIEW_STAGES, line_index, preview_end
from infrastructure.utils.files import normalize_newlines, read_source
from infrastructure.utils.paths import check_path_case, relative_path
from difflib import get_close_matches, SequenceMatcher
import hashlib
import re


class FileToolError(ValueError):
    def __init__(self, code, message, path=None, **details):
        super().__init__(message)
        self.feedback = {"code": code, "message": message, **details}
        if path is not None:
            self.feedback["path"] = path


def workspace_path(root, path):
    """Translate a portable model path into a native path inside the project."""
    parts = relative_path(path).parts
    if any(part in EXCLUDED for part in parts):
        raise FileToolError("EXCLUDED_DIRECTORY", "Dependency and build directories are unavailable. "
                            "Use project examples or package manifests.", path)
    if any(part.startswith(".") for part in parts) or parts[:2] == ("backend", "data"):
        raise FileToolError("INVALID_PATH", "Use a project source/configuration path", path)
    check_path_case(root, path)
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise FileToolError("INVALID_PATH", "Symlinks are not allowed", path)
    if not current.resolve().is_relative_to(root.resolve()):
        raise FileToolError("INVALID_PATH", "Use a file inside the working directory", path)
    if current.is_dir():
        candidates = sorted(child.relative_to(root).as_posix() for child in current.iterdir()
            if child.is_file() and not child.is_symlink() and not child.name.startswith("."))[:8]
        raise FileToolError("PATH_IS_DIRECTORY", "read_file expects a file, not a directory. Choose a concrete file path.",
            path, available_files=candidates)
    return current


def _covered(excerpts, digest, start, end):
    """Only combine earlier reads from exactly the current file revision."""
    for item in sorted(excerpts, key=lambda row: row["start_line"]):
        if item.get("sha256") != digest:
            continue
        if item["start_line"] > start:
            break
        start = max(start, item["end_line"] + 1)
        if start > end:
            return True
    return False


def _unseen_edges(excerpts, digest, first, last):
    """Keep the request contiguous, trimming only visible, unchanged prefix/suffix ranges."""
    ranges = sorted((r["start_line"], r["end_line"]) for r in excerpts if r.get("sha256") == digest)
    for a, b in ranges:
        if a <= first <= b:
            first = b + 1
    for a, b in reversed(ranges):
        if a <= last <= b:
            last = a - 1
    return first, last


def read_file(files, path, start_line=None, end_line=None):
    """Read the requested lines only; reading never expands the pinned source context."""
    target = files.path(path)
    if not files.can_read(path):
        raise FileToolError("READ_NOT_ALLOWED", "This task cannot read this file", path)
    if not target.is_file():
        candidates = files.available_paths
        if files.readable is not None:
            candidates = candidates.intersection(files.readable)
        suggested = get_close_matches(path, sorted(candidates), n=4, cutoff=0.45)
        message = "This file does not exist. Use a supplied path or one of the suggested existing files."
        raise FileToolError("FILE_NOT_FOUND", message, path, suggested_paths=suggested)
    automatic = start_line is None and end_line is None and files.stage in PREVIEW_STAGES
    if start_line is None:
        start_line = 1
    if type(start_line) is not int or start_line < 1 or (end_line is not None and
            (type(end_line) is not int or end_line < start_line)):
        raise FileToolError("INVALID_LINE_RANGE", "Use positive, inclusive line numbers", path)
    content = read_source(target)
    digest = hashlib.sha256(content.encode()).hexdigest()
    lines = content.splitlines(keepends=True)
    requested_end = min(end_line if end_line is not None else len(lines), len(lines))
    if files.stage in PREVIEW_STAGES:
        end_line = min(end_line if end_line is not None else len(lines), start_line + 299)
    elif files.stage in {'backend', 'frontend', 'ui'}:
        end_line = min(end_line if end_line is not None else start_line + 399, start_line + 1999)
    last = min(end_line if end_line is not None else len(lines), len(lines))
    reference = None
    if files.supplied_contents.get(path) == content:
        reference = getattr(files, 'supplied_content_references', {}).get(path, f"files[{path}]")
    elif _covered(files.read_excerpts.get(path, []), digest, start_line, last):
        reference = f"earlier source ranges for {path}"
    elif automatic and len(content) > LARGE_SOURCE:
        last = preview_end(lines, last)
        if not last:
            return {"path": path, "sha256": digest, "total_lines": len(lines), "partial": True,
                    "writable": files.can_write(path), "line_index": line_index(lines),
                    "next_action": "First line exceeds the preview limit. Request explicit start_line and end_line."}
        if _covered(files.read_excerpts.get(path, []), digest, start_line, last):
            reference = f"earlier preview for {path}"
    if reference:
        partial = last < requested_end
        return {"path": path, "cached": True, "context_reference": reference, "sha256": digest,
            "partial": partial,
            "next_action": ("Use explicit start_line and end_line for missing ranges." if partial else
                            "Reuse the unchanged supplied content at context_reference; no new file evidence."),
            "start_line": start_line, "end_line": last, "total_lines": len(lines),
            "writable": files.can_write(path)}
    reuse = []
    if not automatic and files.stage in PREVIEW_STAGES and last >= start_line:
        first, end = _unseen_edges(files.read_excerpts.get(path, []), digest, start_line, last)
        if first > start_line:
            reuse.append(f"{start_line}-{first - 1}")
        if last > end:
            reuse.append(f"{end + 1}-{last}")
        start_line, last = first, end
    excerpt = {"path": path, "sha256": digest, "content": "".join(lines[start_line - 1:last]), "start_line": start_line,
        "end_line": last, "total_lines": len(lines), "writable": files.can_write(path)}
    if reuse:
        excerpt["reuse_earlier_lines"] = reuse
    if automatic and last < len(lines):
        excerpt["partial"] = True
        indexed_digest, location = files.supplied_indexes.get(path, (None, None))
        if indexed_digest == digest:
            excerpt["index_reference"] = location
        else:
            excerpt["line_index"] = line_index(lines)
        excerpt["next_action"] = "Partial preview. Read needed ranges by start_line and end_line together before editing."
    elif end_line is not None and end_line < requested_end:
        excerpt.update(partial=True, next_action=f"Continue from line {end_line + 1} if needed.")
    files.read_excerpts.setdefault(path, []).append({
        "sha256": digest, "start_line": start_line, "end_line": last})
    return excerpt


def edit_locations(lines, spans):
    """Point into the unchanged file without echoing the proposed rewrite."""
    locations = []
    for tag, start, end, _, _ in spans:
        if tag == "equal":
            continue
        if start == end:
            locations.append({"insert_before_line": start + 1} if start < len(lines) else {"append": True})
        else:
            locations.append({"start_line": start + 1, "end_line": end,
                              "first_line": lines[start].strip()[:100]})
        if len(locations) == 3:
            break
    return locations


def edit_file(files, path, operation, new_content, old_content=""):
    """Stage a create, unique exact replacement, prepend or append in the current batch."""
    requested_target = files.path(path)
    if not files.can_write(path):
        raise FileToolError("WRITE_NOT_ALLOWED", "File is outside this task's writable scope", path)
    if not isinstance(new_content, str) or not isinstance(old_content, str):
        raise FileToolError("INVALID_ARGUMENTS", "old_content and new_content must be strings", path)
    new_content, old_content = normalize_newlines(new_content), normalize_newlines(old_content)
    target = requested_target
    current = files._pending.get(path, read_source(target) if target.is_file() else None)
    adaptation = {}
    if operation == "create":
        if current is not None:
            raise FileToolError("FILE_ALREADY_EXISTS", "This file already exists. Read and edit it locally.",
                path)
        if old_content:
            raise FileToolError("INVALID_ARGUMENTS", "create requires empty old_content", path)
        updated = new_content
    elif operation in {"replace", "prepend", "append"}:
        if current is None:
            raise FileToolError("FILE_NOT_FOUND", "Use create for a missing file", path)
        if operation == "replace":
            if not old_content:
                raise FileToolError("INVALID_ARGUMENTS", "replace requires nonempty exact old_content", path)
            if (current.strip() and old_content.strip() == current.strip()
                    and path not in getattr(files, 'replaceable_files', set())
                    and not unchanged_placeholder(path, current)):
                old_lines, new_lines = current.splitlines(keepends=True), new_content.splitlines(keepends=True)
                spans = SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes()
                retained = sum(i2-i1 for tag,i1,i2,j1,j2 in spans if tag == 'equal')
                deleted = sum(i2-i1 for tag,i1,i2,j1,j2 in spans if tag == 'delete')
                scaffold = re.sub(r'(?m)^\s*//[^\n]*\n', '', current)
                empty_stub = re.fullmatch(r'(?:\s*import\s+type\b[^;]+;\s*)+export\s+function\s+\w+\([^)]*\)\s*(?::[^{}]+)?\s*\{\s*\}\s*', scaffold)
                if empty_stub or retained >= max(1, len(old_lines) * .7) and deleted <= len(old_lines) * .15:
                    # The exact old snapshot is known. Adapt a mostly unchanged full
                    # proposal to its local hunks, then run normal compile/regression.
                    old_content = current
                    adaptation = {'adapted_to_local_diff': True,
                        'changed_hunks': sum(tag != 'equal' for tag,*_ in spans)}
                else:
                    raise FileToolError("WHOLE_FILE_REPLACEMENT_NOT_ALLOWED",
                        "Whole-file replacement rejected. Edit one local block at a time.",
                        path, suggested_spans=edit_locations(old_lines, spans),
                        retained_lines=retained, total_lines=len(old_lines))
            first = current.find(old_content)
            count = 0 if first < 0 else (2 if current.find(old_content, first + 1) >= 0 else 1)
            if count != 1:
                lines = current.splitlines()
                locations = []
                if count:
                    cursor = 0
                    while len(locations) < 3:
                        found = current.find(old_content, cursor)
                        if found < 0:
                            break
                        line = current.count("\n", 0, found) + 1
                        first, last = max(1, line - 2), min(len(lines), line + old_content.count("\n") + 2)
                        excerpt = "\n".join(f"{n}: {lines[n-1][:180]}" for n in range(first, last + 1))
                        locations.append({"start_line": first, "end_line": last, "content": excerpt[:900]})
                        cursor = found + max(1, len(old_content))
                else:
                    anchor = old_content.splitlines()[0].strip() if old_content.splitlines() else ""
                    if anchor:
                        ranked = sorted(enumerate(lines, 1),
                            key=lambda item: SequenceMatcher(None, anchor, item[1].strip()).ratio(), reverse=True)
                        for line, similarity in ranked[:3]:
                            if similarity < 0.35:
                                break
                            first, last = max(1, line - 2), min(len(lines), line + 2)
                            locations.append({"start_line": first, "end_line": last,
                                              "content": "\n".join(f"{n}: {lines[n-1][:180]}" for n in range(first, last + 1))})
                raise FileToolError("OLD_CONTENT_NOT_FOUND" if count == 0 else "OLD_CONTENT_NOT_UNIQUE",
                    f"Expected exactly one old_content match, found {count}; inspect the candidate lines and retry",
                    path, candidate_locations=locations)
            updated = current.replace(old_content, new_content, 1)
        else:
            if old_content:
                raise FileToolError("INVALID_ARGUMENTS", "Boundary insertion requires empty old_content", path)
            updated = new_content + current if operation == "prepend" else current + new_content
    else:
        raise FileToolError("INVALID_OPERATION", "Use create, replace, prepend or append", path)
    files._pending[path] = updated
    if (files.stage in {"backend_implementation", "frontend_implementation", "backend_tests"}
            and len(updated) > len(current or "") and (len(updated) > 30_000 or updated.count("\n") >= 500)):
        adaptation["next_action"] = ("Saved. This module is large. Put new independent behavior in a separate "
                                     "module and make only local wiring or related edits here.")
    return {"path": path, "operation": operation, **adaptation}
