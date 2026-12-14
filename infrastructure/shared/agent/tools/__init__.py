"""Shared file-tool execution and public interfaces for compiler agents."""

from copy import deepcopy
from difflib import SequenceMatcher
from pathlib import Path
import shutil
import sys

from infrastructure.shared.agent.context import FILE_LINKS, project_files, related_files, record_files
from infrastructure.shared.agent.files import editable_application_path, source_paths
from infrastructure.utils.files import read_source, save_bytes, save_text

from .files import FileToolError, edit_locations, workspace_path
from infrastructure.shared.agent.testing_reference import ROOT as TEST_REFERENCE_ROOT
from .schemas import TOOL_REGISTRY


class FileTools:
    """One scoped read/write workspace with automatic requirement-file associations."""

    def __init__(self, output, scope, *, requirements=(), stage, files=(), writable=None,
            readable=None, allow_write=None, discovery=False, references=None):
        self.output = Path(output).resolve()
        self.scope = tuple(scope)
        if not self.scope:
            raise ValueError("Implementation requires at least one project scope")
        for directory in self.scope:
            if not directory or Path(directory).is_absolute() or ".." in Path(directory).parts or directory.startswith("."):
                raise ValueError(f"Invalid project scope: {directory}")
        self.requirements = list(dict.fromkeys(requirements))
        self.stage = stage
        self.reference_roots = {}
        mounted = dict(references or {})
        if stage in {'backend', 'frontend', 'ui'}:
            mounted['references/testing'] = TEST_REFERENCE_ROOT
        for prefix, directory in mounted.items():
            if not prefix.startswith("references/") or '\\' in prefix or any(not part or part.startswith('.') for part in prefix.split('/')):
                raise ValueError("Readonly references require a references/NAME virtual prefix")
            root = Path(directory).resolve()
            if not root.is_dir():
                raise ValueError(f"Missing readonly reference root {prefix}")
            self.reference_roots[prefix] = root
        self.discovery = discovery
        self.tool_registry = {name:entry for name,entry in TOOL_REGISTRY.items()
            if name != "bash" and (discovery or name not in {"list_files","search_files"})}
        if sys.platform != "linux" or not shutil.which("bwrap"):
            self.tool_registry.pop("bash", None)
        self.related_files = set(files) | related_files(self.output, self.requirements)
        self.files = self.related_files | project_files(self.output, self.scope)
        self.writable = set(writable) if writable is not None else None
        self.allow_write = allow_write
        self.readable = set(readable) if readable is not None else None
        if self.readable is not None:
            self.files.intersection_update(self.readable)
        self.changed_paths, self.last_changes = set(), []
        self.discovery_cache, self.discovery_seen = {}, set()
        self.discovery_no_progress = 0
        self.empty_queries = 0
        self.available_paths = set(self.files)
        for directory in self.scope:
            self.available_paths.update(source_paths(self.output, directory))
        for prefix, root in self.reference_roots.items():
            self.available_paths.update(prefix+'/'+path for path in source_paths(root,''))
        self.available_paths = {path for path in self.available_paths if self.can_read(path)}
        self.supplied_contents, self.read_excerpts, self._pending = {}, {}, {}
        self.supplied_content_references = {}
        self.supplied_indexes = {}
        for path in self.files:
            self.path(path)

    def path(self, path):
        for prefix, root in sorted(self.reference_roots.items(),key=lambda item:-len(item[0])):
            if path == prefix:
                raise FileToolError("PATH_IS_DIRECTORY", "Use list_files for reference directories", path)
            if path.startswith(prefix+'/'):
                return workspace_path(root,path[len(prefix)+1:])
        return workspace_path(self.output, path)

    def is_reference(self, path):
        return any(path==prefix or path.startswith(prefix+'/') for prefix in self.reference_roots)

    def in_scope(self, path):
        return any(path == directory or path.startswith(directory.rstrip("/") + "/") for directory in self.scope)

    def can_read(self, path):
        if self.readable is not None:
            return path in self.readable
        return self.is_reference(path) or self.in_scope(path) or path in self.files

    def can_write(self, path):
        from infrastructure.shared.project.authentication import is_managed_bootstrap
        if is_managed_bootstrap(self.output, path):
            return False
        if self.is_reference(path):
            return False
        if not self.in_scope(path):
            return False
        if self.writable is not None:
            return path in self.writable
        if self.allow_write is not None:
            return self.allow_write(path)
        return editable_application_path(self.output, path)

    def scope_state(self):
        paths = sorted(path for path in self.available_paths if not self.discovery or not self.is_reference(path))
        return {"directories": list(self.scope), "existing_files": paths,
            "reference_files_omitted":len(self.available_paths)-len(paths),
            "reference_discovery":"Use list_files/search_files for omitted reference paths" if self.discovery else None,
            "readonly_reference_roots":list(self.reference_roots),
            "writable_files": sorted(self.writable) if self.writable is not None else "application sources inside scope",
            "requirement_ids": self.requirements,
            "readable_files": sorted(self.readable) if self.readable is not None else "scope and related reference files",
            "related_files": sorted(path for path in self.related_files if self.can_read(path))}

    def state(self):
        """Prioritize relevant bodies within budget; omitted files stay discoverable/readable."""
        records = {}
        self.supplied_contents = {}
        budget = 60000 if self.stage in {'backend', 'frontend', 'ui'} else None
        priority = set(getattr(self, 'focus_paths', ())) | self.changed_paths | set(getattr(self, 'preferred_files', ()))
        paths = sorted(self.files, key=lambda path: (path not in priority,
            path.startswith('backend/') if self.stage != 'backend' else False, path not in self.related_files, path))
        for path in paths:
            target = self.path(path)
            readable = self.can_read(path)
            content = read_source(target) if target.is_file() and readable else None
            deferred = getattr(self, 'defer_context_files', False) and path not in priority
            omitted = content is not None and (deferred or (budget is not None and (len(content) > 16000 or len(content) > budget)))
            records[path] = {'content': None if omitted else content, 'readable': readable,
                'writable': self.can_write(path), 'exists': target.is_file()}
            if omitted:
                records[path].update(content_omitted=True, total_lines=len(content.splitlines()),
                    reason='Read only the needed line range or search the named symbol.')
                if path in priority and budget is not None and budget > 0:
                    preview_lines, size = [], 0
                    for line in content.splitlines(keepends=True)[:80]:
                        if size + len(line) > min(3500, budget):
                            break
                        preview_lines.append(line)
                        size += len(line)
                    if preview_lines:
                        records[path]['preview'] = {'start_line': 1, 'end_line':len(preview_lines),
                            'content': ''.join(preview_lines)}
                        budget -= size
            elif content is not None:
                self.supplied_contents[path] = content
                if budget is not None:
                    budget -= len(content)
        return records

    def schemas(self):
        return deepcopy([item[1] for item in self.tool_registry.values()])

    def effect(self, calls):
        """Classify a batch before execution; read arguments are validated per item."""
        if not isinstance(calls, list):
            raise FileToolError("INVALID_CALLS", "tool_calls must be an array")
        effects = set()
        for number, call in enumerate(calls, 1):
            if not isinstance(call, dict) or not isinstance(call.get("tool"), str):
                raise FileToolError("INVALID_CALL", "Each tool_calls item must be an object with a tool name", call_index=number)
            name = call["tool"]
            if name not in self.tool_registry:
                raise FileToolError("UNKNOWN_TOOL", f"Unknown tool {name!r}",
                    call_index=number, available_tools=list(self.tool_registry))
            effects.add(self.tool_registry[name][2])
        if len(effects) > 1:
            raise FileToolError("MIXED_TOOL_BATCH", "Separate read calls from edit calls; inspect reads before editing")
        return next(iter(effects), "write")

    def validate_call(self, call, number):
        schema = self.tool_registry[call["tool"]][1]
        parameters = schema["parameters"]
        missing = [key for key in parameters["required"] if key not in call]
        unexpected = sorted(set(call) - set(parameters["properties"]))
        invalid = []
        for key, rule in parameters["properties"].items():
            if key not in call:
                continue
            value = call[key]
            if rule["type"] == "string" and not isinstance(value, str):
                invalid.append(f"{key} must be a string")
            elif rule["type"] == "integer" and type(value) is not int:
                invalid.append(f"{key} must be an integer")
            elif "minimum" in rule and value < rule["minimum"]:
                invalid.append(f"{key} must be >= {rule['minimum']}")
            elif "enum" in rule and value not in rule["enum"]:
                invalid.append(f"{key} must be one of {rule['enum']}")
        if missing or unexpected or invalid:
            raise FileToolError("INVALID_CALL", f"Invalid {call['tool']} call at item {number}. Put parameters beside tool, without an arguments wrapper.",
                call_index=number, tool=call["tool"], missing_fields=missing,
                unexpected_fields=unexpected, invalid_fields=invalid, example=schema["example"])

    def execute(self, calls):
        """Keep read results independent; publish writes and requirement links atomically."""
        effect = self.effect(calls)
        self._pending, self.last_changes = {}, []
        results, originals, written = [], {}, []
        index_path = self.output / ".arc" / FILE_LINKS
        index_before = index_path.read_bytes() if effect == "write" and index_path.is_file() else None
        index_changed = False
        try:
            for number, call in enumerate(calls, 1):
                name = call["tool"]
                function, schema, _effect = self.tool_registry[name]
                parameters = {key: value for key, value in call.items() if key != "tool"}
                try:
                    self.validate_call(call, number)
                    result = function(self, **parameters)
                except FileToolError as error:
                    error.feedback.update(call_index=number, tool=name, example=schema["example"])
                    if effect == "read":
                        results.append({"tool": name, "error": error.feedback})
                        continue
                    raise
                except (ValueError, TypeError, OSError) as error:
                    failure = FileToolError("FILE_TOOL_FAILED", str(error), call.get("path"),
                        call_index=number, tool=name, example=schema["example"])
                    if effect == "read":
                        results.append({"tool": name, "error": failure.feedback})
                        continue
                    raise failure from error
                results.append({"tool": name, "result": result})
            if effect == "read":
                return results
            for path, content in self._pending.items():
                target = self.path(path)
                originals[path] = target.read_bytes() if target.is_file() else None
                before = read_source(target) if target.is_file() else None
                if before is not None and self.stage in {"backend_implementation", "frontend_implementation"}:
                    old_lines = [line.strip() for line in before.splitlines() if line.strip()]
                    new_lines = [line.strip() for line in content.splitlines() if line.strip()]
                    retained = sum(block.size for block in SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_matching_blocks())
                    if len(old_lines) - retained >= max(20, len(old_lines) * 0.5):
                        raise FileToolError("LARGE_REPLACEMENT_NOT_ALLOWED",
                            "This batch replaces or deletes too much existing code. Keep unrelated code and submit only the affected local spans.",
                            path, retained_lines=retained, total_lines=len(old_lines),
                            suggested_spans=edit_locations(before.splitlines(), SequenceMatcher(
                                None, before.splitlines(), content.splitlines(), autojunk=False).get_opcodes()))
                self.last_changes.append({"path": path, "before": before, "after": content})
            for path, content in self._pending.items():
                save_text(self.path(path), content)
                written.append(path)
            known = set(self._pending)
            if self.requirements and known:
                index_changed = True
                record_files(self.output, self.requirements, self.stage, known)
            self.related_files.update(self._pending)
            self.files.update(self._pending)
            self.available_paths.update(self._pending)
            changed = {change["path"] for change in self.last_changes if change["before"] != change["after"]}
            self.changed_paths.update(changed)
            for path in changed:
                self.read_excerpts.pop(path, None)
            return results
        except Exception:
            for path in reversed(written):
                target = self.path(path)
                if originals[path] is None:
                    target.unlink(missing_ok=True)
                else:
                    save_bytes(target, originals[path])
            if index_changed:
                if index_before is None:
                    index_path.unlink(missing_ok=True)
                else:
                    save_bytes(index_path, index_before)
            self.last_changes = []
            raise
        finally:
            self._pending = {}
