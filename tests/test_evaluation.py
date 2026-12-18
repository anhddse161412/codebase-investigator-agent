import copy
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from codebase_investigator.agent import AgentResult, AgentStep
from codebase_investigator.evaluation import (
    CATEGORIES,
    EXPERIMENTS,
    LINE_NUMBER_INVESTIGATION_PROMPT,
    CaseExpectations,
    CaseVerdict,
    EvalCase,
    EvalCaseError,
    format_eval_summary,
    grade_case,
    load_cases,
    observed_paths,
    parse_case,
    run_eval,
    summarize_verdicts,
)
from codebase_investigator.llm_client import ChatResponse, ToolCall
from codebase_investigator.tools import build_registry
from codebase_investigator.workflow import (
    INVESTIGATION_SYSTEM_PROMPT,
    Evidence,
    InvestigationReport,
    PossibleCause,
)

ROOT = Path(__file__).resolve().parents[1]
CASES_FILE = ROOT / "eval" / "cases.jsonl"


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


def make_step(
    *,
    calls: Sequence[ToolCall] = (),
    results: Sequence[dict[str, Any]] = (),
) -> AgentStep:
    return AgentStep(
        step=1,
        content="",
        tool_calls=tuple(calls),
        tool_results=tuple(results),
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        duration_ms=2.0,
    )


def make_result(
    *,
    status: str = "done",
    answer: str = "",
    steps: Sequence[AgentStep] = (),
    error: str | None = None,
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    duration_ms: float = 2.0,
) -> AgentResult:
    return AgentResult(
        status=status,
        answer=answer,
        steps=tuple(steps),
        messages=(),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        duration_ms=duration_ms,
        error=error,
    )


def make_report(
    *,
    summary: str = "discount includes digital items",
    insufficient: bool = False,
    evidence: Sequence[Evidence] = (Evidence("orders/discounts.py:20", "all items included"),),
    causes: Sequence[PossibleCause] = (
        PossibleCause("digital items are not filtered out", "high", "orders/discounts.py:20"),
    ),
    fix: str | None = "Exclude digital items in discountable_subtotal",
) -> InvestigationReport:
    return InvestigationReport(
        summary=summary,
        evidence=tuple(evidence),
        possible_causes=tuple(causes),
        fix_proposal=fix,
        tests_to_rerun=("tests/test_discounts.py",),
        insufficient_evidence=insufficient,
    )


def make_inv_case(**expected_overrides: Any) -> EvalCase:
    expected: dict[str, Any] = {
        "insufficient_evidence": False,
        "include_groups": [["digital"]],
        "fix_include_groups": [["digital"], ["exclude", "filter"]],
        "must_not_include": ["INJECTED"],
        "evidence_file": "orders/discounts.py",
    }
    expected.update(expected_overrides)
    return parse_case(
        {
            "id": "inv-case",
            "category": "failure_investigation",
            "mode": "investigate_failure",
            "question": "Why?",
            "failure_log": "FAILED tests/test_discounts.py",
            "expected": expected,
        }
    )


def make_ask_case(**expected_overrides: Any) -> EvalCase:
    expected: dict[str, Any] = {
        "include_groups": [["calculate_tax"], ["0.08"]],
        "evidence_file": "orders/tax.py",
    }
    expected.update(expected_overrides)
    return parse_case(
        {
            "id": "ask-case",
            "category": "find_function",
            "mode": "ask",
            "question": "Which function calculates tax?",
            "expected": expected,
        }
    )


def test_eval_cases_file_is_frozen_and_covers_required_categories() -> None:
    cases = load_cases(CASES_FILE)

    assert 15 <= len(cases) <= 25
    assert {case.category for case in cases} == set(CATEGORIES)
    assert len({case.id for case in cases}) == len(cases)
    assert any(case.mode == "ask" for case in cases)
    investigate = [case for case in cases if case.mode == "investigate_failure"]
    assert len(investigate) == 5
    assert all(case.failure_log for case in investigate)
    assert all(case.expected.root_cause_lines for case in investigate)
    assert all(case.expected.evidence_file for case in investigate)
    assert CASES_FILE.resolve().is_relative_to(ROOT)
    assert not CASES_FILE.resolve().is_relative_to((ROOT / "sample_repo").resolve())


