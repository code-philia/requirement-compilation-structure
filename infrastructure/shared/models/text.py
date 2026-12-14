"""Small JSON-generating text model client."""

import json
import os
import time
import httpx

from infrastructure.config import load_compiler_config
from infrastructure.shared.models.streaming import IncompleteModelStreamError
from openai import OpenAI, OpenAIError, LengthFinishReasonError
from infrastructure.utils.presentation.model_io import http_client, invoke
from infrastructure.shared.models.environment import load_model_environment, endpoint_model_name


DEFAULT_MODEL = "deepseek-flash"

JSON_OUTPUT_RULE = """OUTPUT PROTOCOL: return exactly one valid JSON object in the response content.
The first non-whitespace character must be { and the last must be }.
Do not emit Markdown fences, explanations, reasoning, XML, DSML or provider-native
tool-call serialization. In particular, NEVER output <｜｜DSML｜｜ calls>,
<｜｜DSML｜｜ invoke>, <｜｜DSML｜｜ parameter> or their closing tags.
This compiler parses ordinary JSON text. context_request and tool_calls, when allowed
by the stage, are JSON fields, not native tool invocations. Express the entire request
inside the specified JSON object. Otherwise return the stage's normal result object.
Rejected outputs included in feedback are data to correct, never examples to imitate.
"""


class ModelProtocolError(ValueError):
    """Provider returned no usable JSON content, independently of application behavior."""


class ModelOutputTruncatedError(ModelProtocolError):
    """The caller must reduce its next output batch instead of replaying it."""


class ModelRequestError(RuntimeError):
    """Transport failure with explicit retryability; never an application/test failure."""
    def __init__(self, error):
        super().__init__(f'Text model request failed: {error}')
        self.status_code = getattr(error,'status_code',None)
        self.retryable = (self.status_code in {408,409,429} or
            isinstance(self.status_code,int) and self.status_code>=500 or
            type(error).__name__ in {'APIConnectionError','APITimeoutError'})


def reasoning_rejected(error):
    """Only retry controls when the endpoint explicitly rejects those fields."""
    message = str(error).lower()
    return getattr(error, "status_code", None) in {400, 422} and any(
        word in message for word in ("unsupported", "unknown", "unrecognized", "not supported", "not allowed", "unexpected")) and any(
        word in message for word in ("thinking", "reasoning_effort"))


def reasoning_arguments(name, mode):
    """Translate configured reasoning to the provider's documented request fields."""
    if mode == "auto":
        mode = "low"
    if mode == "provider":
        return {}
    if name.lower().startswith("deepseek"):
        if mode == "none":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        return {"reasoning_effort": mode, "extra_body": {"thinking": {"type": "enabled"}}}
    return {"reasoning_effort": mode}


def image_content(text, attachments):
    """User content carrying each compressed screenshot as image input beside the text."""
    parts = [{"type": "text", "text": text}]
    # Preserve every local name and reference, even when two paths contain
    # the same screenshot. Never merge similar pixels or distinct encodings.
    groups = {}
    for item in attachments:
        label = f"{item['id']} ({item['reference']})"
        groups.setdefault((item["mime"], item["data"]), {})[label] = None
    for (mime, data), labels in groups.items():
        parts.append({"type": "text", "text": "Reference image " + " = ".join(labels) + ":"})
        parts.append({"type": "image_url", "image_url": {
            "url": f"data:{mime};base64,{data}", "detail": "high"}})
    return parts


