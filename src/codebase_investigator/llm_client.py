import json
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from codebase_investigator.config import OllamaConfig

MAX_ERROR_BODY_CHARS = 300


class LLMClientError(RuntimeError):
    """Infrastructure-level failure while calling the LLM."""


@dataclass(frozen=True)
class ToolCall:
    """A tool request proposed by the model. It is data, not an executed action."""

    name: str
    arguments: dict[str, Any]
    id: str | None = None


@dataclass(frozen=True)
class ChatResponse:
    content: str
    tool_calls: tuple[ToolCall, ...]
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    duration_ms: float
    done_reason: str | None = None


def _token_count(data: dict[str, Any], key: str) -> int:
    value = data.get(key, 0)
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LLMClientError(f"Ollama response has invalid {key!r}")
    return value


def _parse_tool_calls(raw: Any) -> tuple[ToolCall, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise LLMClientError("Ollama response message.tool_calls must be a list")

    calls: list[ToolCall] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise LLMClientError("Ollama response contains a non-object tool call")
        function = entry.get("function")
        if not isinstance(function, dict):
            raise LLMClientError("Ollama tool call is missing a function object")
        name = function.get("name")
        if not isinstance(name, str) or not name:
            raise LLMClientError("Ollama tool call is missing a function name")

        raw_arguments = function.get("arguments", {})
        if isinstance(raw_arguments, str):
            try:
                raw_arguments = json.loads(raw_arguments)
            except json.JSONDecodeError as exc:
                raise LLMClientError("Ollama tool call arguments are not valid JSON") from exc
        if raw_arguments is None:
            raw_arguments = {}
        if not isinstance(raw_arguments, dict):
            raise LLMClientError("Ollama tool call arguments must be an object")

        call_id = entry.get("id")
        if call_id is not None and not isinstance(call_id, str):
            raise LLMClientError("Ollama tool call id must be a string")
        calls.append(ToolCall(name=name, arguments=dict(raw_arguments), id=call_id))
    return tuple(calls)


class OllamaClient:
    """Small client for Ollama's non-streaming /api/chat endpoint."""

    def __init__(self, config: OllamaConfig | None = None) -> None:
        self.config = config or OllamaConfig()
        self._chat_url = f"{self.config.host}/api/chat"

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        options: Mapping[str, Any] | None = None,
        model: str | None = None,
    ) -> ChatResponse:
        payload: dict[str, Any] = {
            "model": model or self.config.model,
            "messages": [dict(message) for message in messages],
            "stream": False,
        }
        if tools is not None:
            payload["tools"] = [dict(tool) for tool in tools]
        if options is not None:
            payload["options"] = dict(options)

        request = Request(
            self._chat_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        started = time.perf_counter()
        try:
            with urlopen(request, timeout=self.config.timeout_seconds) as response:
                raw_body = response.read()
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace").strip()
            if len(body) > MAX_ERROR_BODY_CHARS:
                body = body[:MAX_ERROR_BODY_CHARS] + "..."
            detail = f": {body}" if body else ""
            raise LLMClientError(f"Ollama returned HTTP {exc.code}{detail}") from exc
        except (TimeoutError, URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise LLMClientError(
                f"Could not reach Ollama at {self.config.host}: {reason}. "
                "Is `ollama serve` running?"
            ) from exc
        duration_ms = (time.perf_counter() - started) * 1000.0

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LLMClientError("Ollama returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise LLMClientError("Ollama response must be a JSON object")
        message = data.get("message")
        if not isinstance(message, dict):
            raise LLMClientError("Ollama response is missing the 'message' object")
        content = message.get("content", "")
        if content is None:
            content = ""
        if not isinstance(content, str):
            raise LLMClientError("Ollama response message.content must be a string")

        prompt_tokens = _token_count(data, "prompt_eval_count")
        completion_tokens = _token_count(data, "eval_count")
        done_reason = data.get("done_reason")
        if not isinstance(done_reason, str):
            done_reason = None
        response_model = data.get("model")
        if not isinstance(response_model, str) or not response_model:
            response_model = model or self.config.model

        return ChatResponse(
            content=content,
            tool_calls=_parse_tool_calls(message.get("tool_calls")),
            model=response_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            duration_ms=round(duration_ms, 2),
            done_reason=done_reason,
        )
