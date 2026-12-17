"""Full SDK and HTTP model I/O audit, with concise progress on the terminal."""

from datetime import datetime, timezone
import hashlib
import json
import re
import traceback
from time import monotonic
from uuid import uuid4
from contextvars import ContextVar

import httpx

from infrastructure.debug import get_debug_session, get_debug_call_context

from infrastructure.shared.models.streaming import complete, streaming_enabled
from infrastructure.utils.presentation.agent import AgentLogger
from infrastructure.utils.presentation.console import current_activity, preview, show_panel, WaitingStatus
from infrastructure.utils.presentation.logging import session_info, full_detail
from infrastructure.utils.presentation.events import model_started, model_finished
from rich.console import Group
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text
from infrastructure.utils.presentation.artifacts import proposal_kind, render_artifact, table, text


_call = ContextVar("compiler_model_call", default=None)


def _exception_chain(error: BaseException) -> list[dict[str, str]]:
    """Return every linked exception without losing explicit or implicit context."""
    chain = []
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append({"type": type(current).__name__, "message": str(current)})
        # Explicit ``raise ... from ...`` takes precedence over implicit context.
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return chain


IMAGE_DATA = re.compile(r"data:(image/[\w.+-]+);base64,([A-Za-z0-9+/=]+)")


def _redact_images(value):
    """Replace inline image bytes in audit records with their size and digest."""
    if isinstance(value, str):
        return IMAGE_DATA.sub(lambda match: f"data:{match.group(1)};base64,<omitted {len(match.group(2))} chars sha256={hashlib.sha256(match.group(2).encode()).hexdigest()[:16]}>", value)
    if isinstance(value, list):
        return [_redact_images(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_images(item) for key, item in value.items()}
    return value


def _record(event: str, **data) -> None:
    """Append untruncated values; never record authentication headers."""
    call = _call.get()
    session = session_info()
    audit = get_debug_session()
    if not session or (not session.get("model_log", True) and
                       (not audit or event in {"http_request", "http_response"})):
        return
    record = {"timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": session["stage"], "call_id": call["id"] if call else None,
        "activity": call["activity"] if call else current_activity(),
        "agent": call["logger"].name if call else None, "event": event, **_redact_images(data)}
    if audit:
        record.update(run=audit.run_id, **get_debug_call_context())
    with session["lock"]:
        with (session["output"] / "model_calls.jsonl").open("a", encoding="utf-8", newline="\n") as log:
            log.write(json.dumps(record, ensure_ascii=False) + "\n")


def record_tool_execution(tool_call: dict, result: dict, *, logger: AgentLogger | None = None) -> None:
    """Link native execution results to the model call that requested them."""
    logger = logger or AgentLogger("Model")
    _record("tool_execution", agent=logger.name,
        call_id=getattr(logger, "last_call_id", None), tool_call=tool_call, result=result)
    session = session_info()
    if session and session.get("model_log", True):
        logger.log_tool_execution(tool_call, result)
        value = result.get('result')
        if not result.get('ok',True) or isinstance(value,dict) and value.get('status') in {'NEEDS_REPAIR','BLOCKED','TEST_ITERATION_LIMIT'}:
            from infrastructure.shared.agent.feedback import compact_feedback
            name = tool_call.get('function',{}).get('name','?')
            show_panel('[TOOL FEEDBACK] '+name,
                json.dumps(compact_feedback(result),ensure_ascii=False,indent=2),tone='error',max_lines=18,max_chars=2400)


def _message_text(message: dict) -> str:
    """Return message text verbatim, without the transport JSON envelope."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part["text"] for part in content if part.get("type") == "text")
    return ""


def _http_request(request: httpx.Request) -> None:
    """Capture the actual serialized body on every HTTP attempt, including retries."""
    session, call = session_info(), _call.get()
    if session and session.get("debug_model_io") and call:
        call["attempt"] = call.get("attempt", 0) + 1
        stage = session["stage"].split(" | ", 1)[0].removeprefix("Stage ")
        task = re.sub(r"[^\w.-]+", "_", call["activity"].split(" | ", 1)[0]).strip("._")[:24] or "model"
        directory = session["output"] / ".arc" / "model_logs"
        directory.mkdir(parents=True, exist_ok=True)
        prefix = directory / f"{stage.replace(' ', '_')}.{task}.{call['id'][:8]}.{call['attempt']}"
        request.extensions["compiler_model_log_prefix"] = prefix
        payload = json.loads(request.content)
        logger = call["logger"]
        request.extensions["compiler_agent_logger"] = logger
        text = logger.format_input(payload)
        prefix.with_name(prefix.name + ".model.input").write_text(text, encoding="utf-8", newline="\n")
    _record("http_request", method=request.method, url=str(request.url.copy_with(query=None)),
        body=request.content.decode("utf-8"))


def _http_response(response: httpx.Response) -> None:
    """Retain ordinary bodies without eagerly consuming an SSE response."""
    if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "text/event-stream":
        call = _call.get()
        if call is not None:
            call["stream_log_prefix"] = response.request.extensions.get("compiler_model_log_prefix")
        _record("http_response", status_code=response.status_code,
            request_id=response.headers.get("x-request-id"), streaming=True)
        return
    response.read()
    prefix = response.request.extensions.get("compiler_model_log_prefix")
    if prefix is not None:
        try:
            body = response.json()
        except ValueError:
            text = response.text
        else:
            if isinstance(body, dict) and "choices" in body:
                logger = response.request.extensions.get("compiler_agent_logger", AgentLogger("Model"))
                text = logger.format_output(body)
            elif isinstance(body, dict) and isinstance(body.get("error"), dict):
                text = str(body["error"].get("message", ""))
            else:
                text = response.text
        prefix.with_name(prefix.name + ".model.output").write_text(text, encoding="utf-8", newline="\n")
    _record("http_response", status_code=response.status_code,
        request_id=response.headers.get("x-request-id"), body=response.text)


def http_client() -> httpx.Client:
    """Connect directly, retaining audit hooks and the SDK's transport limits."""
    from openai import DefaultHttpxClient
    return DefaultHttpxClient(trust_env=False, timeout=httpx.Timeout(600),
        event_hooks={"request": [_http_request], "response": [_http_response]})


def _input_summary(arguments: dict) -> str:
    messages = arguments.get("messages", [])
    lines = [f"Model: {arguments.get('model')} | Total messages: {arguments.get('_total_messages',len(messages))}"]
    for message in messages[-6:]:
        content = message.get("content", "")
        if isinstance(content, str):
            line = str(message["role"])
            if message["role"] == "user":
                try:
                    payload = json.loads(content)
                except ValueError:
                    payload = None
                if isinstance(payload, dict):
                    line += " | sections: " + ", ".join(payload)
                    files = payload.get("files")
                    if isinstance(files, dict):
                        writable = sum(bool(item.get("writable")) for item in files.values() if isinstance(item, dict))
                        line += f" | files: {len(files)} ({writable} writable)"
            lines.append(line)
        else:
            images = sum(part.get("type") == "image_url" for part in content)
            lines.append(f"{message['role']}: text and images | images: {images}")
    return "\n".join(lines)


def _usage_summary(usage: dict) -> str:
    """Keep a compact plain-text usage line in the persistent log."""
    counts = _usage_counts(usage)
    summary = "Reported tokens | " + " | ".join(
        f"{name.lower()}: {counts[name]:,}" if counts[name] is not None else f"{name.lower()}: unavailable"
        for name in ("Input", "Cached input", "Output", "Total"))
    if counts["Reasoning"] is not None:
        summary += f"\nReasoning tokens: {counts['Reasoning']:,} | Non-reasoning output: {counts['Non-reasoning output']}"
    return summary


def _input_view(arguments):
    """Preview latest new context, never the first turns of the growing conversation."""
    views = [Text(_input_summary(arguments))]
    messages = arguments.get('messages',[])
    omitted = arguments.get('_history_omitted',0)
    if omitted:
        views.append(Text(f'已省略 {omitted} 条已记录历史；新增 {len(messages)} 条消息。'))
    if len(messages)>6:
        views.append(Text(f'以下展示最新 6 条；其余 {len(messages)-6} 条新增消息见 compiler.log。'))
    if not messages:
        views.append(Text('本轮无新增上下文：正在重试同一请求。'))
    for message in messages[-6:]:
        prompt = _message_text(message)
        views.append(Panel(Text(preview(prompt, max_lines=10, max_chars=1000)),
            title=Text(str(message.get("role", "message"))), border_style="dim blue"))
        if message.get("role") == "user":
            try:
                payload = json.loads(prompt)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and isinstance(payload.get("files"), dict):
                files = table("File", "Access")
                for path, record in list(payload["files"].items())[:16]:
                    files.add_row(text(path), text("edit" if isinstance(record, dict) and record.get("writable") else "read"))
                views.append(files)
    return Group(*views)


def _native_output_view(response, usage, elapsed):
    """Summarize every current native call instead of truncating the first call's code."""
    views = [_usage_view(usage,elapsed)]
    calls = table('Tool / call', 'Target', 'Operation / argument size')
    for choice in response.get('choices',[]):
        message = choice.get('message',{})
        if message.get('content'):
            views.append(Text(preview(str(message['content']),max_lines=12,max_chars=1800)))
        for call in message.get('tool_calls') or []:
            function = call.get('function',{})
            raw = function.get('arguments','')
            try:
                arguments = json.loads(raw)
            except (ValueError,TypeError):
                arguments = {}
            if not isinstance(arguments,dict):
                arguments = {}
            target = arguments.get('path') or arguments.get('id') or arguments.get('ids') or arguments.get('query') or ''
            action = arguments.get('operation') or ('read' if function.get('name')=='read_file' else '')
            calls.add_row(text(str(function.get('name','?'))+' / '+str(call.get('id',''))[:12]),
                text(str(target),240), text(f'{action} · {len(str(raw)):,} chars'))
    views.append(calls)
    return Group(*views)


def _usage_counts(usage):
    """Normalize provider aliases, retaining unknown values and reported zeroes."""
    def first(*values):
        return next((value for value in values if type(value) is int), None)
    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    output = first(usage.get("completion_tokens"), usage.get("output_tokens"))
    reasoning = first((usage.get("completion_tokens_details") or {}).get("reasoning_tokens"))
    return {"Input": first(usage.get("prompt_tokens"), usage.get("input_tokens")),
        "Cached input": first(details.get("cached_tokens"), usage.get("prompt_cache_hit_tokens")),
        "Output": output, "Reasoning": reasoning,
        "Non-reasoning output": output - reasoning if output is not None and reasoning is not None else None,
        "Total": first(usage.get("total_tokens"))}


def _output_view(content, usage, elapsed):
    """Rendering an incomplete proposal must not change the model call outcome."""
    try:
        return _structured_output_view(content, usage, elapsed)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return Group(Text(_usage_summary(usage)), Text(f"Round-trip latency: {elapsed:.2f} s"), Text(preview(content)))


def _usage_view(usage, elapsed):
    """Usage and timing remain visible even when detailed model logging is off."""
    metrics = table("Usage / timing", "Reported value")
    for name, value in _usage_counts(usage).items():
        metrics.add_row(text(name), text(f"{value:,}" if value is not None else "unavailable"))
    metrics.add_row(text("Round-trip latency"), Text(f"{elapsed:.2f} s", style="bold cyan"))
    return metrics


def _structured_output_view(content, usage, elapsed):
    views = [_usage_view(usage, elapsed), Text("Model proposal · acceptance belongs to the current compiler pass", style="dim")]
    try:
        value = json.loads(content)
    except ValueError:
        value = None
    if isinstance(value, dict) and isinstance(value.get("tool_calls"), list):
        calls = table("File tool", "Path", "Operation / lines")
        for call in value["tool_calls"][:16]:
            if not isinstance(call, dict):
                continue
            detail = call.get("operation", f"{call.get('start_line', 1)}..{call.get('end_line', 'EOF')}")
            calls.add_row(text(call.get("tool", "?")), text(call.get("path", "?")), text(detail))
        views.append(calls)
    elif isinstance(value, dict) and isinstance(value.get("edits"), list):
        edits = table("File edits", "Source lines")
        for edit in value["edits"][:16]:
            if isinstance(edit, dict):
                edits.add_row(text(edit.get("path", "?")), text(len(str(edit.get("content", "")).splitlines())))
        views.append(edits)
        for edit in value["edits"][:2]:
            if not isinstance(edit, dict) or not isinstance(edit.get("content"), str):
                continue
            path = str(edit.get("path", ""))
            extension = path.rsplit(".", 1)[-1]
            lexer = {"ts": "typescript", "tsx": "tsx", "js": "javascript", "py": "python", "sql": "sql", "json": "json"}.get(extension, "text")
            views.append(Panel(Syntax(preview(edit["content"], max_lines=10, max_chars=1200), lexer,
                theme="ansi_dark", word_wrap=True, background_color="default"), title=text(path), border_style="dim"))
    elif isinstance(value, dict) and isinstance(value.get("content"), str):
        path = str(value.get("path", "SQL proposal"))
        views.append(Panel(Syntax(preview(value["content"], max_lines=16, max_chars=1800), "sql",
            theme="ansi_dark", word_wrap=True, background_color="default"), title=text(path), border_style="dim"))
    elif isinstance(value, dict) and isinstance(value.get("contract"), dict):
        contract = table("Condition", "Description")
        for key in ("precondition", "postcondition"):
            for item in value["contract"].get(key, [])[:12]:
                contract.add_row(text(key), text(item.get("description", item) if isinstance(item, dict) else item, 600))
        views.append(contract)
    elif isinstance(value, dict):
        try:
            views.append(render_artifact(proposal_kind(value), value, context=(session_info() or {}).get("artifacts", {})))
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            views.append(Text(preview(content)))
    else:
        views.append(Text(preview(content)))
    return Group(*views)


def _count_call(usage, elapsed, failed=False):
    session = session_info()
    if session is None:
        return
    with session["lock"]:
        stats = session.setdefault("model_stats", {})
        stats["calls"] = stats.get("calls", 0) + 1
        stats["failed"] = stats.get("failed", 0) + int(failed)
        stats["seconds"] = stats.get("seconds", 0) + elapsed
        for key, value in _usage_counts(usage).items():
            if value is not None:
                stats[key] = stats.get(key, 0) + value
                stats[key + " reports"] = stats.get(key + " reports", 0) + 1


def show_call_totals():
    """Summarize this stage's SDK calls; cached input is a subset of input."""
    stats = (session_info() or {}).get("model_stats", {})
    if not stats:
        return
    view = table("Stage model calls", "Value", "Usage availability")
    view.add_row(text("Calls / failed"), text(f"{stats['calls']} / {stats['failed']}"), text("SDK calls; time includes retries"))
    view.add_row(text("Total round-trip time"), text(f"{stats['seconds']:.2f} s"), text("sum of calls"))
    for key in ("Input", "Cached input", "Output", "Reasoning", "Non-reasoning output", "Total"):
        view.add_row(text(key), text(f"{stats[key]:,}" if key in stats else "unavailable"),
            text(f"reported in {stats.get(key + ' reports', 0)}/{stats['calls']} calls"))
    show_panel("Stage model usage | reported counts only", view, tone="output")


def invoke(client, arguments: dict, *, logger: AgentLogger | None = None):
    """Audit one SDK call and show a static waiting message until it returns."""
    arguments = dict(arguments)
    if streaming_enabled():
        arguments["stream"] = True
    call_id = uuid4().hex
    activity = current_activity()
    session = session_info()
    label = f"{session['stage']} | {activity}" if session else activity
    logger = logger or AgentLogger("Model")
    logger.last_call_id = call_id
    token = _call.set({"id": call_id, "activity": activity, "logger": logger})
    verbose = session is None or session.get("model_log", True)
    if verbose:
        visible_input = logger.log_input(label, arguments)
        show_panel(f"[MODEL INPUT] {label} | call {call_id[:8]}", _input_view(visible_input), tone="input")
    else:
        show_panel(f"[MODEL CALL] {label} | call {call_id[:8]}", f"Model: {arguments.get('model')}", tone="input")
    waiting = WaitingStatus()
    started = monotonic()

    image_count = sum(1 for message in arguments.get("messages", [])
                      if isinstance(message, dict) and isinstance(message.get("content"), list)
                      for part in message["content"]
                      if isinstance(part, dict) and part.get("type") == "image_url")
    usage_recorded = False
    try:
        model_started(call_id, arguments.get("model"), str(getattr(client, "base_url", "")))
        _record("request", arguments=arguments)
        started = monotonic()
        response = complete(client, **arguments)
        elapsed = monotonic() - started
        # Preserve the SDK envelope and untouched message content before any JSON repair.
        raw = response.model_dump(mode="json")
        _record("response", elapsed_seconds=elapsed, response=raw)
        waiting.close()
        content = "\n".join(logger.format_message(choice.get("message", {}))
            for choice in raw.get("choices", []))
        prefix = _call.get().get("stream_log_prefix")
        if prefix is not None:
            prefix.with_name(prefix.name + ".model.output").write_text(content, encoding="utf-8", newline="\n")
        usage = raw.get("usage") or {}
        model_finished(call_id, arguments.get("model"), usage, elapsed, image_count=image_count)
        usage_recorded = True
        _count_call(usage, elapsed)
        full_detail(f"[MODEL OUTPUT] {label}", _usage_summary(usage) + f"\nRound-trip latency: {elapsed:.2f} s"
            + ("\n" + logger.format_output(raw) if verbose else ""))
        show_panel(f"[MODEL OUTPUT] {label} | {elapsed:.2f}s",
            (_native_output_view(raw,usage,elapsed) if any(choice.get('message',{}).get('tool_calls') for choice in raw.get('choices',[]))
                else _output_view(content,usage,elapsed)) if verbose else _usage_view(usage, elapsed), tone="output")
        return response
    except BaseException as error:
        elapsed = monotonic() - started
        if not usage_recorded:
            model_finished(call_id, arguments.get("model"), {}, elapsed, status="FAILED",
                           error=str(error), image_count=image_count)
        _count_call({}, elapsed, failed=True)
        waiting.close()
        chain = _exception_chain(error)
        cause = ": ".join(f"{item['type']}: {item['message']}" for item in chain[1:]) or None
        _record("error", elapsed_seconds=elapsed,
            error_type=type(error).__name__, message=str(error), cause=cause,
            exception_chain=chain,
            traceback="".join(traceback.format_exception(error)))
        detail = f"Round-trip latency: {elapsed:.2f} s\n{type(error).__name__}: {error}"
        if cause:
            detail += "\nCause: " + cause
        show_panel(f"[MODEL FAILED] {label}", detail, tone="error", max_lines=12, max_chars=1800)
        raise
    finally:
        waiting.close()
        _call.reset(token)