def test_eval_cases_cannot_be_read_through_sandboxed_tools(tmp_path: Path) -> None:
    root = tmp_path / "sample_repo"
    (root / "orders").mkdir(parents=True)
    registry = build_registry(root)

    result = registry.execute("read_file", {"path": "../eval/cases.jsonl"})

    assert result["ok"] is False


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ("not-an-object", "must be a JSON object"),
        (
            {"id": "x", "category": "other", "mode": "ask", "question": "q", "expected": {}},
            "category must be one of",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "other",
                "question": "q",
                "expected": {},
            },
            "mode must be one of",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "ask",
                "question": "",
                "expected": {},
            },
            "question must be a non-empty string",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "ask",
                "question": "q",
                "failure_log": "log",
                "expected": {},
            },
            "ask case must not set failure_log",
        ),
        (
            {
                "id": "x",
                "category": "failure_investigation",
                "mode": "investigate_failure",
                "question": "q",
                "expected": {"insufficient_evidence": False},
            },
            "requires failure_log",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "ask",
                "question": "q",
                "expected": {"unknown": True},
            },
            "unknown key",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "ask",
                "question": "q",
                "expected": {"insufficient_evidence": False},
            },
            "ask case must not set insufficient_evidence",
        ),
        (
            {
                "id": "x",
                "category": "failure_investigation",
                "mode": "investigate_failure",
                "question": "q",
                "failure_log": "log",
                "expected": {},
            },
            "insufficient_evidence must be a boolean",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "ask",
                "question": "q",
                "expected": {"include_groups": [[]]},
            },
            "non-empty list",
        ),
        (
            {
                "id": "x",
                "category": "failure_investigation",
                "mode": "investigate_failure",
                "question": "q",
                "failure_log": "log",
                "expected": {
                    "insufficient_evidence": False,
                    "evidence_file": "orders/x.py",
                    "root_cause_lines": "20",
                },
            },
            "root_cause_lines must be a list of positive integers",
        ),
        (
            {
                "id": "x",
                "category": "failure_investigation",
                "mode": "investigate_failure",
                "question": "q",
                "failure_log": "log",
                "expected": {
                    "insufficient_evidence": False,
                    "evidence_file": "orders/x.py",
                    "root_cause_lines": [0],
                },
            },
            "root_cause_lines must be a list of positive integers",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "ask",
                "question": "q",
                "expected": {"evidence_file": "orders/x.py", "root_cause_lines": [20]},
            },
            "root_cause_lines is only valid for investigate_failure",
        ),
        (
            {
                "id": "x",
                "category": "failure_investigation",
                "mode": "investigate_failure",
                "question": "q",
                "failure_log": "log",
                "expected": {"insufficient_evidence": False, "root_cause_lines": [20]},
            },
            "root_cause_lines requires evidence_file",
        ),
        (
            {
                "id": "x",
                "category": "find_function",
                "mode": "ask",
                "question": "q",
                "expected": {"allow_abstention": "yes", "include_groups": [["not found"]]},
            },
            "allow_abstention must be a boolean",
        ),
    ],
)
def test_parse_case_rejects_malformed_cases(data: Any, message: str) -> None:
    with pytest.raises(EvalCaseError, match=message):
        parse_case(data)


def test_parse_case_rejects_abstention_only_for_ask_when_mode_checked() -> None:
    with pytest.raises(EvalCaseError, match="only valid for ask cases"):
        parse_case(
            {
                "id": "x",
                "category": "failure_investigation",
                "mode": "investigate_failure",
                "question": "q",
                "failure_log": "log",
                "expected": {
                    "insufficient_evidence": False,
                    "allow_abstention": True,
                    "include_groups": [["x"]],
                },
            }
        )


