"""Rank whole files and page oversized changes without deciding behavior from an index."""

from bisect import bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import PurePosixPath
import posixpath
import re


STANDARD_SOURCE_LIMIT = 96_000
SOURCE_LIMIT = 192_000
# Soft budget for secondary evidence. Large changes also get this much headroom.
SUPPORT_LIMIT = 16_000

_LOCAL_PATH = re.compile(r"""['"`](\.\.?/[^'"`\s]+)['"`]""")
_LITERAL = re.compile(r"""['"`]([^'"\n`]{1,256})['"`]""")
_SYMBOL = re.compile(r"[\w$]+")
_FUNCTION = re.compile(r"(?<![\w$])([\w$]+)\s*\(")


def _links(files):
    """Local references in either direction include callers as well as callees."""
    modules = defaultdict(set)
    for path in files:
        stem = posixpath.splitext(path)[0]
        modules[stem].add(path)
        if stem.endswith("/index"):
            modules[posixpath.dirname(stem)].add(path)
    dependencies, callers = defaultdict(set), defaultdict(set)
    for path, content in files.items():
        for specifier in _LOCAL_PATH.findall(content):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier))
            # Source imports can name a compiled extension or a directory entry.
            matches = {target} if target in files else (
                modules.get(target) or modules.get(posixpath.splitext(target)[0], ()))
            for other in matches:
                dependencies[path].add(other)
                callers[other].add(path)
    return dependencies, callers


def _task_files(files, task):
    """Exact operation, route, page and schema hints also work on no-edit rechecks."""
    literals, functions, names = set(), set(), set()
    for primitive in task.get("primitives", ()):
        if primitive.get("id"):
            literals.add(primitive["id"])
        signature = primitive.get("signature")
        if not isinstance(signature, str):
            continue
        _, _, route = signature.partition(" ")
        if route.startswith("/"):
            literals.add(route)
        elif match := _FUNCTION.search(signature):
            functions.add(match[1])
    for pid, page in task.get("pages", {}).items():
        if page.get("route") and page["route"] != "/":
            literals.add(page["route"])
        if isinstance(page.get("layout"), str):
            names.add(re.sub(r"\W", "", page["layout"].lower().removeprefix("ui-")))
        name = re.sub(r"\W", "", pid.lower().removeprefix("page-"))
        if name:
            names.update((name, name + "page"))
    for path, text in files.items():
        stem = PurePosixPath(path).stem
        if (re.sub(r"\W", "", stem.lower()) in names
                or literals and not literals.isdisjoint(_LITERAL.findall(text))
                or functions and not functions.isdisjoint(_FUNCTION.findall(text))):
            yield path


def collect_sources(files, task, limit=SOURCE_LIMIT, *, excerpts=None):
    """Keep complete numbered files. Use broad discovery if there is no reliable entry point."""
    changed = set(task["changed_paths"])
    shared = {path for consumer in task["accepted_consumers"].values() for path in consumer["shared_files"]}
    prior = {finding.get("path") for finding in task.get("previous_findings", [])}
    direct = set(_task_files(files, task))
    tables = {field.partition(".")[0] for field in task.get("canonical_fields", {})}
    schema = {path for path in files if path.endswith(".sql") and PurePosixPath(path).stem in tables}
    focus = (changed | shared | prior | direct | schema).intersection(files)
    dependencies, callers = _links(files)
    # Follow registration and layout chains back to the application entry.
    # A provider mounted by a caller may be absent from the edited page.
    parents = set()
    pending = list(focus)
    while pending:
        module = pending.pop()
        # A shared client or type library can have the entire application
        # as callers. Keep named consumers, without traversing all siblings.
        if len(callers[module]) > 4:
            continue
        for caller in callers[module] - focus - parents:
            parents.add(caller)
            pending.append(caller)
    linked = {dep for path in focus | parents for dep in dependencies[path]}
    # Include local helpers behind a narrow intermediary (e.g. store -> client).
    nested = {dep for path in linked - focus if len(dependencies[path]) <= 3
              for dep in dependencies[path]}
    terms = set(_SYMBOL.findall(" ".join([task["requirement"].get("name") or "", *task["check_ids"]]).lower()))
    named = {path for path in files if PurePosixPath(path).stem.lower() in terms}
    # Keep the original full budget for a small project, missing design or
    # an unrecognized source layout. Never fill a focused review alphabetically.
    focused = bool(direct or linked or parents) and sum(map(len, files.values())) > SUPPORT_LIMIT
    candidates = focus | parents | linked | named | nested if focused else files

    # Prefer providers used by the entry points over incidental imports from
    # bootstrap modules. Shared dependencies have stronger evidence of relevance.
    entry_points = (changed | direct | shared) & files.keys()
    providers = {dep for path in entry_points for dep in dependencies[path]}
    consumers = entry_points | providers | parents
    # A provider reached through both a focused module and its wiring is
    # stronger evidence than an unrelated import of the same wiring.
    common = {path for path in candidates if callers[path] & providers and len(callers[path] & consumers) >= 2}
    tiers = (changed, prior, shared, direct, parents, providers, common, schema, named, linked)

    def priority(path):
        tier = next((rank for rank, paths in enumerate(tiers) if path in paths), len(tiers))
        return (tier, -len(callers[path] & consumers), len(files[path]), path)

    sources = {}
    used = 0
    budget = min(STANDARD_SOURCE_LIMIT, limit)
    support = SUPPORT_LIMIT
    for path in sorted(candidates, key=priority):
        if not files[path].strip():
            continue
        if excerpts is not None and path in changed:
            if path not in excerpts:
                continue
            numbered = excerpts[path]
        else:
            numbered = "\n".join(f"{i}: {line}" for i, line in enumerate(files[path].splitlines(), 1))
        # Changed files are the first tier. Expand only for those files and
        # their supporting context, never to fill spare space with other code.
        size = used + len(numbered)
        if path in changed and size > STANDARD_SOURCE_LIMIT:
            budget = min(limit, size + SUPPORT_LIMIT)
        if size > budget:
            continue
        if focused and path not in focus and path not in parents:
            # Keep large direct helpers of a single edited module even when
            # they exceed the secondary budget. Avoid pulling every sibling
            # page or service through a shared registry.
            standalone = any(len(dependencies[owner]) <= 2 for owner in callers[path] & focus)
            # Let one shared provider finish the remaining soft budget. The
            # hard source limit above still applies to every file.
            finish_provider = path in common and support > 0
            if len(numbered) > support and path not in named and not finish_provider and not standalone:
                continue
            support -= len(numbered)
        sources[path] = numbered
        used = size
    return sources


