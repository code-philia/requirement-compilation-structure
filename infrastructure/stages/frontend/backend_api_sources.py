"""Locate backend source evidence for declared routes and data-access functions."""

from collections import defaultdict
from pathlib import Path
import re

from infrastructure.shared.agent.files import source_paths
from infrastructure.utils.files import read_source


METHOD = r"get|post|put|patch|delete|head|options"
ROUTE = re.compile(
    rf"(?m)^[ \t]*(?:[\w$.]+\.)"
    rf"(?:(?P<direct>{METHOD})\(\s*|authorized\(\s*['\"](?P<protected>{METHOD})['\"]\s*,\s*)"
    r"['\"](?P<path>/[^'\"\r\n]*)['\"]\s*,"
)
REGISTRY = re.compile(
    r"(?m)^[ \t]*register(?:Authorized|Public)?Endpoint\(\s*[\w$.]+\s*,\s*['\"](?P<id>[^'\"\r\n]+)['\"]"
)
IMPORT = re.compile(r"(?m)^\s*import\s*\{([^{}]+)\}\s*from\s*['\"](\.[^'\"]+)['\"]")
DEFINITION = re.compile(r"(?m)^(?:export\s+)?(?:async\s+)?(?:function|const)\s+(\w+)\b")
PARAMETER = re.compile(r"(?<=/)(?::[\w]+|\{[\w]+\})(?=/|$)")


def _route_key(method, route):
    return method.lower(), PARAMETER.sub("{}", route.rstrip("/") or "/")


def repair_sources(implementations):
    """Share identical source excerpts across APIs without losing locations or lookup status."""
    sources, apis = {}, {}
    for aid, evidence in implementations.items():
        excerpts = []
        for item in evidence.get("excerpts", []):
            ref = sources.setdefault(item["source"], f"S{len(sources) + 1}")
            excerpts.append({**{k: v for k, v in item.items() if k != "source"}, "source_ref": ref})
        apis[aid] = {**evidence, "excerpts": excerpts}
    return {"apis": apis, "sources": {ref: source for source, ref in sources.items()}}