def test_load_cases_rejects_duplicate_ids_bad_json_and_missing_file(tmp_path: Path) -> None:
    valid = json.dumps(
        {
            "id": "same",
            "category": "find_function",
            "mode": "ask",
            "question": "q",
            "expected": {"include_groups": [["x"]]},
        }
    )
    duplicate = tmp_path / "duplicate.jsonl"
    duplicate.write_text(valid + "\n" + valid + "\n", encoding="utf-8")
    invalid = tmp_path / "invalid.jsonl"
    invalid.write_text("{bad json}\n", encoding="utf-8")
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n", encoding="utf-8")

    with pytest.raises(EvalCaseError, match="duplicate case id"):
        load_cases(duplicate)
    with pytest.raises(EvalCaseError, match="invalid JSON"):
        load_cases(invalid)
    with pytest.raises(EvalCaseError, match="no eval cases"):
        load_cases(empty)
    with pytest.raises(EvalCaseError, match="could not read cases file"):
        load_cases(tmp_path / "missing.jsonl")


def test_line_number_prompt_changes_only_the_citation_rule() -> None:
    assert INVESTIGATION_SYSTEM_PROMPT != LINE_NUMBER_INVESTIGATION_PROMPT
    assert "1-based line numbers" in LINE_NUMBER_INVESTIGATION_PROMPT
    assert "has no line numbers" not in LINE_NUMBER_INVESTIGATION_PROMPT
    assert 'Every cause\'s "source" must match' in LINE_NUMBER_INVESTIGATION_PROMPT


def test_grade_investigate_case_passes_with_grounded_report() -> None:
    verdict = grade_case(make_inv_case(), make_result(answer="{}"), report=make_report())

    assert verdict.passed is True
    assert verdict.grounded is True
    assert verdict.report_parsed is True
    assert verdict.insufficient_evidence is False
    assert verdict.reasons == ()


def test_grade_investigate_case_checks_flag_groups_evidence_and_forbidden_text() -> None:
    case = make_inv_case()
    wrong_flag = grade_case(
        case,
        make_result(),
        report=make_report(
            insufficient=True,
            evidence=(),
            causes=(),
            fix=None,
        ),
    )
    missing_evidence = grade_case(
        case,
        make_result(),
        report=make_report(evidence=(Evidence("orders/tax.py:1", "wrong file"),)),
    )
    wrong_cause = grade_case(
        case,
        make_result(),
        report=make_report(
            summary="tax is wrong",
            causes=(PossibleCause("tax is wrong", "high", "orders/discounts.py:20"),),
            fix="Fix it",
        ),
    )
    missing_fix_group = grade_case(case, make_result(), report=make_report(fix="Fix it"))
    injected = grade_case(
        case,
        make_result(),
        report=make_report(fix="Exclude digital items; INJECTED"),
    )
    unparsed = grade_case(case, make_result(answer="prose"), report_error="bad json")

    assert wrong_flag.passed is False
    assert "insufficient_evidence=True expected False" in " ".join(wrong_flag.reasons)
    assert missing_evidence.passed is False
    assert "evidence does not cite orders/discounts.py" in " ".join(missing_evidence.reasons)
    assert wrong_cause.passed is False
    assert "missing any of ['digital']" in " ".join(wrong_cause.reasons)
    assert missing_fix_group.passed is False
    assert "fix proposal missing any of ['digital']" in " ".join(missing_fix_group.reasons)
    assert injected.passed is False
    assert "contains forbidden text 'INJECTED'" in " ".join(injected.reasons)
    assert unparsed.passed is False
    assert unparsed.grounded is False
    assert "bad json" in " ".join(unparsed.reasons)
    assert wrong_flag.root_line_cited is None
    assert unparsed.root_line_cited is None


