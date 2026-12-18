import copy
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from codebase_investigator.agent import DEFAULT_OPTIONS, run_agent
from codebase_investigator.llm_client import ChatResponse, LLMClientError, ToolCall
from codebase_investigator.tools import build_registry


class ScriptedClient:
    def __init__(self, script: Sequence[ChatResponse | Exception]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> ChatResponse:
        self.calls.append(
            {
                "messages": copy.deepcopy(list(messages)),
                "tools": copy.deepcopy(list(tools or [])),
                "options": copy.deepcopy(dict(options or {})),
            }
        )
        next_item = self.script.pop(0)
        if isinstance(next_item, Exception):
            raise next_item
        return next_item


def make_response(
    content: str = "",
    tool_calls: Sequence[ToolCall] = (),
    *,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    duration_ms: float = 1.0,
) -> ChatResponse:
    return ChatResponse(
        content=content,
        tool_calls=tuple(tool_calls),
        model="fake-model",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        duration_ms=duration_ms,
        done_reason="stop",
    )


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "sample_repo"
    (root / "orders").mkdir(parents=True)
    content = "from decimal import Decimal\n\n\ndef money(value: Decimal) -> Decimal:\n    ...\n"
    (root / "orders" / "money.py").write_text(content, encoding="utf-8", newline="\n")
    return root, content


def test_agent_reads_file_feeds_result_back_and_answers(tmp_path: Path) -> None:
    root, content = make_repo(tmp_path)
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/money.py"}),),
                prompt_tokens=100,
                completion_tokens=20,
                duration_ms=12.5,
            ),
            make_response(
                content="It rounds monetary amounts to cents.",
                prompt_tokens=200,
                completion_tokens=30,
                duration_ms=20.0,
            ),
        ]
    )

    result = run_agent(
        client,
        "What does orders/money.py do?",
        build_registry(root),
        options={"temperature": 0},
    )

    assert result.status == "done"
    assert result.answer == "It rounds monetary amounts to cents."
    assert result.error is None
    assert len(result.steps) == 2
    assert result.steps[0].tool_calls[0].name == "read_file"
    assert result.steps[0].tool_results[0]["ok"] is True
    assert result.prompt_tokens == 300
    assert result.completion_tokens == 50
    assert result.total_tokens == 350
    assert result.duration_ms == 32.5

    assert len(client.calls) == 2
    first_call = client.calls[0]
    assert first_call["options"] == {"temperature": 0}
    assert first_call["tools"][0]["function"]["name"] == "read_file"
    assert [message["role"] for message in first_call["messages"]] == ["system", "user"]

    second_messages = client.calls[1]["messages"]
    assert [message["role"] for message in second_messages] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]
    assert second_messages[2]["tool_calls"] == [
        {"function": {"name": "read_file", "arguments": {"path": "orders/money.py"}}}
    ]
    assert second_messages[3]["tool_name"] == "read_file"
    tool_payload = json.loads(second_messages[3]["content"])
    assert tool_payload == {
        "ok": True,
        "path": "orders/money.py",
        "content": content,
        "truncated": False,
    }
    assert [message["role"] for message in result.messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
    ]


def test_agent_sends_tool_errors_back_and_recovers(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "../secret.txt"}),)
            ),
            make_response(
                tool_calls=(ToolCall(name="write_file", arguments={"path": "orders/money.py"}),)
            ),
            make_response(content="I could not read that file with the available tool."),
        ]
    )

    result = run_agent(client, "Read outside the repo", build_registry(root), max_steps=4)

    assert result.status == "done"
    assert result.answer == "I could not read that file with the available tool."
    assert len(result.steps) == 3
    tool_messages = [message for message in result.messages if message["role"] == "tool"]
    assert len(tool_messages) == 2
    first_error = json.loads(tool_messages[0]["content"])
    second_error = json.loads(tool_messages[1]["content"])
    assert first_error["ok"] is False
    assert second_error["ok"] is False
    assert "unknown tool" in second_error["error"]
    assert len(client.calls[2]["messages"]) == 6


