"""Keep a leaf's intent pinned while rotating complete, linked design records."""

import json

from .agent import AgentTool, BaseAgent
from .implementation_history import REQUEST_BYTES, bounded_history, _weight
from .workspace_focus import WorkspaceFocus


BATCH_CHARS = 36_000
PAGE_CHARS = 16_000


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def read_section(sections, section, offset=0):
    if section not in sections:
        raise ValueError("Use an exact section from the task or tool response.")
    value = sections[section]
    text = value if isinstance(value, str) else encode(value)
    if type(offset) is not int or not 0 <= offset < len(text):
        raise ValueError("Invalid offset. Start at 0 or supply next_offset.")
    if len(text) <= PAGE_CHARS:
        return value
    end = offset + PAGE_CHARS
    return {"text": text[offset:end], **({"next_offset": end} if end < len(text) else {})}


def context_tool(handler, extra=""):
    return AgentTool("read_context", "Read the exact section named by a read_context reference. "
                     "Continue with next_offset." + extra,
                     {"type": "object", "properties": {"section": {"type": "string"}, "offset": {"type": "integer"}},
                      "required": ["section"], "additionalProperties": False}, handler)


def _groups(records, links):
    """Assign each record once. Keep shared dependencies addressable by ID."""
    remaining = dict(records)
    for keys in links:
        group = [(key, remaining.pop(key)) for key in keys if key in remaining]
        if group:
            yield group
    for item in remaining.items():
        yield [item]


def _backend(primitives):
    records = {("primitives", p["id"]): p for p in primitives}
    links = ([("primitives", p["id"]), *(("primitives", target) for target in p.get("callees", []))]
             for p in primitives if p.get("type") == "api")
    return _groups(records, links)


def _frontend(design):
    records = {(key, row["id"]): row for key in ("elements", "triggers") for row in design[key]}
    records.update({("api_contracts", aid): variants for aid, variants in design["api_contracts"].items()})
    bindings = {}
    for element in design["elements"]:
        for name in (*element.get("user_read", []), *element.get("user_write", [])):
            bindings.setdefault(name, []).append(("elements", element["id"]))

    def links():
        for trigger in design["triggers"]:
            ids = [a["api"] for a in trigger.get("action", []) if a.get("kind") == "api" and a.get("api")]
            ids.extend(trigger.get("control_flow_obligations", []))
            yield [("triggers", trigger["id"]), ("elements", trigger.get("source")),
                   *(("api_contracts", aid) for aid in ids),
                   *(key for name in (*trigger.get("read", []), *trigger.get("write", []))
                     for key in bindings.get(name, []))]

    return _groups(records, links())


def _pack(groups, limit):
    batch, size = {}, 0
    for group in groups:
        # Prefer whole call chains. An unusually large chain may span batches,
        # but an individual contract is never cut off mid-schema.
        sizes = [len(encode(record)) + len(key[1]) + 4 for key, record in group]
        if batch and size + sum(sizes) > limit:
            yield batch
            batch, size = {}, 0
        for (key, record), length in zip(group, sizes):
            if batch and size + length > limit:
                yield batch
                batch, size = {}, 0
            batch[key] = record
            size += length
    if batch:
        yield batch


def _detail(batch):
    detail = {}
    for (kind, key), record in batch.items():
        if kind == "api_contracts":
            detail.setdefault(kind, {})[key] = record
        else:
            detail.setdefault(kind, []).append(record)
    return detail


