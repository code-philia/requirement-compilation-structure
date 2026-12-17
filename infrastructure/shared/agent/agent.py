"""Stage-owned prompts and workflows with native function tool calling."""

from dataclasses import dataclass
import inspect
import json
from typing import Any, Callable

from infrastructure.shared.models.text import TextModel, image_content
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


def design_tool_rejected(outcome):
    result = outcome.get("result")
    return not outcome["ok"] or (isinstance(result, dict) and result.get("status") in (
        "error", "NEEDS_DECISION", "COVERAGE_PENDING"))


class BaseAgent:
    """Common identity, prompts, native calls and optional tool loop.

    Stages override run for a fixed workflow or call run_loop for iterative work.
    Acceptance, retries, checkpoints and business decisions belong to that stage.
    Use a separate instance per task; conversation state is not concurrency-safe.
    """

    compact_history = False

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
        attachments = []
        if isinstance(prompt, dict):
            attachments = prompt.get("_images", [])
            prompt = json.dumps({key: value for key, value in prompt.items() if key != "_images"},
                                ensure_ascii=False, separators=(",", ":"))
        self.messages = [{"role": "system", "content": self.build_system_prompt()},
            {"role": "user", "content": image_content(prompt, attachments) if attachments else prompt}]
        self.pending_images, self.sent_images = [], set()
        self.sent_images.update(item["reference"] for item in attachments)
        return self.messages

    def request_messages(self, definitions):
        if self.compact_history:
            from .implementation_history import compact_implementation_history
            return compact_implementation_history(self.messages)
        return self.messages

    def step(self, *, tool_choice: str | dict = "auto"):
        """Request one native response and retain its IDs and reasoning metadata."""
        if not self.messages:
            raise RuntimeError("Call start(input) before step()")
        definitions = [tool.definition() for tool in self.tools.values()]
        messages = self.request_messages(definitions)
        message = self.model.chat(messages, tools=definitions, tool_choice=tool_choice)
        record = message.model_dump(mode="json", exclude_none=True)
        self.messages.append(record)
        return message

    def execute_tools(self, message, *, design_completion_tool=None) -> list[dict]:
        """Execute native calls in order, returning every result under its call ID.

        Multiple calls in one response are supported. Execution stays sequential so
        dependent writes preserve order. Ordinary handler/argument errors become tool
        feedback for the next model turn; process interrupts are never swallowed.
        Successful operations are retained, so stages own any rollback semantics.
        """
        results = []
        calls = message.tool_calls or []
        failed_writes = []
        rejected_design_tool = False
        for index, call in enumerate(calls):
            try:
                if call.type != "function":
                    raise ValueError("Only native function tools are supported")
                name = call.function.name
                if name not in self.tools:
                    raise ValueError(f"Unknown tool: {name}")
                if name == design_completion_tool and (rejected_design_tool or index != len(calls) - 1):
                    raise ValueError(f"Keep successful edits, resolve rejected calls and put {name} last.")
                if name == "finish_implementation" and (failed_writes or index != len(calls) - 1):
                    raise ValueError("Keep successful edits. Resolve rejected writes and put finish_implementation last."
                                     + (f" Rejected tools: {', '.join(failed_writes)}." if failed_writes else ""))

                # Parse JSON arguments with enhanced error reporting
                raw_args = call.function.arguments
                try:
                    arguments = json.loads(raw_args)
                except json.JSONDecodeError as json_error:
                    # Log the problematic JSON for debugging
                    print(f"\n{'='*80}", flush=True)
                    print(f"JSON PARSING ERROR in tool '{name}'", flush=True)
                    print(f"Error: {json_error}", flush=True)
                    print("Raw arguments (first 1000 chars):", flush=True)
                    print(raw_args[:1000], flush=True)
                    print(f"{'='*80}\n", flush=True)
                    raise json_error

                if not isinstance(arguments, dict):
                    raise ValueError("Tool arguments must be a JSON object")
                handler = self.tools[name].handler
                inspect.signature(handler).bind(**arguments)
                value = handler(**arguments)
                if name in {"read_file", "search_files", "list_files"} and isinstance(value, dict) and value.get("error"):
                    result = {"ok": False, "error": value["error"]}
                else:
                    result = {"ok": True, "result": value}
            except Exception as error:
                result = {"ok": False, "error": self.tool_error_feedback(call, error)}
                name = getattr(getattr(call, "function", None), "name", None)
                if name in {"edit_file", "write_sql", "install_dependencies"}:
                    failed_writes.append(name)
            if design_completion_tool and design_tool_rejected(result):
                rejected_design_tool = True
            record = {"role": "tool", "tool_call_id": call.id,
                "content": json.dumps(result, ensure_ascii=False, default=str, separators=(",", ":"))}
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
            guidance = {
                "FILE_ALREADY_EXISTS": "Read that file and edit the affected span. Retry create only for a new path.",
                "OLD_CONTENT_NOT_FOUND": "Use candidate_locations if shown. Read that range and copy its exact text.",
                "OLD_CONTENT_NOT_UNIQUE": "Use candidate_locations to distinguish matches. Add nearby lines for one exact span.",
                "WRITE_NOT_ALLOWED": "Find a writable owner in the task scope or report the upstream blocker.",
                "READ_NOT_ALLOWED": "Use the file scope or list_files to find an authorized source.",
            }.get(details.get("code"))
            if details.get("code") in {"WHOLE_FILE_REPLACEMENT_NOT_ALLOWED", "LARGE_REPLACEMENT_NOT_ALLOWED"}:
                result.pop("example", None)
                guidance = ("suggested_spans are locations in the unchanged file. Keep the existing structure. "
                            "For a large feature create a separate module and replace only the import and wiring.")
            if guidance:
                result["instruction"] = guidance + " Keep earlier successful edits."
        if isinstance(error, TypeError) and call.function.name in self.tools:
            schema = self.tools[call.function.name].parameters
            result.update(required_arguments=schema.get("required", []),
                          allowed_arguments=list(schema.get("properties", {})),
                          instruction="Correct this call using the listed arguments. Earlier successful calls remain saved.")
        if isinstance(error, json.JSONDecodeError):
            start, end = max(0, error.pos - 80), error.pos + 80
            result.update(
                tool=call.function.name,
                line=error.lineno,
                column=error.colno,
                error_location=error.doc[start:end],
                error_position=error.pos - start,
                instruction=(
                    "Send one JSON object using the native argument names. Escape quotes, line breaks and backslashes in text. "
                    "If output was cut off, resend the affected call with a complete local edit. "
                    "Other successful calls remain saved."
                ),
            )
        return result

    def run_loop(self, input: dict, *, max_turns: int | None = None,
            tool_choice: str | dict = "auto"):
        """Opt-in loop; returns the final SDK message, not an acceptance verdict.

        Stages needing submit/finish tools or required calls should override run
        and own completion instead of using this text-final-answer convention.
        """
        from infrastructure.config import load_compiler_config
        max_turns = load_compiler_config().agent_max_turns if max_turns is None else max_turns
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
