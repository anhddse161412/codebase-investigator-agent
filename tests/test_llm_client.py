import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from codebase_investigator.config import OllamaConfig
from codebase_investigator.llm_client import LLMClientError, OllamaClient, ToolCall


@dataclass
class StubOllama:
    url: str = ""
    status: int = 200
    body: bytes = b"{}"
    delay_seconds: float = 0.0
    paths: list[str] = field(default_factory=list)
    content_types: list[str] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def stub_ollama() -> Iterator[StubOllama]:
    stub = StubOllama()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            payload = self.rfile.read(length)
            stub.paths.append(self.path)
            stub.content_types.append(self.headers.get("Content-Type", ""))
            stub.requests.append(json.loads(payload.decode("utf-8")))

            if stub.delay_seconds:
                time.sleep(stub.delay_seconds)

            self.send_response(stub.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(stub.body)))
            self.end_headers()
            try:
                self.wfile.write(stub.body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    stub.url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield stub
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def make_client(stub: StubOllama, *, timeout_seconds: float = 5.0) -> OllamaClient:
    return OllamaClient(
        OllamaConfig(host=stub.url, model="test-model", timeout_seconds=timeout_seconds)
    )


def reply_body(**overrides: Any) -> bytes:
    payload: dict[str, Any] = {
        "model": "test-model",
        "message": {"role": "assistant", "content": "hello"},
        "prompt_eval_count": 12,
        "eval_count": 4,
        "done_reason": "stop",
    }
    payload.update(overrides)
    return json.dumps(payload).encode("utf-8")


def test_chat_sends_payload_and_parses_metadata(stub_ollama: StubOllama) -> None:
    stub_ollama.body = reply_body()
    client = make_client(stub_ollama)
    messages = [{"role": "user", "content": "ping"}]
    options = {"temperature": 0, "seed": 42}

    response = client.chat(messages, options=options)

    assert response.content == "hello"
    assert response.tool_calls == ()
    assert response.model == "test-model"
    assert response.prompt_tokens == 12
    assert response.completion_tokens == 4
    assert response.total_tokens == 16
    assert response.done_reason == "stop"
    assert 0 <= response.duration_ms < 5_000

    assert stub_ollama.paths == ["/api/chat"]
    assert len(stub_ollama.content_types) == 1
    assert stub_ollama.content_types[0].startswith("application/json")
    assert stub_ollama.requests == [
        {
            "model": "test-model",
            "messages": messages,
            "stream": False,
            "options": options,
        }
    ]


def test_chat_sends_tools_and_parses_native_tool_calls(stub_ollama: StubOllama) -> None:
    stub_ollama.body = reply_body(
        message={
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call-1",
                    "function": {
                        "name": "read_file",
                        "arguments": {"path": "orders/money.py"},
                    },
                },
                {
                    "function": {
                        "name": "search_code",
                        "arguments": '{"pattern": "total"}',
                    },
                },
            ],
        },
        prompt_eval_count=20,
        eval_count=9,
    )
    client = make_client(stub_ollama)
    schema = {
        "type": "function",
        "function": {"name": "read_file", "parameters": {"type": "object"}},
    }

    response = client.chat([{"role": "user", "content": "inspect"}], tools=[schema])

    assert response.content == ""
    assert response.prompt_tokens == 20
    assert response.completion_tokens == 9
    assert response.total_tokens == 29
    assert response.tool_calls == (
        ToolCall(name="read_file", arguments={"path": "orders/money.py"}, id="call-1"),
        ToolCall(name="search_code", arguments={"pattern": "total"}),
    )
    assert stub_ollama.requests[0]["tools"] == [schema]


def test_http_error_becomes_client_error_with_truncated_body(stub_ollama: StubOllama) -> None:
    stub_ollama.status = 500
    stub_ollama.body = b"x" * 500
    client = make_client(stub_ollama)

    with pytest.raises(LLMClientError) as exc_info:
        client.chat([{"role": "user", "content": "ping"}])

    message = str(exc_info.value)
    assert "HTTP 500" in message
    assert "x" * 301 not in message
    assert message.endswith("...")


def test_timeout_becomes_client_error(stub_ollama: StubOllama) -> None:
    stub_ollama.delay_seconds = 0.6
    stub_ollama.body = reply_body()
    client = make_client(stub_ollama, timeout_seconds=0.1)
    started = time.perf_counter()

    with pytest.raises(LLMClientError, match="Could not reach Ollama"):
        client.chat([{"role": "user", "content": "ping"}])

    assert time.perf_counter() - started < 0.6


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b"{}",
        b'{"message": {"content": 5}}',
        b'{"message": {}, "prompt_eval_count": -1}',
        b'{"message": {"tool_calls": "bad"}}',
        b'{"message": {"content": "", "tool_calls": [{"function": {"name": "x", '
        b'"arguments": "not-json"}}]}}',
    ],
)
def test_malformed_responses_become_client_errors(stub_ollama: StubOllama, body: bytes) -> None:
    stub_ollama.body = body
    client = make_client(stub_ollama)

    with pytest.raises(LLMClientError):
        client.chat([{"role": "user", "content": "ping"}])
