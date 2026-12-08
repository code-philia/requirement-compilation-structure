"""Shrink superseded implementation evidence without changing the tool protocol."""

import json


def compact_implementation_history(messages):
    """Archive old successful writes and reads superseded by those writes."""
    turns = [index for index, message in enumerate(messages) if message.get("tool_calls")]
    # Keep eight complete recent tool turns and advance the cutoff in blocks, so
    # small changes do not invalidate the provider's cached prefix on every call.
    archived = (max(0, len(turns) - 8) // 8) * 8
    if not archived:
        return messages
    cutoff = turns[archived]
    old = messages[:cutoff]
    calls = {call["id"]: call["function"] for message in old for call in message.get("tool_calls", [])
             if call.get("type") == "function"}
    committed, last_write, reads = set(), {}, {}
    for index, message in enumerate(old):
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
            committed.add(call_id)
            if result.get("status") != "unchanged":
                last_write[path] = index

    result_messages = list(messages)
    for index, message in enumerate(old):
        if message.get("tool_calls"):
            projected_calls = []
            for call in message["tool_calls"]:
                if call["id"] in committed:
                    function = call["function"]
                    arguments = json.loads(function["arguments"])
                    for key in ("old_content", "new_content", "sql"):
                        if arguments.get(key):
                            arguments[key] = "[Committed to disk; use read_file for current contents]"
                    call = {**call, "function": {**function, "arguments": json.dumps(arguments, ensure_ascii=False)}}
                projected_calls.append(call)
            result_messages[index] = {**message, "tool_calls": projected_calls}
        elif index in reads:
            path, envelope, payload, record = reads[index]
            if last_write.get(path, -1) > index:
                read = {key: value for key, value in record.items() if key != "content"}
                read["next_action"] = "This snapshot predates a saved edit. Read the current file if needed."
                projected = {**payload, "result": read} if "result" in payload else read
                result_messages[index] = {**message, "content": json.dumps({**envelope, "result": projected},
                                                                           ensure_ascii=False)}
    return result_messages
