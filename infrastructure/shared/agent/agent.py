"""Stage-owned prompts and workflows with native function tool calling."""

from dataclasses import dataclass
import inspect
import json
from typing import Any, Callable

from infrastructure.shared.models.text import TextModel, ModelRequestError, image_content
from infrastructure.utils.presentation.agent import AgentLogger
from infrastructure.utils.presentation.model_io import record_tool_execution


@dataclass(frozen=True)
class AgentTool:
    """An explicit native function schema and its stage-owned implementation.

    Register only authorized operations. This abstraction grants no filesystem,
    shell or network access; handlers retain their existing scope enforcement.
    """

    name: str
    description: str
    parameters: dict
    handler: Callable[..., Any]

    def definition(self) -> dict:
        return {"type": "function", "function": {"name": self.name,
            "description": self.description, "parameters": self.parameters}}


class AgentLoopExhausted(RuntimeError):
    """A bounded loop ended without a final answer; conversation stays on the agent."""


class BaseAgent:
    """Common identity, prompts, native calls and optional tool loop.

    Stages override run for a fixed workflow or call run_loop for iterative work.
    Acceptance, retries, checkpoints and business decisions belong to that stage.
    Use a separate instance per task; conversation state is not concurrency-safe.
    """

    def __init__(self, model_name: str | None = None, *, model=None,
            json_mode: bool = False) -> None:
        self.model = model if model is not None else TextModel(
            model_name=model_name, json_mode=json_mode)
        self.logger = AgentLogger(type(self).__name__)
        self.model.logger = self.logger
        self.messages: list[dict] = []
        self.tools: dict[str, AgentTool] = {}
        self.pending_images: list[dict] = []
        self.sent_images: set[str] = set()

    def build_system_prompt(self) -> str:
        return ""

    def build_user_prompt(self, input: dict) -> str | dict | list:
        return input

    def build_tools(self) -> list[AgentTool]:
        """Declare task-scoped native tools; no capabilities are enabled implicitly."""
        return []

    def start(self, input: dict) -> list[dict]:
        """Begin a fresh task; a custom run can then call step/execute_tools itself."""
        tools = self.build_tools()
        tools = [tool for tool in tools if tool.name != "bash"]
        self.tools = {tool.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("Agent tool names must be unique")
        prompt = self.build_user_prompt(input)
        if isinstance(prompt, dict):
            prompt = json.dumps(prompt, ensure_ascii=False)
        self.messages = [{"role": "system", "content": self.build_system_prompt()},
            {"role": "user", "content": prompt}]
        self.pending_images, self.sent_images = [], set()
        return self.messages

    def step(self, *, tool_choice: str | dict = "auto"):
        """Request one native response and retain its IDs and reasoning metadata."""
        if not self.messages:
            raise RuntimeError("Call start(input) before step()")
        definitions = [tool.definition() for tool in self.tools.values()]
        for attempt in range(3):
            try:
                message = self.model.chat(self.messages, tools=definitions, tool_choice=tool_choice)
                break
            except ModelRequestError as error:
                if not error.retryable or attempt==2:
                    raise
                from infrastructure.utils.presentation.console import show_panel
                show_panel('Model transport recovery | '+self.logger.name,
                    f'Transient request failure (HTTP {error.status_code or "connection"}); '
                    f'retry {attempt+1}/2 in the same conversation. No tools executed; no test/fix iteration consumed.',tone='waiting')
        record = message.model_dump(mode="json", exclude_none=True)
        self.messages.append(record)
        return message

    def execute_tools(self, message) -> list[dict]:
        """Execute native calls in order, returning every result under its call ID.

        Multiple calls in one response are supported. Execution stays sequential so
        dependent writes preserve order. Ordinary handler/argument errors become tool
        feedback for the next model turn; process interrupts are never swallowed.
        Successful operations are retained, so stages own any rollback semantics.
        """
        results = []
        for call in message.tool_calls or []:
            try:
                if call.type != "function":
                    raise ValueError("Only native function tools are supported")
                name = call.function.name
                if name not in self.tools:
                    raise ValueError(f"Unknown tool: {name}")

                # Parse JSON arguments with enhanced error reporting
                raw_args = call.function.arguments
                try:
                    arguments = json.loads(raw_args)
                except json.JSONDecodeError as json_error:
                    # Log the problematic JSON for debugging
                    print(f"\n{'='*80}", flush=True)
                    print(f"JSON PARSING ERROR in tool '{name}'", flush=True)
                    print(f"Error: {json_error}", flush=True)
                    print(f"Raw arguments (first 1000 chars):", flush=True)
                    print(raw_args[:1000], flush=True)
                    print(f"{'='*80}\n", flush=True)
                    raise json_error

                if not isinstance(arguments, dict):
                    raise ValueError("Tool arguments must be a JSON object")
                handler = self.tools[name].handler
                inspect.signature(handler).bind(**arguments)
                value = handler(**arguments)
                result = {"ok": True, "result": value}
            except Exception as error:
                result = {"ok": False, "error": self.tool_error_feedback(call, error)}
            record = {"role": "tool", "tool_call_id": call.id,
                "content": json.dumps(result, ensure_ascii=False, default=str)}
            self.messages.append(record)
            results.append(record)
            record_tool_execution(call.model_dump(mode="json"),
                json.loads(record["content"]), logger=self.logger)
        # Tool messages must stay contiguous after the call, so screenshots follow as one user message.
        fresh = list({item["reference"]: item for item in self.pending_images
            if item["reference"] not in self.sent_images}.values())
        self.pending_images = []
        if fresh:
            self.sent_images.update(item["reference"] for item in fresh)
            self.messages.append({"role": "user", "content": image_content(
                "Compressed reference screenshots requested by the preceding tool results.", fresh)})
        return results

    def tool_error_feedback(self, call, error):
        """Return local argument diagnostics without echoing a large failed proposal."""
        result = {"type": type(error).__name__, "message": str(error)}
        details = getattr(error, "feedback", None)
        if isinstance(details, dict):
            result.update(details)
        if isinstance(error,TypeError) and call.function.name in self.tools:
            schema = self.tools[call.function.name].parameters
            result.update(required_arguments=schema.get('required',[]),
                allowed_arguments=list(schema.get('properties',{})),
                instruction='Correct only this call using the listed native argument names; earlier successful calls remain saved.')
        if isinstance(error, json.JSONDecodeError):
            # Extract context around the error
            doc = error.doc
            pos = error.pos
            line_start = doc.rfind('\n', max(0, pos - 100), pos) + 1
            line_end = doc.find('\n', pos, min(len(doc), pos + 100))
            if line_end == -1:
                line_end = min(len(doc), pos + 100)
            error_line = doc[line_start:line_end]
            error_col = pos - line_start

            result.update(
                tool=call.function.name,
                line=error.lineno,
                column=error.colno,
                error_location=error_line,
                error_position=error_col,
                instruction=(
                    f'JSON PARSE ERROR at line {error.lineno}, column {error.colno}: {error.msg}\n'
                    f'Error context: ...{error_line}...\n'
                    f'Position marker: {" " * min(error_col, 50)}^\n\n'
                    'CRITICAL RULES FOR JSON TOOL ARGUMENTS:\n'
                    '1. All field names MUST be in double quotes: {"field": value}, NOT {field: value}\n'
                    '2. String values MUST use double quotes: {"name": "value"}, NOT {\'name\': \'value\'}\n'
                    '3. No trailing commas: {"a": 1, "b": 2}, NOT {"a": 1, "b": 2,}\n'
                    '4. Escape special characters in strings: "line\\n", "quote\\"", "backslash\\\\"\n'
                    '5. For large content, verify JSON is valid before submitting\n'
                    '6. If the response was truncated, send independent file edits in separate calls. Preserve each coherent code block.\n\n'
                    'Retry ONLY this failed call with valid JSON. Other successful calls remain saved.'
                )
            )
        return result

    def run_loop(self, input: dict, *, max_turns: int = 20,
            tool_choice: str | dict = "auto"):
        """Opt-in loop; returns the final SDK message, not an acceptance verdict.

        Stages needing submit/finish tools or required calls should override run
        and own completion instead of using this text-final-answer convention.
        """
        if max_turns < 1:
            raise ValueError("max_turns must be positive")
        self.start(input)
        for _ in range(max_turns):
            message = self.step(tool_choice=tool_choice)
            if not message.tool_calls:
                return message
            self.execute_tools(message)
        raise AgentLoopExhausted(
            f"{type(self).__name__} exhausted {max_turns} model turns; "
            "task completion has not been established")

    def run(self, input: dict):
        """Implement a fixed workflow or delegate to run_loop in each stage."""
        raise NotImplementedError("Stage agents must implement run(input)")