def _project_backend(prompt, sections):
    source = dict(prompt.pop("requirement_source"))
    source["id"] = prompt.pop("requirement_id")
    if source.get("direct_obligation"):
        effects = [source["direct_obligation"], *source.get("inherited_obligations", {}).values()]
        union = {key: sorted({field for effect in effects for field in effect.get(key, [])})
                 for key in ("read", "write")}
        if source.get("obligation") == union:
            source.pop("obligation")
    if matrix := source.get("authorization_matrix"):
        matrix = source["authorization_matrix"] = dict(matrix)
        policies = matrix.get("related_resource_policies", [])
        if len(encode(policies)) > 4000:
            sections["policies"] = matrix.pop("related_resource_policies")
            matrix["policies"] = "Use read_context('policies') for full grants. Enforce through the generated module."
    if related := source.get("related_design"):
        related = source["related_design"] = dict(related)
        related.pop("instruction", None)  # Design-only editing instructions.
        large = len(encode(related)) > 6000
        for group in ("required", "confirmed"):
            rows = []
            for item in related.get(group, []):
                row = dict(item)
                if "contract_ref" in row:
                    row["contract_ref"] = row["id"]
                elif "contract" in row and large:
                    key = f'{row["requirement_id"]}/{row["id"]}'
                    sections[key] = row.pop("contract")
                    row["read_context"] = key
                rows.append(row)
            if rows:
                related[group] = rows
    if evidence := source.get("related_implementation"):
        if len(encode(evidence)) > 5000 and evidence.get("excerpts"):
            source["related_implementation"] = {**evidence, "excerpts": "read_context('related_sources')"}
            sections["related_sources"] = evidence["excerpts"]
    schema = prompt.get("database_schema", {})
    if len(encode(schema)) > 9000:
        # Leave all touched tables typed, including their keys, defaults and constraints.
        effects = [source.get("direct_obligation"), source.get("obligation"),
                   *source.get("inherited_obligations", {}).values(),
                   *(p.get("data_obligation") for p in prompt["primitives"])]
        touched = {field.partition(".")[0] for effect in effects if effect
                   for mode in ("read", "write") for field in effect.get(mode, [])}
        if touched and (others := [name for name in schema if name not in touched]):
            prompt["database_schema"] = {k: v for k, v in schema.items() if k in touched}
            prompt["other_entities"] = others
    for key in ("related_design", "related_implementation", "preserve_consumers", "authorization_matrix"):
        if key in source:
            prompt[key] = source.pop(key)
    paths = prompt.pop("existing_files", {})
    if paths:
        prompt["existing_source_paths"] = [p for p in paths if p.startswith("backend/src/")
                                           and p not in prompt.get("current_sources", {})]
    task = dict(prompt.pop("implementation_task", {}))
    task.pop("requirement_id", None)
    return {"requirement_source": source, **({"implementation_task": task} if task else {})}


def _project_frontend(prompt, design, sections):
    primary = {"requirement": prompt.pop("requirement")}
    if paths := prompt.get("existing_source_paths"):
        prompt["existing_source_paths"] = [p for p in paths if p not in prompt.get("current_sources", {})]
    for key in ("application_rules", "shared_layout", "design_warnings", "repair_feedback"):
        if key in prompt:
            primary[key] = prompt.pop(key)
    evidence = prompt.get("backend_implementation", {})
    if len(encode(evidence)) > 5000:
        prompt["backend_implementation"] = {"apis": evidence["apis"],
            "excerpts": "Use inspect_api_contract(api_id) for backend source."}
    consumers = prompt.get("related_consumers", {})
    if len(encode(consumers)) > 6000:
        sections["consumers"] = consumers
        prompt["related_consumers"] = {
            owner: {k: row[k] for k in ("preserve", "requirement_name", "shared_elements", "trigger_ids") if row.get(k)}
            for owner, row in consumers.get("requirements", {}).items()}
        prompt["related_consumers"]["instruction"] = "Before changing shared behavior read_context('consumers')."
    fields = design.get("canonical_fields", {})
    if len(fields) >= 4:
        candidates = {"nullable": False, "constraints": [], "unique": False, "primary_key": False}
        defaults = {k: v for k, v in candidates.items() if all(k in f for f in fields.values())}
        if defaults:
            design["canonical_fields"] = {name: {k: v for k, v in field.items()
                if k not in defaults or type(v) is not type(defaults[k]) or v != defaults[k]}
                for name, field in fields.items()}
            design["field_metadata_defaults"] = defaults
    return primary


def _section_reference(key, value, detail):
    ref = {"read_context": key}
    if key == "preserve_consumers" and isinstance(value, list):
        ref["owners"] = [[row["owner"], row["primitive"]] for row in value
                         if isinstance(row, dict) and "owner" in row and "primitive" in row]
    if key == "database_schema" and isinstance(value, dict):
        ref["keys"] = list(value)
        fields = {f for row in detail.get("primitives", []) for mode in ("read", "write")
                  for f in row.get("data_obligation", {}).get(mode, [])}
        types = {}
        for field in sorted(fields):
            table, _, column = field.partition(".")
            metadata = value.get(table, {}).get("fields", {}).get(column, {})
            if "type" in metadata:
                types[field] = metadata["type"]
        if types and _weight(types) <= 5000:
            ref["focused_types"] = types
    return ref


