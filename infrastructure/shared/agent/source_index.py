"""Line navigation for large implementation files. Hints never replace a requested range."""

import re


PREVIEW_STAGES = {"backend_implementation", "frontend_implementation", "backend_tests"}
LARGE_SOURCE = 7_000
PREVIEW_CHARS = 2_800

# Match common landmarks in project sources, without requiring a parser or
# treating a match as evidence of behavior. Prefer test titles and entry points.
_CASE = re.compile(r"""\s*(?:await\s+)?(?:\w+\.)?(?:test|it|describe)\(\s*(['"`])(.+?)\1""")
_ROUTE = re.compile(r"""\s*\w+\.(get|post|put|delete|patch)\(\s*['"`]([^'"`]+)""")
_DECLARATION = re.compile(
    r"^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?"
    r"(function|class|interface|type|enum|const|def)\s+([\w$]+)")
_SELECTOR = re.compile(r"^([.#][\w-]+)\b[^{]*\{")


def line_index(lines, limit=1400):
    """A bounded list of real 1-based locations, including the tail of large files."""
    entries = []
    for number, line in enumerate(lines, 1):
        if match := _CASE.match(line):
            priority, label = 0, match[2]
        elif match := _ROUTE.match(line):
            priority, label = 0, f"{match[1]} {match[2]}"
        elif match := _DECLARATION.match(line):
            indent, kind, label = match.groups()
            if indent and kind == "const" and "=>" not in line:
                continue
            priority = 1 if kind in {"function", "class", "def"} else 2
        elif match := _SELECTOR.match(line):
            priority, label = 2, match[1]
        elif line.strip() == "return (":
            priority, label = 3, "return"
        else:
            continue
        entries.append((priority, number, f"{number} {label[:105]}"))
    selected = []
    for priority in range(4):
        group = [row for row in entries if row[0] == priority]
        if not group:
            continue
        size = sum(len(row[2]) + 1 for row in group)
        if size > limit:
            # Sample the whole file instead of hiding everything past a long preamble.
            count = len(group) * limit // size
            group = [group[i * (len(group) - 1) // max(count - 1, 1)] for i in range(count)]
        for _, number, text in group:
            if len(text) + 1 <= limit:
                selected.append((number, text))
                limit -= len(text) + 1
    return "\n".join(text for _, text in sorted(selected))


def preview_end(lines, last):
    """Stop at a full line. Explicit ranges always use the ordinary read path."""
    size = 0
    for number, line in enumerate(lines[:last], 1):
        size += len(line)
        if size > PREVIEW_CHARS:
            return number - 1
    return last
