from pathlib import Path

from codebase_investigator import __main__ as cli
from codebase_investigator.agent import AgentResult, AgentStep
from codebase_investigator.llm_client import ToolCall


def make_result(
    status: str = "done", answer: str = "Answer", error: str | None = None
) -> AgentResult:
    step = AgentStep(
        step=1,
        content=answer,
        tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/money.py"}),),
        prompt_tokens=10,
        completion_tokens=3,
        total_tokens=13,
        duration_ms=2.5,
    )
    return AgentResult(
        status=status,
        answer=answer,
        steps=(step,),
        messages=(),
        prompt_tokens=10,
        completion_tokens=3,
        total_tokens=13,
        duration_ms=2.5,
        error=error,
    )


def test_format_result_includes_answer_evidence_and_usage() -> None:
    text = cli.format_result(make_result())

    assert "Answer" in text
    assert "status=done" in text
    assert "steps=1" in text
    assert "tools=read_file" in text
    assert "total_tokens=13" in text
    assert "duration_ms=2.50" in text


def test_format_result_includes_error_for_failed_status() -> None:
    text = cli.format_result(make_result(status="api_error", answer="", error="Ollama is down"))

    assert "status=api_error" in text
    assert "Error: Ollama is down" in text


def test_main_runs_agent_and_returns_zero_only_for_done(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = tmp_path / "sample_repo"
    root.mkdir()
    (root / "orders").mkdir()
    (root / "orders" / "money.py").write_text("ZERO = 0\n", encoding="utf-8")
    requested: dict[str, object] = {}

    def fake_run_agent(client, question, registry, *, max_steps):
        requested["question"] = question
        requested["max_steps"] = max_steps
        requested["schema_name"] = registry.schemas()[0]["function"]["name"]
        return make_result(status="step_limit", answer="", error="exceeded max_steps=2")

    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", root)
    monkeypatch.setattr(cli, "run_agent", fake_run_agent)

    code = cli.main(["What does money.py do?", "--max-steps", "2"])

    captured = capsys.readouterr()
    assert code == 1
    assert requested == {
        "question": "What does money.py do?",
        "max_steps": 2,
        "schema_name": "read_file",
    }
    assert "status=step_limit" in captured.out
    assert "Error: exceeded max_steps=2" in captured.out


def test_main_returns_one_on_bad_arguments(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)

    code = cli.main(["Question", "--max-steps", "0"])

    captured = capsys.readouterr()
    assert code == 1
    assert "Agent failed:" in captured.err
    assert "max_steps" in captured.err
