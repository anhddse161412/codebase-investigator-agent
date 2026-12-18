from pathlib import Path

from codebase_investigator import __main__ as cli
from codebase_investigator.agent import AgentResult, AgentStep
from codebase_investigator.llm_client import ToolCall
from codebase_investigator.workflow import (
    DEFAULT_FAILURE_QUESTION,
    Evidence,
    FailureInvestigation,
    InvestigationReport,
    PossibleCause,
)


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


def make_report(*, insufficient: bool = False) -> InvestigationReport:
    if insufficient:
        return InvestigationReport(
            summary="not enough evidence",
            evidence=(),
            possible_causes=(),
            fix_proposal=None,
            tests_to_rerun=(),
            insufficient_evidence=True,
            warnings=("marked insufficient_evidence because no evidence was provided",),
        )
    return InvestigationReport(
        summary="digital items are not excluded",
        evidence=(
            Evidence(source="orders/discounts.py:20", observation="eligible includes all items"),
        ),
        possible_causes=(
            PossibleCause(
                cause="digital items are not filtered",
                confidence="high",
                source="orders/discounts.py:20",
            ),
        ),
        fix_proposal="diff --git a/orders/discounts.py b/orders/discounts.py\n-old\n+new",
        tests_to_rerun=("tests/test_discounts.py::test_vip_discount_excludes_digital_items",),
        insufficient_evidence=False,
    )


def test_format_investigation_prints_all_report_sections() -> None:
    investigation = FailureInvestigation(agent_result=make_result(), report=make_report())

    text = cli.format_investigation(investigation)

    assert "Summary: digital items are not excluded" in text
    assert "Insufficient evidence: no" in text
    assert "- orders/discounts.py:20: eligible includes all items" in text
    assert "[high] digital items are not filtered (source: orders/discounts.py:20)" in text
    assert "Fix proposal (not applied):" in text
    assert "diff --git a/orders/discounts.py" in text
    assert "tests/test_discounts.py::test_vip_discount_excludes_digital_items" in text
    assert "status=done" in text


def test_format_investigation_prints_insufficient_flag_and_warnings() -> None:
    investigation = FailureInvestigation(
        agent_result=make_result(), report=make_report(insufficient=True)
    )

    text = cli.format_investigation(investigation)

    assert "Insufficient evidence: yes" in text
    assert "Evidence: (none)" in text
    assert "Possible causes: (none)" in text
    assert "Fix proposal: (none)" in text
    assert "Warnings:" in text
    assert "no evidence was provided" in text


def test_main_investigate_failure_reads_log_and_prints_report(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    log_file = tmp_path / "failure.log"
    log_file.write_text(
        "FAILED tests/test_discounts.py\nAssertionError: 90.00 != 50.00\n",
        encoding="utf-8",
        newline="\n",
    )
    requested: dict[str, object] = {}

    def fake_investigation(
        client, question, registry, *, failure_log, max_steps
    ) -> FailureInvestigation:
        requested["question"] = question
        requested["failure_log"] = failure_log
        requested["max_steps"] = max_steps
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
            "Why is the discount wrong?",
            "--max-steps",
            "5",
        ]
    )

    captured = capsys.readouterr()
    assert code == 0
    assert requested == {
        "question": "Why is the discount wrong?",
        "failure_log": "FAILED tests/test_discounts.py\nAssertionError: 90.00 != 50.00\n",
        "max_steps": 5,
    }
    assert "Summary: digital items are not excluded" in captured.out
    assert "Fix proposal (not applied):" in captured.out
    assert "status=done" in captured.out


def test_main_investigate_failure_accepts_log_without_question(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    log_file = tmp_path / "failure.log"
    log_file.write_text("1 failed\n", encoding="utf-8", newline="\n")
    requested: dict[str, object] = {}

    def fake_investigation(
        client, question, registry, *, failure_log, max_steps
    ) -> FailureInvestigation:
        requested["question"] = question
        requested["failure_log"] = failure_log
        return FailureInvestigation(agent_result=make_result(), report=make_report())

    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)
    monkeypatch.setattr(cli, "run_failure_investigation", fake_investigation)

    code = cli.main(["--mode", "investigate_failure", "--failure-log", str(log_file)])

    captured = capsys.readouterr()
    assert code == 0
    assert requested["question"] == DEFAULT_FAILURE_QUESTION
    assert requested["failure_log"] == "1 failed\n"
    assert "status=done" in captured.out


def test_main_investigate_failure_returns_one_on_parse_error(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    def fake_investigation(
        client, question, registry, *, failure_log, max_steps
    ) -> FailureInvestigation:
        return FailureInvestigation(
            agent_result=make_result(answer="unstructured prose"),
            report=None,
            report_error="could not parse structured report: invalid JSON: Expecting value",
        )

    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)
    monkeypatch.setattr(cli, "run_failure_investigation", fake_investigation)

    code = cli.main(["--mode", "investigate_failure", "Why?"])

    captured = capsys.readouterr()
    assert code == 1
    assert "unstructured prose" in captured.out
    assert "Report error: could not parse structured report" in captured.out
    assert "status=done" in captured.out


def test_main_investigate_failure_returns_one_for_failed_status(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    def fake_investigation(
        client, question, registry, *, failure_log, max_steps
    ) -> FailureInvestigation:
        return FailureInvestigation(
            agent_result=make_result(status="api_error", answer="", error="Ollama is down"),
            report=None,
        )

    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)
    monkeypatch.setattr(cli, "run_failure_investigation", fake_investigation)

    code = cli.main(["--mode", "investigate_failure", "Why?"])

    captured = capsys.readouterr()
    assert code == 1
    assert "Error: Ollama is down" in captured.out
    assert "status=api_error" in captured.out


def test_main_validates_cli_mode_inputs(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "load_config", lambda: object())
    monkeypatch.setattr(cli, "OllamaClient", lambda config: object())
    monkeypatch.setattr(cli, "DEFAULT_SAMPLE_REPO", tmp_path)

    ask_with_log = cli.main(["Question", "--failure-log", "missing.log"])
    captured = capsys.readouterr()
    assert ask_with_log == 1
    assert "--failure-log requires --mode investigate_failure" in captured.err

    missing_question = cli.main(["--mode", "ask"])
    captured = capsys.readouterr()
    assert missing_question == 1
    assert "question is required in ask mode" in captured.err

    missing_log = cli.main(
        ["--mode", "investigate_failure", "--failure-log", str(tmp_path / "missing.log")]
    )
    captured = capsys.readouterr()
    assert missing_log == 1
    assert "could not read failure log" in captured.err