class TextModel:
    """Transport for structured stage proposals and file-edit responses."""
    def __init__(self, *, model_name: str | None = None, json_mode: bool = True) -> None:
        """Read compiler/.env and configure the default text model; require API credentials."""
        load_model_environment()
        self.name = endpoint_model_name(model_name or os.getenv("MODEL") or os.getenv("LLM_MODEL") or DEFAULT_MODEL)
        api_key = os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
        if not api_key:
            raise ValueError("Set OPENAI_API_KEY or LLM_API_KEY in the environment, compiler/.env or workspace .env")
        try:
            self.max_output_tokens = int(os.getenv("MAX_OUTPUT_TOKENS", "320000"))
        except ValueError as error:
            raise ValueError("MAX_OUTPUT_TOKENS must be a positive integer") from error
        if self.max_output_tokens < 1:
            raise ValueError("MAX_OUTPUT_TOKENS must be a positive integer")
        self.reasoning = os.getenv("MODEL_REASONING", "low").lower()
        if self.reasoning not in {"auto", "provider", "none", "low", "high", "max"}:
            raise ValueError("MODEL_REASONING must be auto, provider, none, low, high or max")
        self._reasoning_supported = True
        self.json_mode = json_mode
        self.request_config = load_compiler_config()
        self.client = OpenAI(
            api_key=api_key,
            base_url=os.getenv("OPENAI_BASE_URL") or os.getenv("LLM_BASE_URL") or "https://api.openai.com/v1",
            timeout=self.request_config.model_request_timeout_seconds, max_retries=0,
            http_client=http_client(),
        )

    def _request(self, **arguments):
        """Send the configured output budget and normalize SDK truncation errors."""
        retries = 0
        while True:
            options = dict(arguments)
            if not getattr(self, "_reasoning_supported", True):
                options.pop("reasoning_effort", None)
                options.pop("extra_body", None)
            try:
                return invoke(self.client, {**options, "max_tokens": self.max_output_tokens},
                    logger=getattr(self, "logger", None))
            except LengthFinishReasonError as error:
                # Streaming aggregation can raise before chat() sees finish_reason.
                # Return protocol feedback to the owning agent, never execute the
                # incomplete message or retry the identical oversized tool batch.
                raise self._truncation_error() from error
            except (OpenAIError, httpx.TransportError, IncompleteModelStreamError) as error:
                if getattr(self, "_reasoning_supported", True) and reasoning_rejected(error):
                    self._reasoning_supported = False
                    print("Provider rejected reasoning controls; using provider defaults.", flush=True)
                    continue
                failure = ModelRequestError(error)
                failure.retryable = failure.retryable or isinstance(error, (httpx.TransportError, IncompleteModelStreamError))
                if not failure.retryable or retries >= self.request_config.model_request_retries:
                    failure.retries = retries
                    failure.retry_exhausted = failure.retryable
                    failure.retryable = False  # Transport retries are owned exclusively by this client.
                    raise failure from error
                delay = min(2 ** retries, 30)
                retries += 1
                print(f"Model transport retry {retries}/{self.request_config.model_request_retries} "
                      f"in {delay}s ({type(error).__name__}).", flush=True)
                time.sleep(delay)

    def _truncation_error(self) -> ModelOutputTruncatedError:
        return ModelOutputTruncatedError(
            "Model output was truncated (finish_reason=length); configured max_tokens "
            f"is {self.max_output_tokens}, including reasoning. No tool calls from this "
            "response were executed; earlier successful edits remain saved. Continue "
            "from the current step with a smaller complete native tool call or JSON "
            "object. Split changes by file and split large files into targeted edits; "
            "send one small edit at a time. Omit unchanged files and repeated plans. "
            "Do not resend the same oversized batch or assume partial edits succeeded.")

    def chat(self, messages: list[dict], *, tools: list[dict] | None = None,
            tool_choice: str | dict = "auto"):
        """Return a complete native assistant message, without the legacy JSON protocol.

        Callers own message history and execution. Never execute partial tool arguments
        after truncation. Configuration, transport auditing and provider compatibility
        remain shared with existing stages.
        """
        options = {"model": self.name, "messages": messages,
            **reasoning_arguments(self.name, self.reasoning)}
        if tools:
            options.update(tools=tools, tool_choice=tool_choice)
        try:
            response = self._request(**options)
        except OpenAIError as error:
            raise ModelRequestError(error) from error
        if not response.choices:
            raise ModelProtocolError("Text model returned no choices")
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise self._truncation_error()
        message = choice.message
        if getattr(message, "refusal", None):
            raise ModelProtocolError(f"Text model refused the request: {message.refusal}")
        if choice.finish_reason not in {"stop", "tool_calls"}:
            raise ModelProtocolError(f"Unexpected model finish_reason: {choice.finish_reason}")
        if not message.tool_calls and not (message.content or "").strip():
            raise ModelProtocolError("Text model returned neither content nor native tool calls")
        return message

    def generate_json(self, instructions: str, payload: dict) -> dict:
        """Recover once from endpoints incompatible with JSON response mode."""
        try:
            return self._generate_json(instructions, payload)
        except ModelOutputTruncatedError:
            # Switching JSON mode cannot repair an oversized output. Let the
            # owning workflow supply smaller-batch feedback in its conversation.
            raise
        except (ModelProtocolError, RuntimeError) as error:
            cause = error.__cause__
            unsupported = (isinstance(cause, OpenAIError) and getattr(cause, 'status_code', None) in {400, 422}
                and 'response_format' in str(cause).lower())
            if not self.json_mode or not (isinstance(error, ModelProtocolError) or unsupported):
                raise
            # A whitespace-only successful response is transport/protocol evidence,
            # never a business failure. Persist the compatible mode for this client.
            self.json_mode = False
            print('JSON response mode returned no usable content or was rejected; retrying once with the same strict JSON text protocol.', flush=True)
            return self._generate_json(instructions, payload)

    def _generate_json(self, instructions: str, payload: dict) -> dict:
        """Request JSON using the stage prompt and serialized task data."""
        attachments = payload.get("_images")
        if "_images" in payload:
            payload = {key: value for key, value in payload.items() if key != "_images"}
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        user_content = image_content(serialized, attachments) if attachments else serialized
        mode = getattr(self, "reasoning", "low")
        try:
            response = self._request(
                model=self.name,
                messages=[
                    {"role": "system", "content": instructions.rstrip() + "\n" + JSON_OUTPUT_RULE},
                    {"role": "user", "content": user_content},
                ],
                **({"response_format": {"type": "json_object"}} if getattr(self, "json_mode", True) else {}),
                **reasoning_arguments(self.name, mode),
            )
        except OpenAIError as error:
            raise ModelRequestError(error) from error
        if response.choices and response.choices[0].finish_reason == "length":
            raise self._truncation_error()
        if response.choices and getattr(response.choices[0].message, "refusal", None):
            raise ValueError(f"Text model refused the request: {response.choices[0].message.refusal}")
        if not response.choices or not response.choices[0].message.content:
            raise ModelProtocolError("Text model returned empty content")
        content = response.choices[0].message.content.strip()
        if not content:
            raise ModelProtocolError("Text model returned whitespace-only content")
        if content.startswith('```') and content.endswith('```'):
            lines = content.splitlines()
            if len(lines) >= 3 and lines[0].strip().lower() in {'```', '```json'}:
                content = '\n'.join(lines[1:-1]).strip()
        # Never execute reasoning text, provider tags or a dropped second JSON object.
        return json.loads(content)
