import json
from pathlib import Path

import pytest

from codebase_investigator import __main__ as cli
from codebase_investigator.agent import AgentResult, AgentStep
from codebase_investigator.llm_client import ToolCall
from codebase_investigator.tracing import (
    MAX_TRACE_TEXT_CHARS,
    build_trace_record,
    write_trace_line,
)
from codebase_investigator.workflow import (
    Evidence,
    FailureInvestigation,
    InvestigationReport,
    PossibleCause,
)


def make_result(*, status: str = "done", answer: str = "Answer", error: str | None = None):
    long_arg = "x" * (MAX_TRACE_TEXT_CHARS + 100)
    step = AgentStep(
        step=1,
        content="step content",
        tool_calls=(ToolCall(name="read_file", arguments={"path": long_arg}),),
        tool_results=(
            {"ok": True, "path": "orders/money.py", "content": "y" * (MAX_TRACE_TEXT_CHARS + 200)},
        ),
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        duration_ms=12.345,
    )
    return AgentResult(
        status=status,
        answer=answer,
        steps=(step,),
        messages=(),
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        duration_ms=1234.567,
        error=error,
    )


def make_report() -> InvestigationReport:
    return InvestigationReport(
        summary="summary",
        evidence=(Evidence(source="orders/discounts.py:20", observation="observed"),),
        possible_causes=(
            PossibleCause(cause="cause", confidence="high", source="orders/discounts.py:20"),
        ),
        fix_proposal="diff text",
        tests_to_rerun=("tests/test_discounts.py",),
        insufficient_evidence=False,
    )


def test_build_trace_record_captures_steps_tools_args_results_and_usage() -> None:
    record = build_trace_record(
        make_result(),
        mode="ask",
        question="q" * (MAX_TRACE_TEXT_CHARS + 50),
        metadata={"experiment": "baseline", "case_id": "c1", "passed": True},
    )

    assert record["mode"] == "ask"
    assert record["status"] == "done"
    assert record["error"] is None
    assert len(record["question"]) == MAX_TRACE_TEXT_CHARS
    assert record["question"].endswith("...[truncated]")
    assert "report" not in record
    assert record["totals"] == {
        "steps": 1,
        "prompt_tokens": 100,
        "completion_tokens": 20,
        "total_tokens": 120,
        "duration_ms": 1234.57,
    }
    step = record["steps"][0]
    assert step["step"] == 1
    assert step["tool_calls"][0]["name"] == "read_file"
    assert len(step["tool_calls"][0]["arguments"]["path"]) == MAX_TRACE_TEXT_CHARS
    assert len(step["tool_results"][0]) == MAX_TRACE_TEXT_CHARS
    assert step["tool_results"][0].endswith("...[truncated]")
    assert step["duration_ms"] == 12.35
    assert step["total_tokens"] == 120
    assert record["metadata"]["experiment"] == "baseline"
    assert record["metadata"]["passed"] is True
    assert isinstance(record["run_id"], str) and record["run_id"]


def test_build_trace_record_includes_investigation_report_summary() -> None:
    record = build_trace_record(
        make_result(status="step_limit", answer="", error="exceeded"),
        mode="investigate_failure",
        question="Why?",
        failure_log="log",
        report=make_report(),
        report_error=None,
    )
    unparsed = build_trace_record(
        make_result(),
        mode="investigate_failure",
        question="Why?",
        report_error="could not parse",
    )

    assert record["status"] == "step_limit"
    assert record["failure_log"] == "log"
    assert record["report"] == {
        "parsed": True,
        "report_error": None,
        "insufficient_evidence": False,
        "warnings": [],
        "evidence_count": 1,
        "cause_count": 1,
        "fix_proposal_present": True,
    }
    assert unparsed["report"]["parsed"] is False
    assert unparsed["report"]["report_error"] == "could not parse"
    assert unparsed["report"]["insufficient_evidence"] is None
    with pytest.raises(ValueError, match="mode"):
        build_trace_record(make_result(), mode="other", question="q")


def test_write_trace_line_appends_jsonl_and_reports_write_errors(tmp_path: Path) -> None:
    trace_file = tmp_path / "nested" / "runs.jsonl"
    record = build_trace_record(make_result(), mode="ask", question="hello")
    other = build_trace_record(make_result(status="api_error", answer=""), mode="ask", question="q")

    write_trace_line(trace_file, record)
    write_trace_line(trace_file, other)

    lines = trace_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["question"] == "hello"
    assert json.loads(lines[1])["status"] == "api_error"
    with pytest.raises(ValueError, match="could not write trace"):
        write_trace_line(tmp_path, record)


def test_main_writes_ask_trace_record(tmp_path: Path, monkeypatch) -> None:
    trace_file = tmp_path / "traces" / "ask.jsonl"

    def fake_run_agent(client, question, registry, *, max_steps):
        return make_result()

    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)
    monkeypatch.setattr(cli, "run_agent", fake_run_agent)

    code = cli.main(["What does money.py do?", "--trace-file", str(trace_file)])

    assert code == 0
    lines = trace_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["mode"] == "ask"
    assert record["question"] == "What does money.py do?"
    assert record["status"] == "done"
    assert record["steps"][0]["tool_calls"][0]["name"] == "read_file"


def test_main_writes_investigation_trace_record(tmp_path: Path, monkeypatch) -> None:
    trace_file = tmp_path / "investigation.jsonl"
    log_file = tmp_path / "failure.log"
    log_file.write_text("FAILED tests/test_discounts.py\n", encoding="utf-8", newline="\n")

    def fake_investigation(client, question, registry, *, failure_log, max_steps):
        return FailureInvestigation(agent_result=make_result(), report=make_report())

    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)
    monkeypatch.setattr(cli, "run_failure_investigation", fake_investigation)

    code = cli.main(
        [
            "--mode",
            "investigate_failure",
            "--failure-log",
            str(log_file),
            "--trace-file",
            str(trace_file),
        ]
    )

    assert code == 0
    record = json.loads(trace_file.read_text(encoding="utf-8").splitlines()[0])
    assert record["mode"] == "investigate_failure"
    assert record["failure_log"] == "FAILED tests/test_discounts.py\n"
    assert record["report"]["parsed"] is True
    assert record["report"]["evidence_count"] == 1


def test_main_reports_trace_write_failure(tmp_path: Path, monkeypatch, capsys) -> None:
    def fake_run_agent(client, question, registry, *, max_steps):
        return make_result()

    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)
    monkeypatch.setattr(cli, "run_agent", fake_run_agent)

    code = cli.main(["Question", "--trace-file", str(tmp_path)])

    captured = capsys.readouterr()
    assert code == 1
    assert "Agent failed: could not write trace" in captured.err
