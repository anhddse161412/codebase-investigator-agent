from collections.abc import Mapping, Sequence
from typing import Any

from scripts import phase1_stateless, phase1_tool_probe

from codebase_investigator.llm_client import ChatResponse, ToolCall


class FakeStatelessClient:
    def __init__(self, replies: Sequence[str]) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        options: Mapping[str, Any] | None = None,
    ) -> ChatResponse:
        self.calls.append(
            {
                "messages": [dict(message) for message in messages],
                "options": dict(options or {}),
            }
        )
        reply = self._replies[len(self.calls) - 1]
        prompt_tokens = 10 * len(self.calls)
        return ChatResponse(
            content=reply,
            tool_calls=(),
            model="fake-model",
            prompt_tokens=prompt_tokens,
            completion_tokens=5,
            total_tokens=prompt_tokens + 5,
            duration_ms=1.25,
            done_reason="stop",
        )


class FakeToolProbeClient:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.tools: list[Mapping[str, Any]] = []
        self.options: dict[str, Any] = {}

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> ChatResponse:
        self.messages = [dict(message) for message in messages]
        self.tools = list(tools or [])
        self.options = dict(options or {})
        return ChatResponse(
            content="",
            tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/money.py"}),),
            model="fake-model",
            prompt_tokens=30,
            completion_tokens=12,
            total_tokens=42,
            duration_ms=7.5,
            done_reason="stop",
        )


def test_stateless_experiment_controls_history_between_calls() -> None:
    third_reply = (
        f"Your name is {phase1_stateless.PROFILE_NAME} and your access phrase is "
        f"{phase1_stateless.ACCESS_PHRASE}."
    )
    client = FakeStatelessClient(["Got it.", "UNKNOWN", third_reply])

    report = phase1_stateless.run_stateless_experiment(client)

    assert len(client.calls) == 3
    first_messages = client.calls[0]["messages"]
    second_messages = client.calls[1]["messages"]
    third_messages = client.calls[2]["messages"]
    system_message = {"role": "system", "content": phase1_stateless.SYSTEM_PROMPT}
    assert first_messages == [
        system_message,
        {"role": "user", "content": phase1_stateless.SETUP_PROMPT},
    ]
    assert second_messages == [
        system_message,
        {"role": "user", "content": phase1_stateless.PROBE_PROMPT},
    ]
    assert third_messages == [
        *first_messages,
        {"role": "assistant", "content": "Got it."},
        {"role": "user", "content": phase1_stateless.PROBE_PROMPT},
    ]
    assert all(call["options"] == phase1_stateless.DETERMINISTIC_OPTIONS for call in client.calls)

    calls = report["calls"]
    assert [call["messages_sent"] for call in calls] == [2, 2, 4]
    assert [call["total_tokens"] for call in calls] == [15, 25, 35]
    assert report["observed"] == {
        "without_history_contains_phrase": False,
        "with_history_contains_phrase": True,
    }
    assert report["totals"] == {
        "prompt_tokens": 60,
        "completion_tokens": 15,
        "total_tokens": 75,
        "duration_ms": 3.75,
    }

    formatted = phase1_stateless.format_report(report)
    assert "probe without history" in formatted
    assert "Without history: contains phrase=False" in formatted
    assert "With history: contains phrase=True" in formatted


def test_tool_probe_checks_native_tool_calls_without_executing() -> None:
    client = FakeToolProbeClient()

    report = phase1_tool_probe.run_tool_probe(client)

    assert client.messages == [
        {"role": "system", "content": phase1_tool_probe.SYSTEM_PROMPT},
        {"role": "user", "content": phase1_tool_probe.USER_PROMPT},
    ]
    assert client.tools == [phase1_tool_probe.READ_FILE_TOOL]
    assert client.options == phase1_tool_probe.DETERMINISTIC_OPTIONS
    assert report["tool_call_count"] == 1
    assert report["tool_calls"] == [
        {"name": "read_file", "arguments": {"path": "orders/money.py"}},
    ]
    assert report["total_tokens"] == 42
    formatted = phase1_tool_probe.format_report(report)
    assert "Tool calls emitted: 1" in formatted
    assert "read_file" in formatted