# Navigation only. Coverage is determined by the diff, never by symbol matching.
_BOUNDARY = re.compile(
    r"^(?:(?:export |default |async )*(?:function|class|const|interface|type|def)\s+([\w$]+)"
    r"|[ \t]{0,4}[\w$.]+\.(?:get|put|post|patch|delete|authorized|route)\s*\()")


def _changed_blocks(path, before, current, task):
    """Keep every changed block and every removed line, plus useful nearby definitions."""
    lines = current.splitlines()
    old = before.splitlines()
    starts = [0]
    definitions = {}
    for i, line in enumerate(lines):
        if match := _BOUNDARY.match(line):
            if i:
                starts.append(i)
            if match[1]:
                definitions[match[1]] = len(starts) - 1
    starts.append(len(lines))
    blocks, removed = set(), []
    for tag, a, b, c, d in SequenceMatcher(None, old, lines).get_opcodes():
        if tag == "equal":
            continue
        if b > a:
            removed.append({"path": path, "before_line": a + 1, "current_line": c + 1,
                            "before": "\n".join(old[a:b])})
        # Include both sides of a deletion or insertion at a block boundary.
        first = bisect_right(starts, max(0, c - 1)) - 1
        last = min(len(starts) - 2, bisect_right(starts, d) - 1)
        blocks.update(range(first, last + 1))
    if not blocks:
        blocks.update(range(len(starts) - 1))
    anchors = {0}
    for item in task.get("previous_findings", []):
        if item.get("path") == path and type(item.get("line")) is int:
            anchors.add(min(len(starts) - 2, bisect_right(starts, max(0, item["line"] - 1)) - 1))
    for item in task.get("primitives", []):
        signature = item.get("signature")
        if isinstance(signature, str) and (match := _FUNCTION.search(signature)) and match[1] in definitions:
            anchors.add(definitions[match[1]])
    for i in blocks:
        for line in lines[starts[i]:starts[i+1]]:
            anchors.update(definitions[name] for name in _FUNCTION.findall(line) if name in definitions)

    def numbered(index):
        return "\n".join(f"{i+1}: {lines[i]}" for i in range(starts[index], starts[index+1]))

    return ([numbered(i) for i in sorted(blocks)], [numbered(i) for i in sorted(anchors - blocks)], removed)


def change_pages(files, task, before, limit=SOURCE_LIMIT):
    """Page complete changed blocks. Return no pages when exact coverage cannot be guaranteed."""
    if before is None:
        return []
    required, support, removed = [], [], []
    for path in task["changed_paths"]:
        if not files.get(path, "").strip():
            return []
        blocks, anchors, deleted = _changed_blocks(path, before.get(path, ""), files[path], task)
        required.extend((path, block) for block in blocks)
        support.extend((path, block) for block in anchors)
        removed.extend(deleted)
    old_size = sum(len(item["before"]) for item in removed)
    available = limit - old_size
    if not required or available <= 0:
        return []
    pages = []
    current, used = {}, 0
    for path, block in required:
        if len(block) > available:
            return []
        if current and used + len(block) + 1 > available - min(SUPPORT_LIMIT, available // 8):
            pages.append(current)
            current, used = {}, 0
        current.setdefault(path, []).append(block)
        used += len(block) + 1
    pages.append(current)
    result = []
    for page in pages:
        spare = available - sum(len(block) + 1 for blocks in page.values() for block in blocks)
        for path, block in support:
            if len(block) + 1 <= spare:
                page.setdefault(path, []).append(block)
                spare -= len(block) + 1
        excerpts = {p: "\n".join(sorted(parts, key=lambda s: int(s.partition(":")[0])))
                    for p, parts in page.items()}
        sources = collect_sources(files, task, limit=available, excerpts=excerpts)
        if excerpts.keys() - sources.keys():
            return []
        result.append((sources, removed))
    return result