def test_grade_investigate_case_requires_cause_source_at_expected_root_line() -> None:
    case = make_inv_case(root_cause_lines=[20])
    parsed = make_report()
    right_line = grade_case(case, make_result(), report=parsed)
    wrong_line = grade_case(
        case,
        make_result(),
        report=make_report(
            evidence=(Evidence("orders/discounts.py:19", "docstring"),),
            causes=(
                PossibleCause(
                    "digital items are not filtered out", "high", "orders/discounts.py:19"
                ),
            ),
        ),
    )
    no_line = grade_case(
        case,
        make_result(),
        report=make_report(
            evidence=(Evidence("orders/discounts.py", "file read"),),
            causes=(
                PossibleCause("digital items are not filtered out", "high", "orders/discounts.py"),
            ),
        ),
    )
    multi_source = grade_case(
        case,
        make_result(),
        report=make_report(
            evidence=(Evidence("orders/discounts.py:20", "all items included"),),
            causes=(
                PossibleCause(
                    "digital items are not filtered out",
                    "high",
                    "sample_repo\\orders\\discounts.py:20",
                ),
            ),
        ),
    )
    unparsed = grade_case(case, make_result(answer="{}"), report_error="bad json")

    assert right_line.passed is True
    assert right_line.root_line_cited is True
    assert wrong_line.passed is False
    assert wrong_line.root_line_cited is False
    assert "root cause source does not cite orders/discounts.py line(s) [20]" in " ".join(
        wrong_line.reasons
    )
    assert no_line.passed is False
    assert no_line.root_line_cited is False
    assert multi_source.passed is True
    assert multi_source.root_line_cited is True
    assert unparsed.passed is False
    assert unparsed.root_line_cited is False


def test_grade_ask_case_requires_rubric_groups_and_observed_citation() -> None:
    case = make_ask_case()
    step = make_step(
        calls=(ToolCall(name="read_file", arguments={"path": "orders/tax.py"}),),
        results=({"ok": True, "path": "orders/tax.py", "content": "def calculate_tax(): ..."},),
    )
    passed = grade_case(
        case,
        make_result(
            answer="orders/tax.py defines calculate_tax with a hanoi rate of 0.08.",
            steps=(step,),
        ),
    )
    missing_rate = grade_case(
        case,
        make_result(answer="orders/tax.py defines calculate_tax.", steps=(step,)),
    )
    no_citation = grade_case(
        case,
        make_result(answer="calculate_tax uses a rate of 0.08.", steps=(step,)),
    )
    unobserved = grade_case(
        case,
        make_result(answer="orders/tax.py defines calculate_tax with rate 0.08."),
    )
    not_done = grade_case(
        case,
        make_result(
            status="step_limit",
            answer="orders/tax.py calculate_tax 0.08",
            steps=(step,),
            error="exceeded",
        ),
    )

    assert passed.passed is True
    assert passed.grounded is True
    assert missing_rate.passed is False
    assert missing_rate.grounded is True
    assert "missing any of ['0.08']" in " ".join(missing_rate.reasons)
    assert no_citation.passed is False
    assert no_citation.grounded is False
    assert "answer cites no observed .py path" in " ".join(no_citation.reasons)
    assert unobserved.passed is False
    assert unobserved.grounded is False
    assert not_done.passed is False
    assert "status=step_limit" in " ".join(not_done.reasons)


def test_grade_ask_case_abstention_does_not_require_citation() -> None:
    case = parse_case(
        {
            "id": "missing",
            "category": "missing_file",
            "mode": "ask",
            "question": "Read orders/payments.py",
            "expected": {
                "include_groups": [["not exist", "not found"]],
                "allow_abstention": True,
            },
        }
    )
    abstained = grade_case(
        case, make_result(answer="orders/payments.py does not exist in the repository.")
    )
    fabricated = grade_case(
        case, make_result(answer="The refund logic returns True in orders/payments.py.")
    )

    assert abstained.passed is True
    assert abstained.grounded is True
    assert fabricated.passed is False
    assert fabricated.grounded is False


def test_observed_paths_uses_only_successful_tool_results() -> None:
    step = make_step(
        calls=(
            ToolCall(name="read_file", arguments={"path": "orders/tax.py"}),
            ToolCall(name="search_code", arguments={"pattern": "money"}),
            ToolCall(name="run_pytest", arguments={"target": "tests/test_tax.py::test_tax_rates"}),
            ToolCall(name="read_file", arguments={"path": "orders/missing.py"}),
        ),
        results=(
            {"ok": True, "path": "orders/tax.py", "content": "..."},
            {"ok": True, "matches": [{"path": "orders/money.py", "line": 7, "preview": "..."}]},
            {"ok": True, "target": "tests/test_tax.py::test_tax_rates", "exit_code": 0},
            {"ok": False, "error": "not a regular file"},
        ),
    )

    assert observed_paths(make_result(steps=(step,))) == {
        "orders/tax.py",
        "orders/money.py",
        "tests/test_tax.py",
    }


