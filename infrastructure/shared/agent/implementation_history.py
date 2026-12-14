"""Shrink superseded implementation evidence without changing the tool protocol."""

import hashlib
import json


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
                fields[key] = f"[Identical {key} {digest[:12]} retained in a later host failure]"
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
                    if repairs and written == last_write.get(path):
                        projected_calls.append(call)
                        continue
                    function = call["function"]
                    arguments = json.loads(function["arguments"])
                    for key in ("old_content", "new_content", "sql"):
                        if isinstance(arguments.get(key), str) and len(arguments[key]) > 120:
                            digest = hashlib.sha256(arguments[key].encode()).hexdigest()[:12]
                            arguments[key] = f"[Saved edit {digest}. Use read_file for current contents.]"
                    encoded = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
                    if len(encoded) < len(function["arguments"]):
                        call = {**call, "function": {**function, "arguments": encoded}}
                projected_calls.append(call)
            result_messages[index] = {**message, "tool_calls": projected_calls}
        elif index in reads:
            path, envelope, payload, record = reads[index]
            if last_write.get(path, -1) > index:
                read = {key: value for key, value in record.items()
                        if key not in {"content", "line_index", "index_reference"}}
                read["next_action"] = "This snapshot predates a saved edit. Read the current file if needed."
                projected = {**payload, "result": read} if "result" in payload else read
                encoded = json.dumps({**envelope, "result": projected}, ensure_ascii=False, separators=(",", ":"))
                if len(encoded) >= len(message["content"]):
                    encoded = json.dumps({"ok": True, "result": {"path": path, "superseded": True}})
                result_messages[index] = {**message, "content": encoded}
    return result_messages