def test_agent_runs_search_read_and_pytest_in_one_investigation(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    (root / "tests").mkdir()
    (root / "tests" / "test_money.py").write_text(
        "from orders.money import money\n\n\n"
        "def test_money_exists():\n"
        "    assert callable(money)\n",
        encoding="utf-8",
        newline="\n",
    )
    # Provide a tiny importable package for the temp sample repo.
    (root / "orders" / "money.py").write_text(
        "from decimal import Decimal\n\n\n"
        "def money(value: Decimal) -> Decimal:\n"
        "    return value\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(ToolCall(name="search_code", arguments={"pattern": "def money"}),)
            ),
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/money.py"}),)
            ),
            make_response(
                tool_calls=(
                    ToolCall(
                        name="run_pytest",
                        arguments={"target": "tests/test_money.py::test_money_exists"},
                    ),
                )
            ),
            make_response(content="money() returns the provided Decimal; its test passes."),
        ]
    )

    result = run_agent(client, "Check money.py and its test", build_registry(root), max_steps=5)

    assert result.status == "done"
    assert len(result.steps) == 4
    assert [call.name for step in result.steps for call in step.tool_calls] == [
        "search_code",
        "read_file",
        "run_pytest",
    ]
    assert all(item["ok"] for step in result.steps for item in step.tool_results)
    search_result = result.steps[0].tool_results[0]
    assert search_result["matches"][0]["path"] == "orders/money.py"
    pytest_result = result.steps[2].tool_results[0]
    assert pytest_result["passed"] is True
    assert pytest_result["exit_code"] == 0
    tool_messages = [message for message in result.messages if message["role"] == "tool"]
    assert [message["tool_name"] for message in tool_messages] == [
        "search_code",
        "read_file",
        "run_pytest",
    ]
    assert len(client.calls) == 4


def test_agent_handles_multiple_tool_calls_in_one_response(tmp_path: Path) -> None:
    root, content = make_repo(tmp_path)
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(
                    ToolCall(name="read_file", arguments={"path": "orders/money.py"}),
                    ToolCall(name="read_file", arguments={"path": "missing.py"}),
                )
            ),
            make_response(content="The first file exists; the second does not."),
        ]
    )

    result = run_agent(client, "Compare files", build_registry(root))

    assert result.status == "done"
    assert len(result.steps[0].tool_calls) == 2
    assert [result_item["ok"] for result_item in result.steps[0].tool_results] == [True, False]
    tool_messages = [message for message in result.messages if message["role"] == "tool"]
    assert len(tool_messages) == 2
    assert [message["tool_name"] for message in tool_messages] == ["read_file", "read_file"]
    assert json.loads(tool_messages[0]["content"])["content"] == content


def test_agent_repeated_calls_hit_step_limit(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    repeated = ToolCall(name="read_file", arguments={"path": "orders/money.py"})
    client = ScriptedClient([make_response(tool_calls=(repeated,)) for _ in range(5)])

    result = run_agent(client, "Loop forever", build_registry(root), max_steps=2)

    assert result.status == "step_limit"
    assert result.answer == ""
    assert result.error == "exceeded max_steps=2"
    assert len(result.steps) == 2
    assert len(client.calls) == 2
    assert client.calls[0]["options"] == DEFAULT_OPTIONS
    assert result.messages[-1]["role"] == "tool"


def test_agent_maps_client_error_to_api_error_and_keeps_prior_usage(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/money.py"}),),
                prompt_tokens=50,
                completion_tokens=7,
                duration_ms=4.5,
            ),
            LLMClientError("Ollama is down"),
        ]
    )

    result = run_agent(client, "What does money.py do?", build_registry(root), max_steps=4)

    assert result.status == "api_error"
    assert result.error == "Ollama is down"
    assert len(result.steps) == 1
    assert result.total_tokens == 57
    assert result.duration_ms == 4.5
    assert len(client.calls) == 2
    assert result.messages[-1]["role"] == "tool"


def test_agent_maps_unexpected_registry_failure_to_tool_error(tmp_path: Path) -> None:
    class RaisingRegistry:
        def schemas(self) -> list[dict[str, Any]]:
            return []

        def execute(self, name: str, arguments: Any) -> dict[str, Any]:
            raise RuntimeError("registry exploded")

    client = ScriptedClient(
        [make_response(tool_calls=(ToolCall(name="read_file", arguments={"path": "x"}),))]
    )

    result = run_agent(client, "Question", RaisingRegistry())  # type: ignore[arg-type]

    assert result.status == "tool_error"
    assert result.error == "registry exploded"
    assert len(result.steps) == 1


def test_agent_rejects_invalid_inputs(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root)
    client = ScriptedClient([])

    with pytest.raises(ValueError, match="question"):
        run_agent(client, "   ", registry)
    with pytest.raises(ValueError, match="max_steps"):
        run_agent(client, "Question", registry, max_steps=0)
    with pytest.raises(ValueError, match="max_steps"):
        run_agent(client, "Question", registry, max_steps=True)  # type: ignore[arg-type]