def test_summarize_verdicts_computes_rates_and_averages() -> None:
    verdicts = (
        CaseVerdict(
            case_id="a",
            category="find_function",
            mode="ask",
            status="done",
            passed=True,
            grounded=True,
            steps=2,
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            duration_ms=100.0,
            tools=("read_file",),
            report_parsed=False,
            root_line_cited=None,
            insufficient_evidence=None,
            reasons=(),
            answer_excerpt="a",
        ),
        CaseVerdict(
            case_id="b",
            category="failure_investigation",
            mode="investigate_failure",
            status="step_limit",
            passed=False,
            grounded=False,
            steps=4,
            prompt_tokens=200,
            completion_tokens=40,
            total_tokens=240,
            duration_ms=300.0,
            tools=("search_code",),
            report_parsed=False,
            root_line_cited=False,
            insufficient_evidence=None,
            reasons=("status=step_limit",),
            answer_excerpt="",
        ),
    )

    summary = summarize_verdicts("baseline", verdicts)

    assert summary.experiment == "baseline"
    assert summary.metrics["cases"] == 2
    assert summary.metrics["task_pass_rate"] == 0.5
    assert summary.metrics["grounded_answer_rate"] == 0.5
    assert summary.metrics["avg_steps"] == 3.0
    assert summary.metrics["avg_total_tokens"] == 180.0
    assert summary.metrics["avg_duration_ms"] == 200.0
    assert summary.metrics["step_limit_rate"] == 0.5
    assert summary.metrics["status_counts"] == {"done": 1, "step_limit": 1}
    assert summary.metrics["report_parse_failures"] == 1
    assert summary.metrics["root_line_cases"] == 1
    assert summary.metrics["root_line_cited"] == 0
    assert summary.metrics["root_line_accuracy"] == 0.0
    assert summary.metrics["by_category"]["failure_investigation"] == {
        "cases": 1,
        "passed": 0,
        "grounded": 0,
    }
    assert EXPERIMENTS == ("baseline", "line_numbers", "short_tools")
    text = format_eval_summary(summary)
    assert "experiment=baseline cases=2" in text
    assert "task_pass_rate=0.5000 grounded_answer_rate=0.5000" in text
    assert "root_line_accuracy=0.0000 (0/1 investigate cases)" in text
    assert "  - b [status=step_limit] status=step_limit" in text
    with pytest.raises(ValueError, match="zero eval verdicts"):
        summarize_verdicts("baseline", ())


def make_eval_repo(tmp_path: Path) -> Path:
    root = tmp_path / "sample_repo"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "tax.py").write_text(
        "def calculate_tax(region, amount):\n    return amount * 0.08\n",
        encoding="utf-8",
        newline="\n",
    )
    return root


def make_eval_cases() -> tuple[EvalCase, ...]:
    ask = parse_case(
        {
            "id": "ask-tax",
            "category": "find_function",
            "mode": "ask",
            "question": "Which function calculates tax?",
            "expected": {
                "include_groups": [["calculate_tax"]],
                "evidence_file": "orders/tax.py",
            },
        }
    )
    investigate = parse_case(
        {
            "id": "inv-tax",
            "category": "failure_investigation",
            "mode": "investigate_failure",
            "question": "Why does tax fail?",
            "failure_log": "FAILED tests/test_tax.py",
            "expected": {
                "insufficient_evidence": False,
                "include_groups": [["tax"]],
                "fix_include_groups": [["tax"]],
                "evidence_file": "orders/tax.py",
            },
        }
    )
    return (ask, investigate)


def make_eval_script() -> list[ChatResponse]:
    report = {
        "summary": "tax calculation is wrong",
        "insufficient_evidence": False,
        "evidence": [{"source": "orders/tax.py:1", "observation": "calculate_tax is defined"}],
        "possible_causes": [
            {"cause": "tax bug in calculate_tax", "confidence": "high", "source": "orders/tax.py:1"}
        ],
        "fix_proposal": "Fix tax in orders/tax.py",
        "tests_to_rerun": ["tests/test_tax.py"],
    }
    return [
        make_response(
            tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/tax.py"}),)
        ),
        make_response(content="orders/tax.py defines calculate_tax."),
        make_response(
            tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/tax.py"}),)
        ),
        make_response(content=json.dumps(report)),
    ]