class BackendApiSources:
    """Index direct route registrations and statically imported helpers."""

    def __init__(self, output):
        self.output = Path(output).resolve()
        self.sources = {}
        self.routes = defaultdict(list)
        self.registrations = defaultdict(list)
        self.definitions = defaultdict(list)
        for relative in source_paths(self.output, "backend/src"):
            if not relative.endswith((".ts", ".js")) or relative.endswith(".d.ts"):
                continue
            try:
                source = read_source(self.output / relative)
            except (OSError, UnicodeError):
                continue
            self.sources[relative] = source
            for match in DEFINITION.finditer(source):
                self.definitions[match[1]].append((relative, source.count("\n", 0, match.start())))
            matches = sorted([*ROUTE.finditer(source), *REGISTRY.finditer(source)], key=lambda match: match.start())
            for index, match in enumerate(matches):
                start = source.count("\n", 0, match.start())
                end = source.count("\n", 0, matches[index + 1].start()) if index + 1 < len(matches) else None
                excerpt = {"kind": "route", **self._snippet(relative, start, end)}
                if match.re is REGISTRY:
                    self.registrations[match["id"]].append(excerpt)
                else:
                    self.routes[_route_key(match["direct"] or match["protected"], match["path"])].append(excerpt)

    def _snippet(self, path, start, stop=None, *, limit=40):
        lines = self.sources[path].splitlines()
        end = min(len(lines), start + limit, len(lines) if stop is None else stop)
        indent = len(lines[start]) - len(lines[start].lstrip())
        for index in range(start + 1, end):
            line = lines[index]
            if line.strip() and len(line) - len(line.lstrip()) == indent and re.fullmatch(
                r"\s*\}(?:\)*;?)\s*", line
            ):
                end = index + 1
                break
        return {"path": path, "start_line": start + 1, "end_line": end,
                "source": "\n".join(lines[start:end])}

    def _helpers(self, route):
        path, body = route["path"], route["source"]
        files_for_symbol = {match[1]: path for match in DEFINITION.finditer(self.sources[path])}
        for match in IMPORT.finditer(self.sources[path]):
            target = (self.output / path).parent / match[2]
            target = target.resolve()
            if not target.is_relative_to(self.output):
                continue
            relative = target.relative_to(self.output).as_posix()
            if relative not in self.sources and target.suffix == ".js":
                relative = target.with_suffix(".ts").relative_to(self.output).as_posix()
            if relative not in self.sources:
                continue
            for specifier in match[1].split(","):
                names = re.fullmatch(r"\s*(\w+)(?:\s+as\s+(\w+))?\s*", specifier)
                if names:
                    files_for_symbol[names[2] or names[1]] = (relative, names[1])

        helpers = []
        for name, location in files_for_symbol.items():
            if not re.search(rf"\b{re.escape(name)}\s*(?:\(|[,);])", body):
                continue
            helper_path, symbol = (location, name) if isinstance(location, str) else location
            definition = next((match for match in DEFINITION.finditer(self.sources[helper_path])
                               if match[1] == symbol), None)
            if definition is None:
                continue
            start = self.sources[helper_path].count("\n", 0, definition.start())
            if helper_path == path and start + 1 >= route["start_line"] and start + 1 <= route["end_line"]:
                continue
            priority = bool(re.search(r"parse|validat|normaliz|decode|handler", name, re.I))
            helpers.append((not priority, helper_path, start))
        result = []
        for low_priority, helper_path, start in sorted(helpers)[:4]:
            source = self.sources[helper_path]
            if not low_priority and helper_path != path and source.count("\n") <= 125:
                # Small validator modules contain constants shared by several routes.
                excerpt = {"path": helper_path, "start_line": 1, "end_line": len(source.splitlines()),
                           "source": source}
            else:
                excerpt = self._snippet(helper_path, start, limit=24)
            excerpt = {"kind": "helper" if low_priority else "validator", **excerpt}
            if excerpt not in result:
                result.append(excerpt)
        return result

    def _routes(self, api_id, contracts):
        routes = list(self.registrations.get(api_id, []))
        relative_routes = []
        for contract in contracts:
            pieces = contract["primitive"].get("signature", "").split(maxsplit=1)
            if len(pieces) == 2:
                for excerpt in self.routes.get(_route_key(*pieces), []):
                    if excerpt not in routes:
                        routes.append(excerpt)
                method, path = pieces
                # Try the local router path as a source lookup. The mount may supply the prefix.
                if path.startswith("/api/"):
                    for excerpt in self.routes.get(_route_key(method, path.removeprefix("/api")), []):
                        if excerpt not in relative_routes:
                            relative_routes.append(excerpt)
        if routes:
            status = "LOCATED" if len(routes) == 1 else "MULTIPLE_MATCHES"
        else:
            status = "SOURCE_CANDIDATE" if relative_routes else "NOT_LOCATED"
        return status, (routes or relative_routes)[:3]

    def route_hints(self, paths, limit=12):
        """Show literal registrations in this leaf's edited files when design evidence is missing."""
        owned = set(paths)
        hints = []
        for routes in self.routes.values():
            for route in routes:
                if route["path"] in owned:
                    line = route["source"].splitlines()[0].strip()
                    hints.append(f"{route['path']}:{route['start_line']} {line[:160]}")
                    if len(hints) >= limit:
                        return hints
        return hints

    def route_locations(self, apis):
        """Only navigation hints for the test author. No helper expansion or implementation bodies."""
        locations = {}
        for api in apis:
            _, routes = self._routes(api["id"], [{"primitive": api}])
            if routes:
                locations[api["id"]] = [f"{item['path']}:{item['start_line']}" for item in routes]
        return locations

    def locate(self, api_id, contracts):
        status, routes = self._routes(api_id, contracts)
        excerpts = []
        for route in routes:
            for excerpt in (route, *self._helpers(route)):
                if excerpt not in excerpts:
                    excerpts.append(excerpt)
        return {"status": status, "excerpts": excerpts}

    def locate_primitive(self, primitive):
        if primitive["type"] == "api":
            return self.locate(primitive["id"], [{"primitive": primitive}])
        name = re.search(r"\b(\w+)\s*\(", primitive.get("signature", ""))
        definitions = self.definitions.get(name[1], []) if name else []
        excerpts = [{"kind": "db_access", **self._snippet(path, line)} for path, line in definitions[:3]]
        if not excerpts:
            status = "NOT_LOCATED"
        else:
            status = "SOURCE_CANDIDATE" if len(definitions) == 1 else "MULTIPLE_MATCHES"
        return {"status": status, "excerpts": excerpts}

    def context(self, records):
        """Include source excerpts for selected primitives and deduplicate locations."""
        primitives, excerpts = [], {}
        for row in records:
            primitive = row["primitive"]
            implementation = self.locate_primitive(primitive)
            references = []
            for excerpt in implementation["excerpts"]:
                ref = f'{excerpt["path"]}:{excerpt["start_line"]}-{excerpt["end_line"]}'
                references.append(ref)
                excerpts.setdefault(ref, excerpt["source"])
            primitives.append({"requirement_id": row["requirement_id"], "id": primitive["id"],
                               "status": implementation["status"], "source_refs": references})
        return {"primitives": primitives, "excerpts": excerpts}
