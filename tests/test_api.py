import copy
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from codebase_investigator.api import AgentDependencies, create_app, get_dependencies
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


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "sample_repo"
    (root / "orders").mkdir(parents=True)
    content = "from decimal import Decimal\n\n\ndef money(value: Decimal) -> Decimal:\n    ...\n"
    (root / "orders" / "money.py").write_text(content, encoding="utf-8", newline="\n")
    return root


def make_client(
    tmp_path: Path, script: Sequence[ChatResponse | Exception]
) -> tuple[TestClient, ScriptedClient]:
    app = create_app()
    fake = ScriptedClient(script)
    root = make_repo(tmp_path)

    def override() -> AgentDependencies:
        return AgentDependencies(client=fake, registry=build_registry(root))

    app.dependency_overrides[get_dependencies] = override
    return TestClient(app), fake


def test_health_endpoint_works() -> None:
    response = TestClient(create_app()).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ask_mode_returns_redacted_response(tmp_path: Path) -> None:
    client, fake = make_client(
        tmp_path,
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/money.py"}),),
                prompt_tokens=100,
                completion_tokens=20,
            ),
            make_response(content="It rounds monetary amounts.", prompt_tokens=200),
        ],
    )

    response = client.post("/investigate", json={"question": "What does money.py do?"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "done"
    assert body["answer"] == "It rounds monetary amounts."
    assert body["error"] is None
    assert body["report"] is None
    assert body["stats"] == {
        "steps": 2,
        "prompt_tokens": 300,
        "completion_tokens": 25,
        "total_tokens": 325,
        "duration_ms": 2.0,
    }
    # The internal conversation is never exposed.
    assert "messages" not in body
    assert "tool_calls" not in json.dumps(body)
    assert len(fake.calls) == 2


def test_ask_mode_maps_llm_failure_to_api_error_without_traceback(tmp_path: Path) -> None:
    client, _ = make_client(tmp_path, [LLMClientError("Ollama is down")])

    response = client.post("/investigate", json={"question": "Anything?"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "api_error"
    assert body["answer"] == ""
    assert body["error"] == "Ollama is down"
    assert "Traceback" not in response.text


def test_investigate_mode_returns_grounded_report(tmp_path: Path) -> None:
    report = {
        "summary": "money() is a stub with no rounding logic",
        "insufficient_evidence": False,
        "evidence": [
            {"source": "orders/money.py:2", "observation": "the module has no rounding code"}
        ],
        "possible_causes": [
            {
                "cause": "money() returns its argument unchanged",
                "confidence": "medium",
                "source": "orders/money.py:2",
            }
        ],
        "fix_proposal": "quantize the result to cents",
        "tests_to_rerun": ["tests/test_money.py"],
    }
    client, _ = make_client(
        tmp_path,
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/money.py"}),)
            ),
            make_response(content=json.dumps(report)),
        ],
    )

    response = client.post(
        "/investigate",
        json={"question": "Why does money() fail?", "mode": "investigate_failure"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "done"
    assert body["report_error"] is None
    parsed = body["report"]
    assert parsed["summary"] == report["summary"]
    assert parsed["insufficient_evidence"] is False
    assert parsed["fix_proposal"] == "quantize the result to cents"
    assert parsed["possible_causes"][0]["confidence"] == "medium"
    assert parsed["warnings"] == []


def test_investigate_mode_drops_unobserved_evidence_and_flags_insufficient(
    tmp_path: Path,
) -> None:
    report = {
        "summary": "suspicious conclusion",
        "insufficient_evidence": False,
        "evidence": [{"source": "orders/ghost.py:99", "observation": "never observed"}],
        "possible_causes": [
            {"cause": "ghost bug", "confidence": "high", "source": "orders/ghost.py:99"}
        ],
        "fix_proposal": "delete everything",
        "tests_to_rerun": [],
    }
    client, _ = make_client(tmp_path, [make_response(content=json.dumps(report))])

    response = client.post(
        "/investigate",
        json={"question": "Investigate this", "mode": "investigate_failure"},
    )

    assert response.status_code == 200
    parsed = response.json()["report"]
    assert parsed["insufficient_evidence"] is True
    assert parsed["evidence"] == []
    assert parsed["possible_causes"] == []
    assert parsed["fix_proposal"] is None
    assert parsed["warnings"]


def test_failure_log_only_investigation_uses_default_question(tmp_path: Path) -> None:
    report = {
        "summary": "no tool evidence",
        "insufficient_evidence": True,
        "evidence": [],
        "possible_causes": [],
        "fix_proposal": None,
        "tests_to_rerun": [],
    }
    client, fake = make_client(tmp_path, [make_response(content=json.dumps(report))])

    response = client.post(
        "/investigate",
        json={"mode": "investigate_failure", "failure_log": "FAILED tests/test_x.py::test_y"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "done"
    user_message = fake.calls[0]["messages"][1]["content"]
    assert "FAILED tests/test_x.py::test_y" in user_message


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"question": "   "},
        {"question": "q", "max_steps": 0},
        {"question": "q", "max_steps": 17},
        {"question": "q", "max_steps": True},
        {"question": "q", "max_steps": "8"},
        {"mode": "investigate_failure"},
        {"question": "q", "failure_log": "x" * 4001},
        {"question": "q", "mode": "bogus"},
        {"question": "q" * 2001},
    ],
)
def test_invalid_requests_return_422(tmp_path: Path, payload: dict[str, Any]) -> None:
    client, fake = make_client(tmp_path, [])

    response = client.post("/investigate", json=payload)

    assert response.status_code == 422
    assert fake.calls == []