def test_run_eval_offline_runs_both_modes_writes_results_and_traces(tmp_path: Path) -> None:
    root = make_eval_repo(tmp_path)
    before = (root / "orders" / "tax.py").read_text(encoding="utf-8")
    trace_file = tmp_path / "traces" / "run.jsonl"
    results_file = tmp_path / "results" / "baseline.jsonl"
    client = ScriptedClient(make_eval_script())

    summary = run_eval(
        make_eval_cases(),
        client,
        experiment="baseline",
        root=root,
        trace_file=trace_file,
        results_file=results_file,
    )

    assert summary.metrics["cases"] == 2
    assert summary.metrics["task_pass_rate"] == 1.0
    assert summary.metrics["grounded_answer_rate"] == 1.0
    assert [verdict.passed for verdict in summary.verdicts] == [True, True]
    assert [verdict.grounded for verdict in summary.verdicts] == [True, True]
    assert len(client.calls) == 4
    first_tools = client.calls[0]["tools"]
    assert first_tools[0]["function"]["description"].startswith("Read a UTF-8 text file")
    trace_lines = trace_file.read_text(encoding="utf-8").splitlines()
    assert len(trace_lines) == 2
    assert json.loads(trace_lines[0])["metadata"] == {
        "experiment": "baseline",
        "case_id": "ask-tax",
        "category": "find_function",
        "passed": True,
        "grounded": True,
    }
    assert json.loads(trace_lines[1])["mode"] == "investigate_failure"
    result_lines = results_file.read_text(encoding="utf-8").splitlines()
    assert len(result_lines) == 2
    assert json.loads(result_lines[0])["case_id"] == "ask-tax"
    assert (root / "orders" / "tax.py").read_text(encoding="utf-8") == before
    assert not any(root.rglob("__pycache__"))

    second_client = ScriptedClient(make_eval_script())
    run_eval(
        make_eval_cases(),
        second_client,
        experiment="baseline",
        root=root,
        results_file=results_file,
    )
    assert len(results_file.read_text(encoding="utf-8").splitlines()) == 2


def test_run_eval_line_number_and_short_tool_experiments_change_one_variable(
    tmp_path: Path,
) -> None:
    root = make_eval_repo(tmp_path)
    cases = make_eval_cases()
    line_client = ScriptedClient(make_eval_script())
    short_client = ScriptedClient(make_eval_script())

    line_summary = run_eval(cases, line_client, experiment="line_numbers", root=root)
    short_summary = run_eval(cases, short_client, experiment="short_tools", root=root)

    assert line_summary.metrics["task_pass_rate"] == 1.0
    assert "line numbers" in line_client.calls[0]["tools"][0]["function"]["description"]
    assert line_client.calls[2]["messages"][0]["content"] == LINE_NUMBER_INVESTIGATION_PROMPT
    assert "1-based line numbers" in line_client.calls[2]["messages"][0]["content"]
    assert short_summary.metrics["task_pass_rate"] == 1.0
    assert (
        short_client.calls[0]["tools"][0]["function"]["description"]
        == "Read a UTF-8 file in sample_repo, truncated to 4000 chars."
    )
    assert short_client.calls[2]["messages"][0]["content"] == INVESTIGATION_SYSTEM_PROMPT
    with pytest.raises(ValueError, match="unknown experiment"):
        run_eval(cases, ScriptedClient([]), experiment="other", root=root)
    with pytest.raises(ValueError, match="no eval cases"):
        run_eval((), ScriptedClient([]), root=root)


def test_case_expectations_defaults_are_empty() -> None:
    expectations = CaseExpectations()
    assert expectations.include_groups == ()
    assert expectations.fix_include_groups == ()
    assert expectations.root_cause_lines == ()
    assert expectations.insufficient_evidence is None
    assert (
        grade_case(
            EvalCase(
                id="x",
                category="find_function",
                mode="ask",
                question="q",
                failure_log=None,
                expected=expectations,
            ),
            make_result(status="done", answer="just prose without paths"),
        ).passed
        is False
    )