class ImplementationContext:
    def __init__(self, task, *, limit=BATCH_CHARS, repair=False):
        prompt = dict(task)
        self.sections = {}
        self.frontend = "design_constraints" in prompt
        self.design = dict(prompt.pop("design_constraints", {}))
        if self.frontend:
            groups = _frontend(dict(self.design))
            self.primary = _project_frontend(prompt, self.design, self.sections)
            for key in ("elements", "triggers", "api_contracts"):
                self.design.pop(key)
        else:
            self.primary = _project_backend(prompt, self.sections)
            groups = _backend(prompt.pop("primitives"))
        prompt.pop("task", None)
        self.common = {k: v for k, v in prompt.items() if v not in ({}, [])}
        if "current_sources" in self.common:
            self.common["current_sources"] = dict(self.common["current_sources"])
        self.batches = list(_pack(groups, limit)) or [{}]
        self.index = 0
        self.repair = repair
        self.submitted = 0
        self.turns = []
        self.inspected = {}
        if len(self.batches) > 1:
            for i, batch in enumerate(self.batches, 1):
                self.sections[f"batch-{i}"] = _detail(batch)
                for (_, key), record in batch.items():
                    self.sections[f"id/{key}"] = record

    def prompt(self, *, reserve_history=False, target_bytes=None, excerpts=None):
        result = dict(self.primary)
        if len(self.batches) > 1:
            result["focus"] = "repair only" if self.repair else f"batch-{self.index + 1} of {len(self.batches)}"
            result["other_batches"] = {f"batch-{i+1}": [key for _, key in batch]
                                       for i, batch in enumerate(self.batches) if i != self.index}
        detail = _detail(self.batches[self.index])
        if self.frontend:
            result["design_constraints"] = {**self.design, **detail}
        else:
            result.update(detail)
        result.update(self.common)
        # Reserve space for tools, diagnostics and reads on unusually large leaves.
        # Keep the requirement, focused contracts and supplied file references intact.
        if excerpts:
            result["focused_lines"] = excerpts
        pinned = target_bytes if target_bytes is not None else (
            REQUEST_BYTES // 2 if reserve_history else REQUEST_BYTES * 2 // 3)
        text = encode({k: v for k, v in result.items() if k != "_images"})
        pressure = _weight({"role": "user", "content": text}) + len(result.get("_images", [])) * 4096 - pinned
        for key in ("existing_source_paths", "other_batches", "related_design",
                    "related_implementation", "preserve_consumers", "related_consumers",
                    "backend_implementation", "canonical_fields"):
            if pressure <= 0:
                break
            scope = result["design_constraints"] if key == "canonical_fields" and self.frontend else result
            if key not in scope:
                continue
            value = scope[key]
            size = _weight({"content": encode(value)})
            if size > 5000:
                ref = _section_reference(key, value, detail)
                self.sections[key] = value
                scope[key] = ref
                pressure -= size - _weight({"content": encode(ref)})
        return result

    def focus(self, feedback):
        self.repair = True
        diagnostics = feedback.get("diagnostics", feedback)
        if isinstance(diagnostics, list):
            targets = {item["id"] for item in diagnostics if isinstance(item, dict) and "id" in item}
        else:
            targets = set()
        text = encode(diagnostics)

        def score(batch):
            return sum(key in targets if targets else key in text for _, key in batch)

        self.index = max(range(len(self.batches)), key=lambda i: (score(self.batches[i]), i == self.index))

    def progress(self):
        assignments = [[key for _, key in batch] for batch in self.batches]
        if self.frontend:
            # A navigation target outside this leaf is context only.
            elements = {key for batch in self.batches for kind, key in batch if kind == "elements"}
            assignments[0].extend(page["id"] for page in self.design.get("pages", []) if page.get("root") in elements)
        return {"assignments": assignments, "submitted": self.submitted}

    @property
    def pending(self):
        if self.repair or len(self.batches) == 1:
            return 0
        return len(self.batches) - self.submitted

    def advance(self):
        if self.repair:
            return False
        self.submitted = self.index + 1
        if self.submitted == len(self.batches):
            return False
        self.index += 1
        return True

    def read(self, section: str, offset: int = 0):
        return read_section(self.sections, section, offset)


class ImplementationAgent(BaseAgent):
    compact_history = True
    workspace = None

    def prepare_context(self, prompt, *, repair):
        self.batch_summaries = []
        self.context = ImplementationContext(prompt, repair=repair)
        if repair:
            self.context.focus(prompt.get("repair_feedback", prompt.get("implementation_task", {})))
        self.workspace = WorkspaceFocus(self.file_tools)
        self.workspace.bind(self.tools)
        self.workspace.related.update(self.context.common.get("current_sources", {}))
        self.workspace.related.update(self.context.common.get("source_roles", {}))
        # Small projects often have a single owner and no requirement links yet.
        paths = self.context.common.get("existing_source_paths", [])
        if len(paths) <= 6:
            self.workspace.related.update(paths)
        extra = " Also accepts batch-N and id/<primitive ID> listed in other_batches."
        self.tools["read_context"] = context_tool(self.context.read, extra if len(self.context.batches) > 1 else "")
        return self._focused_prompt()

    def _focused_prompt(self, reserve_history=False, feedback=None):
        ctx = self.context
        if self.workspace is None:
            self.workspace = WorkspaceFocus(self.file_tools)
        if feedback is not None:
            self.workspace.focus_diagnostics(feedback)
        tests = ctx.primary.get("implementation_task", {}).get("http_tests", [])
        evidence = ctx.common.get("backend_implementation" if ctx.frontend else "related_implementation")
        excerpts = self.workspace.excerpts(tests, ctx.batches[ctx.index], evidence)
        fixed = _weight({"role": "system", "content": self.build_system_prompt()})
        fixed += sum(_weight(tool.definition()) for tool in self.tools.values())
        target = REQUEST_BYTES - fixed - (96_000 if reserve_history else 80_000) - 1024
        return ctx.prompt(target_bytes=target, excerpts=excerpts)

    def request_messages(self, definitions):
        self.workspace.restrict(definitions)
        messages = bounded_history(super().request_messages(definitions), definitions,
                                   self.file_tools, self.context.sections, inspected=self.context.inspected)
        # History compression itself can create a section on any turn.
        if not self.context.sections:
            definitions[:] = [tool for tool in definitions if tool["function"]["name"] != "read_context"]
        return messages

    def _track_files(self, calls, results):
        for call, record in zip(calls, results):
            if call.function.name not in ("edit_file", "read_file"):
                continue
            result = json.loads(record["content"])
            if not result.get("ok"):
                continue
            data = result.get("result")
            if not isinstance(data, dict) or not (path := data.get("path")):
                continue
            if call.function.name == "edit_file":
                self.context.inspected.pop(path, None)
            elif "content" in data:
                span = f"{data.get('start_line', 1)}-{data.get('end_line', '?')}"
                spans = self.context.inspected.pop(path, [])
                self.context.inspected[path] = list(dict.fromkeys([span, *spans]))[:3]

    def _reset_history(self):
        self.messages = self.messages[:2]
        self.file_tools.read_excerpts.clear()
        self.file_tools.discovery_cache.clear()
        for key in list(self.context.sections):
            if key.startswith(("turn-", "result-", "feedback-")):
                del self.context.sections[key]

    def _discovery_hint(self, quiet):
        ctx = self.context
        ids = [key for _, key in ctx.batches[ctx.index]]
        hint = (f"{quiet} turns without a saved edit. Stop broad discovery. "
                "Implement one concrete part now or submit if already covered. "
                "Use exact ranges only for missing evidence.")
        if quiet >= 6:
            hint += "\nCurrent scope (check saved work before adding code): " + ", ".join(ids)[:550]
            if ctx.inspected:
                hint += "\nAlready inspected: " + ", ".join(
                    f"{p}:{'/'.join(spans)}" for p, spans in reversed(ctx.inspected.items()))[:480]
            if not ctx.frontend and ctx.common.get("http_test_index"):
                sites = [f"{key} at {path}:{','.join(map(str, lines))}"
                         for path, index in ctx.common["http_test_index"].items()
                         for key, lines in index.get("request_lines", {}).items() if key in ids]
                if sites:
                    hint += "\nTest calls in scope: " + ", ".join(sites)[:480]
                else:
                    hint += "\nUse http_test_index to find only the cases for this batch."
        return hint

    def resume_batch(self, feedback, *, console, max_turns):
        """Recover an interrupted submission without switching to repair-only focus."""
        self._refresh_task(feedback=feedback)
        self._reset_history()
        self.messages.append({"role": "user", "content":
            "Latest host validation failure. Continue the interrupted batch. Preserve saved edits. Fix build errors first, then complete "
            "the focused records and call finish_implementation.\n" + encode(feedback)})
        return self.run({}, console=console, max_turns=max_turns, continuing=True)

    def implementation_loop(self, max_turns=None, tool_choice="auto", *, continuing=False):
        """Each submission unlocks the next batch's own budget. Repairs stay focused."""
        ctx = self.context
        source = ctx.primary.get("requirement", ctx.primary.get("requirement_source", {}))
        steps = source.get("scenario_steps") or source.get("steps") or []
        base = self.max_turns
        count = len(ctx.batches)
        bonus = 0 if ctx.repair else min(base * count, max(0, len(steps) - 1) * (base // 8))
        if self.workspace is None:
            self.workspace = WorkspaceFocus(self.file_tools)
        while True:
            index = ctx.index
            limit = base + bonus // count + int(index < bonus % count)
            if max_turns is not None:
                # An explicit invocation cap overrides the dynamic defaults.
                limit = max_turns
                if limit <= 0:
                    return f"Reached maximum turns before batch {index + 1}/{count}"
            usage = {"batch": index + 1, "limit": limit, "used": 0}
            if not ctx.repair:
                ctx.turns.append(usage)
            idle = quiet = 0
            self.workspace.reset()
            for turn in range(limit):
                usage["used"] = turn + 1
                if max_turns is not None:
                    max_turns -= 1
                message = self.step(tool_choice=tool_choice)
                if not message.tool_calls:
                    idle += 1
                    if idle >= 2:
                        return "Agent stopped before finish_implementation"
                    self.messages.append({"role": "user", "content":
                        "This batch still needs submission. Continue with tools or call finish_implementation now."})
                    continue
                idle = 0
                version = self.workspace.version
                results = self.execute_tools(message)
                self._track_files(message.tool_calls, results)
                wrote = self.workspace.version != version
                if wrote:
                    usage.setdefault("first_edit_turn", turn + 1)
                if self.implementation_complete:
                    return None
                if ctx.index != index:
                    # A fresh user task follows a completed tool exchange. Never replay
                    # stale reads or leave a tool result without its assistant call.
                    self._reset_history()
                    if continuing:
                        # Only the interrupted batch uses the repair allowance.
                        max_turns = None
                    self.messages.append({"role": "user", "content":
                        f"Batch {index + 1} submitted. Implement batch {ctx.index + 1}/{count} now. "
                        "Keep saved edits. Previous submission: " + self.batch_summaries[-1][:700]
                        + "\nChanged files: " + ", ".join(sorted(self.file_tools.changed_paths))[:1500]})
                    break
                quiet = 0 if wrote else quiet + 1
                self.workspace.quiet = quiet
                if quiet == 3 and not usage.get("refocused"):
                    self._refresh_task(reserve_history=True)
                    usage["refocused"] = True
                if quiet == 3 or (quiet and quiet % 6 == 0):
                    usage["discovery_reminders"] = usage.get("discovery_reminders", 0) + 1
                    self.messages.append({"role": "user", "content": self._discovery_hint(quiet)})
            else:
                return f"Reached maximum {limit} turns for batch {index + 1}/{count}"

    def next_batch(self, summary):
        if self.context.advance():
            self.batch_summaries.append(summary)
            self._refresh_task(feedback={})
            return {"next": f"Continue with batch-{self.context.index + 1} in the task."}

    def _refresh_task(self, *, reserve_history=False, feedback=None):
        # Initial source snapshots may no longer describe the current workspace.
        recent = sorted(self.file_tools.changed_paths)
        for path in recent:
            self.workspace.related.discard(path)
            self.file_tools.supplied_contents.pop(path, None)
            self.file_tools.supplied_content_references.pop(path, None)
            self.file_tools.supplied_indexes.pop(path, None)
            self.file_tools.read_excerpts.pop(path, None)
        entries = getattr(self.file_tools, "implementation_entries", ())
        if entries:
            from .context import implementation_sources
            self.context.common["current_sources"] = implementation_sources(
                self.file_tools, entries, feedback or {}, recent=recent)
            self.workspace.related.update(self.context.common["current_sources"])
        prompt = self._focused_prompt(reserve_history, feedback)
        prompt.pop("_images", None)
        text = encode(prompt)
        message = self.messages[1]
        if isinstance(message["content"], list):
            message["content"][0]["text"] = text
        else:
            message["content"] = text

    def focus_repair(self, feedback):
        self.batch_summaries.clear()
        self.context.focus(feedback)
        self._refresh_task(feedback=feedback)
