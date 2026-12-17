"""Bound source discovery between saved edits, independently of the turn budget."""

from dataclasses import replace
from functools import partial
import json
from itertools import zip_longest

from infrastructure.utils.files import read_source
from .context import diagnostic_lines, request_sites
from .tools.files import FileToolError


DISCOVERY = {"search_files", "list_files", "search_backend_primitives"}


class WorkspaceFocus:
    def __init__(self, files):
        self.files = files
        self.related = set()
        self.edits = {}
        self.diagnostics = []
        self.version = 0
        self.reset()

    def reset(self):
        self.paths = set()
        self.retry_path = None
        self.retry_used = False
        self.searches = self.reads = self.extra = self.quiet = 0

    def bind(self, tools):
        for name in (DISCOVERY | {"read_file", "edit_file"}) & tools.keys():
            tool = tools[name]
            schema = tool.parameters
            if name == "read_file":
                reason = {"type": "string", "description":
                          "Name the missing symbol or diagnostic for a targeted extra read (explicit range, <=180 lines)."}
                schema = {**schema, "properties": {**schema["properties"], "reason": reason}}
            tools[name] = replace(tool, parameters=schema, handler=partial(self.call, tool))

    def restrict(self, definitions):
        if self.searches >= 3 or self.quiet >= 3:
            definitions[:] = [d for d in definitions if d["function"]["name"] not in DISCOVERY]
        if self.retry_path is None and self.extra >= 2 and (self.quiet >= 5 or self.reads >= 10):
            definitions[:] = [d for d in definitions if d["function"]["name"] != "read_file"]
        for definition in definitions:
            spec = definition["function"]
            if spec["name"] == "read_file":
                spec["description"] = spec["description"].replace("up to 2000 lines", "up to 300 lines")
                spec["description"] += (" Use supplied evidence first. Up to 6 related paths and 10 reads "
                    "before a saved edit, 300 lines each. Two extra targeted reads with reason. "
                    "Never make placeholder edits to unlock reads.")
                if self.quiet >= 5 or self.reads >= 10:
                    spec["description"] += " Only targeted reads with reason remain."

    def call(self, tool, **args):
        if tool.name == "edit_file":
            try:
                result = tool.handler(**args)
            except FileToolError as error:
                if not self.retry_used and error.feedback["code"] in {
                        "OLD_CONTENT_NOT_FOUND", "OLD_CONTENT_NOT_UNIQUE", "FILE_ALREADY_EXISTS"}:
                    self.retry_path = args["path"]
                    error.feedback["retry"] = "One exact read of this path (<=180 lines with reason) remains available."
                raise
            for change in self.files.last_changes:
                before, after = change["before"], change["after"]
                if before == after:
                    continue
                path = change["path"]
                self.edits.pop(path, None)
                pairs = zip_longest((before or "").splitlines(keepends=True), after.splitlines(keepends=True))
                self.edits[path] = next((i for i, (a, b) in enumerate(pairs, 1) if a != b), 1)
                self.version += 1
                self.reset()
            return result
        if tool.name in DISCOVERY:
            if self.searches >= 3 or self.quiet >= 3:
                raise ValueError("Discovery complete. Use supplied evidence or read a specific missing range.")
            self.searches += 1
            result = tool.handler(**args)
            if tool.name == "search_files":
                self.related.update(result.get("matches", {}))
            return result

        return self._read(tool, args)

    def _read(self, tool, args):
        path = args.get("path")
        reason = args.pop("reason", "")
        first, last = args.get("start_line"), args.get("end_line")
        related = (path in self.related or path in self.files.related_files or
                   path in self.files.supplied_contents or path in self.files.supplied_indexes)
        if (not related or self.quiet >= 5 or self.reads >= 10 or
                (len(self.paths) >= 6 and path not in self.paths)):
            if self.extra >= 2 and (not path or path != self.retry_path):
                raise ValueError("Read allowance used. Apply supported changes or report the exact blocker.")
            if not (isinstance(reason, str) and reason.strip() and type(first) is int
                    and type(last) is int and 0 <= last - first < 180):
                raise ValueError("For missing evidence name the symbol in reason and give a range of up to 180 lines.")
            if self.extra >= 2:
                self.retry_path = None
                self.retry_used = True
            else:
                self.extra += 1
        else:
            self.paths.add(path)
            self.reads += 1
        maximum = 180 if reason else 300
        effective_first = first if first is not None else 1
        if last is not None and last - effective_first + 1 > maximum:
            raise ValueError(f"Read at most {maximum} lines per call; split the requested range.")
        if first is not None and last is None:
            args["end_line"] = first + maximum - 1
        return tool.handler(**args)

    def focus_diagnostics(self, feedback):
        self.diagnostics.clear()
        if feedback and getattr(self.files, "scope", None):
            for path, numbers in diagnostic_lines(self.files.scope[0], feedback).items():
                if path in self.files.available_paths:
                    self.related.add(path)
                    self.diagnostics.extend((path, n) for n in numbers[:3])

    def excerpts(self, tests, batch, evidence=None, limit=12_000):
        """Use current source coordinates, never inferred coverage or cached edit text."""
        self.related.update(tests)
        ids = {key for kind, key in batch if kind in {"primitives", "api_contracts"}}
        locations = self.diagnostics[:6] + list(reversed(self.edits.items()))[:4]
        evidence = evidence or {}
        related = evidence.get("primitives", [])
        if "apis" in evidence:
            related = [{"id": key, **row} for key, row in evidence["apis"].items() if isinstance(row, dict)]
        inline = evidence.get("excerpts")
        for row in related:
            for ref in row.get("source_refs", []):
                path, _, span = ref.rpartition(":")
                line = span.partition("-")[0]
                if path and line.isdecimal():
                    self.related.add(path)
                    if row["id"] in ids and not (isinstance(inline, dict) and ref in inline):
                        locations.append((path, int(line)))
        sources = {}
        for path in dict.fromkeys([*(p for p, _ in locations), *tests]):
            if (path in self.files.supplied_contents or path not in self.files.available_paths
                    or not self.files.can_read(path)):
                continue
            target = self.files.path(path)
            if not target.is_file() or target.stat().st_size > 1_000_000:
                continue
            text = read_source(target)
            sources[path] = text.splitlines()
            if path in tests:
                locations.extend((path, n) for key, n in request_sites(text) if key in ids)
        result, seen = [], set()
        for path, number in locations:
            if path not in sources or (path, number) in seen:
                continue
            start = max(1, number - 2)
            lines = sources[path][start - 1:number + 5]
            item = {"path": path, "start_line": start, "content": "\n".join(lines)}
            cost = len(json.dumps(item, ensure_ascii=False).encode())
            if lines and cost <= limit:
                result.append(item)
                limit -= cost
                seen.update((path, n) for n in range(start, start + len(lines)))
        return result
