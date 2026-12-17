"""Shrink superseded implementation evidence without changing the tool protocol."""

import hashlib
import json
import re

from infrastructure.utils.files import read_source


def compact_implementation_history(messages):
    """Archive old successful writes and reads superseded by those writes."""
    turns = [index for index, message in enumerate(messages) if message.get("tool_calls")]
    # Keep eight complete recent tool turns and advance the cutoff in blocks, so
    # small changes do not invalidate the provider's cached prefix on every call.
    archived = (max(0, len(turns) - 8) // 8) * 8
    cutoff = turns[archived] if archived else 0
    # After host failures project old rounds as well, even in shorter sessions.
    repairs = [i for i, msg in enumerate(messages) if i > 1 and msg["role"] == "user"
               and isinstance(msg.get("content"), str) and msg["content"].lower().startswith(
                   ("latest host validation failure", '{"latest_host_feedback"'))]
    if repairs:
        cutoff = max(cutoff, repairs[-1])
    if not cutoff:
        return messages
    old = messages[:cutoff]
    calls = {call["id"]: call["function"] for message in messages for call in message.get("tool_calls", [])
             if call.get("type") == "function"}
    committed, last_write, reads = {}, {}, {}
    for index, message in enumerate(messages):
        if message["role"] != "tool":
            continue
        call_id = message["tool_call_id"]
        function = calls.get(call_id, {})
        name = function.get("name")
        if name not in {"edit_file", "write_sql", "read_file"}:
            continue
        envelope = json.loads(message["content"])
        payload = envelope.get("result")
        if not envelope.get("ok") or not isinstance(payload, dict) or payload.get("error"):
            continue
        result = payload.get("result", payload)
        if not isinstance(result, dict) or result.get("error") or not result.get("path"):
            continue
        path = result["path"]
        if name == "read_file":
            if isinstance(result.get("content"), str):
                reads[index] = (path, envelope, payload, result)
        elif "operation" in result or result.get("status") in {"written", "unchanged"}:
            committed[call_id] = (path, index)
            if result.get("status") != "unchanged":
                last_write[path] = index

    result_messages = list(messages)
    # Keep the latest full diagnostics, even if a repeated stack spans several rounds.
    seen = set()
    for i in reversed(repairs):
        content = messages[i]["content"]
        start = content.find("{")
        try:
            feedback, length = json.JSONDecoder().raw_decode(content[start:])
        except ValueError:
            continue
        if not isinstance(feedback, dict):
            continue
        fields = feedback.get("latest_host_feedback", feedback)
        if not isinstance(fields, dict):
            continue
        changed = False
        for key in ("stderr", "feedback", "diagnostics", "integration_chain", "failed_cases"):
            value = json.dumps(fields.get(key), sort_keys=True, ensure_ascii=False)
            if len(value) < 400:
                continue
            digest = hashlib.sha256(value.encode()).hexdigest()
            if (key, digest) in seen:
                fields[key] = f"[Identical {key} retained in a later host failure]"
                changed = True
            seen.add((key, digest))
        if changed:
            result_messages[i] = {**messages[i], "content": content[:start] + json.dumps(
                feedback, ensure_ascii=False, separators=(",", ":")) + content[start + length:]}
    for index, message in enumerate(old):
        if message.get("tool_calls"):
            projected_calls = []
            for call in message["tool_calls"]:
                if call["id"] in committed:
                    path, written = committed[call["id"]]
                    if written == last_write.get(path):
                        projected_calls.append(call)
                        continue
                    if last_write.get(path, -1) > written:
                        function = call["function"]
                        arguments = json.loads(function["arguments"])
                        for key in ("old_content", "new_content", "sql"):
                            if isinstance(arguments.get(key), str) and len(arguments[key]) > 120:
                                arguments[key] = "[Superseded by a later saved edit.]"
                        encoded = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
                        if len(encoded) < len(function["arguments"]):
                            call = {**call, "function": {**function, "arguments": encoded}}
                    function = call["function"]
                    arguments = json.loads(function["arguments"])
                    for key in ("old_content", "new_content", "sql"):
                        if isinstance(arguments.get(key), str) and len(arguments[key]) > 120:
                            arguments[key] = "[Saved edit. Use read_file for current contents.]"
                    encoded = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
                    if len(encoded) < len(function["arguments"]):
                        call = {**call, "function": {**function, "arguments": encoded}}
                projected_calls.append(call)
            result_messages[index] = {**message, "tool_calls": projected_calls}
        elif index in reads:
            path, envelope, payload, record = reads[index]
            if last_write.get(path, -1) > index:
                read = {key: value for key, value in record.items()
                        if key not in {"content", "line_index", "index_reference", "sha256"}}
                read["next_action"] = "This snapshot predates a saved edit. Read the current file if needed."
                projected = {**payload, "result": read} if "result" in payload else read
                encoded = json.dumps({**envelope, "result": projected}, ensure_ascii=False, separators=(",", ":"))
                if len(encoded) >= len(message["content"]):
                    encoded = json.dumps({"ok": True, "result": {"path": path, "superseded": True}})
                result_messages[index] = {**message, "content": encoded}
    return result_messages


# Conservative wire-text budget, not an endpoint-specific tokenizer. Account for
# screenshots separately from base64 transport. Never split a native tool exchange.
REQUEST_BYTES = 256_000


def _weight(message):
    content = message.get("content")
    if isinstance(content, list):
        return sum(4096 if part["type"] == "image_url" else _weight(part) for part in content)
    return len(json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode())


_LANDMARK = re.compile(r"(?:^\s*(?:export |async |default )*(?:function|class|interface|def) \w+"
                       r"|\b(?:test|it|request|expect)\(|\bassert\.|\b(?:get|post|put|delete|patch)\()")


def _retain_reads(files, messages, start, end, notice, spare):
    """Rebuild the range cache from actual visible, current text, never from inspected line numbers."""
    files.read_excerpts.clear()
    files.discovery_cache.clear()
    reads = {call["id"] for message in messages[start:] for call in message.get("tool_calls", ())
             if call.get("function", {}).get("name") == "read_file"}
    if not reads:
        return
    current = {}
    seen = set()
    archived_reads = 0
    for i in range(len(messages) - 1, start - 1, -1):
        message = messages[i]
        if message.get("tool_call_id") not in reads:
            continue
        if i < end:
            if spare < 300 or archived_reads >= 16:
                break
            archived_reads += 1
        data = json.loads(message["content"]).get("result")
        if not isinstance(data, dict) or not data.get("content"):
            continue
        path, first, last = (data.get(key) for key in ("path", "start_line", "end_line"))
        if not path or not first or not last or not files.can_read(path):
            continue
        if path not in current:
            try:
                text = read_source(files.path(path))
            except (OSError, ValueError):
                continue
            current[path] = hashlib.sha256(text.encode()).hexdigest(), text.splitlines(keepends=True)
        digest, lines = current[path]
        if "".join(lines[first-1:last]) != data["content"]:
            continue
        if i >= end:
            files.read_excerpts.setdefault(path, []).append(
                {"sha256": digest, "start_line": first, "end_line": last})
            seen.update((path, n) for n in range(first, last + 1))
            continue
        # Carry exact assertion, call and definition lines across compaction.
        # Excerpts are navigation aids, never treated as full cached ranges.
        hints = []
        for n in range(first, min(last, len(lines)) + 1):
            line = lines[n-1].rstrip()
            if (path, n) not in seen and len(line) <= 240 and _LANDMARK.search(line):
                hints.append(f"{n}: {line}")
                seen.add((path, n))
            if len(hints) >= 12:
                break
        if hints:
            note = f"\nSelected earlier lines from {path}\n" + "\n".join(hints)
            cost = len(json.dumps(note, ensure_ascii=False).encode())
            if cost <= spare:
                notice["content"] += note
                spare -= cost


def bounded_history(messages, definitions, files, sections, *, limit=REQUEST_BYTES, inspected=None,
                    min_history=0):
    """Keep intent, the latest validation and a suffix of whole tool turns."""
    tool_cost = sum(map(_weight, definitions))
    sizes = list(map(_weight, messages))
    if min_history:
        limit = max(limit, tool_cost + sum(sizes[:2]) + min_history)
    budget = limit - tool_cost
    if sum(sizes) <= budget:
        return messages
    budget -= sum(sizes[:2])
    latest = next((i for i in range(len(messages) - 1, 1, -1)
                   if messages[i]["role"] == "user" and isinstance(messages[i]["content"], str)
                   and messages[i]["content"].lower().startswith(
                       ("latest host validation failure", '{"latest_host_feedback"'))), None)
    pinned = messages[:2]
    if latest is not None:
        feedback = messages[latest]
        if sizes[latest] > budget // 2:
            key = f"feedback-{latest}"
            sections[key] = feedback["content"]
            feedback = {"role": "user", "content": (
                f"Latest host validation failure. Read the full diagnostics with read_context('{key}').\n"
                + feedback["content"][:max(0, min(1200, budget // 10))])}
        pinned.append(feedback)
        budget -= _weight(feedback)
    paths = sorted(files.changed_paths)
    notice = {"role": "user", "content":
        "Earlier tool turns archived. Saved edits supersede initial sources. "
        "Re-read any cached or reused lines no longer visible. "
        "Changed files: " + ", ".join(paths)}
    # Carry progress even when an entire exploration cycle falls out of the window.
    notes = []
    if len(messages) > 2 and str(messages[2].get("content", "")).startswith("Batch "):
        notes.append(messages[2]["content"][:800])
    if inspected:
        notes.append("Already inspected (lines). Avoid repeating discovery. Read exact missing ranges only: " +
                     ", ".join(f"{p}:{'/'.join(spans)}" for p, spans in reversed(inspected.items())))
    if notes:
        extra = "\n" + "\n".join(notes)
        notice["content"] += extra[:max(0, min(1800, budget // 24))]
    budget -= _weight(notice)
    end = len(messages)
    start = (latest + 1) if latest is not None else 2
    reserve = min(6000, max(0, budget // 12))
    while end > start:
        i = end - 1
        while i > start and messages[i]["role"] == "tool":
            i -= 1
        cost = sum(sizes[i:end])
        # Reserve a small amount for earlier evidence only after a complete exchange fits.
        if cost <= budget and cost > budget - reserve and any(m["role"] == "assistant" for m in messages[end:]):
            break
        if cost > budget:
            if not any(m.get("role") == "assistant" for m in messages[end:]):
                # Preserve native calls and small results. Page only the largest tool
                # bodies, retaining their identities and the most recent diagnostics.
                tail = messages[i:end]
                for j in sorted(range(len(tail)), key=lambda n: sizes[i + n], reverse=True):
                    item = tail[j]
                    if item["role"] != "tool" or sizes[i + j] < 600:
                        continue
                    key = f"result-{i+j}"
                    sections[key] = [item["content"]]
                    tail[j] = {**item, "content": json.dumps({"read_context": key,
                        "bytes": sizes[i + j], "instruction": "Read only if needed for the next edit."})}
                    cost += _weight(tail[j]) - sizes[i + j]
                    if cost <= budget:
                        messages = messages[:i] + tail + messages[end:]
                        end = i
                        break
                else:
                    for archived in range(i, end):
                        sections.pop(f"result-{archived}", None)
                    key = f"turn-{end}"
                    sections[key] = [item["content"] for item in messages[i:end] if item["role"] == "tool"]
                    notice["content"] += f". Last exchange exceeds budget. Use read_context('{key}') for its results."
            break
        budget -= cost
        end = i
    projected = [*pinned, notice, *messages[end:]]
    spare = limit - sum(map(_weight, projected)) - tool_cost
    if spare < 0:
        raise ValueError("Implementation task and latest feedback exceed the request budget before tool history")
    _retain_reads(files, messages, start, end, notice, min(6000, spare))
    return projected
