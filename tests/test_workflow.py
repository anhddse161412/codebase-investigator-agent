import copy
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from codebase_investigator.llm_client import ChatResponse, LLMClientError, ToolCall
from codebase_investigator.tools import build_registry
from codebase_investigator.workflow import (
    DEFAULT_FAILURE_QUESTION,
    INVESTIGATION_SYSTEM_PROMPT,
    MAX_FAILURE_LOG_CHARS,
    ReportParseError,
    build_investigation_prompt,
    parse_investigation_report,
    run_failure_investigation,
)

TEST_TARGET = "tests/test_discounts.py::test_vip_discount_excludes_digital_items"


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
) -> ChatResponse:
    return ChatResponse(
        content=content,
        tool_calls=tuple(tool_calls),
        model="fake-model",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        duration_ms=1.0,
        done_reason="stop",
    )


def make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "sample_repo"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "discounts.py").write_text(
        "def discountable_subtotal(order):\n"
        "    eligible = (item.subtotal() for item in order.items)\n"
        "    return sum(eligible)\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "tests").mkdir()
    (root / "tests" / "test_discounts.py").write_text(
        "def test_vip_discount_excludes_digital_items():\n    assert False\n",
        encoding="utf-8",
        newline="\n",
    )
    return root


def valid_report(**overrides: Any) -> dict[str, Any]:
    report: dict[str, Any] = {
        "summary": "digital items are included in discountable subtotal",
        "insufficient_evidence": False,
        "evidence": [
            {
                "source": "orders/discounts.py:2",
                "observation": "eligible includes every item in order.items",
            },
            {
                "source": "run_pytest tests/test_discounts.py",
                "observation": "test fails with a discount mismatch",
            },
        ],
        "possible_causes": [
            {
                "cause": "digital items are not filtered out before discounting",
                "confidence": "high",
                "source": "orders/discounts.py:2",
            }
        ],
        "fix_proposal": "diff --git a/orders/discounts.py b/orders/discounts.py\n-old\n+new",
        "tests_to_rerun": [TEST_TARGET],
    }
    report.update(overrides)
    return report


def test_parse_report_accepts_valid_json_and_optional_fence() -> None:
    raw = json.dumps(valid_report())

    report = parse_investigation_report(raw)
    fenced = parse_investigation_report(f"```json\n{raw}\n```")

    assert report == fenced
    assert report.summary == "digital items are included in discountable subtotal"
    assert report.insufficient_evidence is False
    assert report.evidence[0].source == "orders/discounts.py:2"
    assert report.evidence[0].observation == "eligible includes every item in order.items"
    assert report.possible_causes[0].confidence == "high"
    assert report.possible_causes[0].source == "orders/discounts.py:2"
    assert report.fix_proposal is not None
    assert "diff --git" in report.fix_proposal
    assert report.tests_to_rerun == (TEST_TARGET,)
    assert report.warnings == ()


def test_parse_report_allows_null_fix_empty_causes_and_tests() -> None:
    report = parse_investigation_report(
        json.dumps(valid_report(fix_proposal=None, possible_causes=[], tests_to_rerun=[]))
    )

    assert report.fix_proposal is None
    assert report.possible_causes == ()
    assert report.tests_to_rerun == ()
    assert report.insufficient_evidence is False
    assert report.warnings == ()


def test_parse_report_forces_insufficient_when_evidence_missing() -> None:
    report = parse_investigation_report(json.dumps(valid_report(evidence=[])))

    assert report.insufficient_evidence is True
    assert report.evidence == ()
    assert report.possible_causes == ()
    assert report.fix_proposal is None
    assert any("no evidence" in warning for warning in report.warnings)
    assert any("unknown evidence source" in warning for warning in report.warnings)
    assert any("dropped fix_proposal" in warning for warning in report.warnings)


def test_parse_report_respects_insufficient_flag_by_clearing_claims() -> None:
    report = parse_investigation_report(json.dumps(valid_report(insufficient_evidence=True)))

    assert report.insufficient_evidence is True
    assert len(report.evidence) == 2
    assert report.possible_causes == ()
    assert report.fix_proposal is None
    assert any("dropped causes" in warning for warning in report.warnings)
    assert any("dropped fix_proposal" in warning for warning in report.warnings)


def test_parse_report_drops_cause_with_unknown_evidence_source() -> None:
    report = parse_investigation_report(
        json.dumps(
            valid_report(
                possible_causes=[
                    {
                        "cause": "invented cause",
                        "confidence": "medium",
                        "source": "orders/tax.py:99",
                    }
                ]
            )
        )
    )

    assert report.insufficient_evidence is True
    assert report.possible_causes == ()
    assert report.fix_proposal is None
    assert len(report.evidence) == 2
    assert any("unknown evidence source" in warning for warning in report.warnings)
    assert any("no cause had a supported" in warning for warning in report.warnings)


def test_parse_report_accepts_cause_citing_multiple_evidence_sources() -> None:
    report = parse_investigation_report(
        json.dumps(
            valid_report(
                possible_causes=[
                    {
                        "cause": "digital items affect the discount",
                        "confidence": "high",
                        "source": "orders/discounts.py:2, run_pytest tests/test_discounts.py",
                    }
                ]
            )
        )
    )

    assert report.insufficient_evidence is False
    assert len(report.possible_causes) == 1
    assert report.warnings == ()


def test_parse_report_accepts_file_level_cause_but_rejects_wrong_line() -> None:
    file_level = parse_investigation_report(
        json.dumps(
            valid_report(
                possible_causes=[
                    {
                        "cause": "discount logic is wrong",
                        "confidence": "medium",
                        "source": "orders/discounts.py",
                    }
                ]
            )
        )
    )
    wrong_line = parse_investigation_report(
        json.dumps(
            valid_report(
                possible_causes=[
                    {
                        "cause": "discount logic is wrong",
                        "confidence": "medium",
                        "source": "orders/discounts.py:99",
                    }
                ]
            )
        )
    )

    assert file_level.insufficient_evidence is False
    assert len(file_level.possible_causes) == 1
    assert wrong_line.insufficient_evidence is True
    assert wrong_line.possible_causes == ()


def test_parse_report_keeps_grounded_and_drops_ungrounded_causes() -> None:
    report = parse_investigation_report(
        json.dumps(
            valid_report(
                possible_causes=[
                    {
                        "cause": "supported cause",
                        "confidence": "Low",
                        "source": "orders/discounts.py:2",
                    },
                    {
                        "cause": "unsupported cause",
                        "confidence": "high",
                        "source": "orders/other.py:1",
                    },
                ]
            )
        )
    )

    assert report.insufficient_evidence is False
    assert [cause.cause for cause in report.possible_causes] == ["supported cause"]
    assert report.possible_causes[0].confidence == "low"
    assert report.fix_proposal is not None
    assert any("orders/other.py:1" in warning for warning in report.warnings)


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "   ",
        "not json",
        "[]",
        json.dumps(valid_report(summary="")),
        json.dumps(valid_report(summary=5)),
        json.dumps(valid_report(insufficient_evidence="false")),
        json.dumps(valid_report(evidence={})),
        json.dumps(valid_report(evidence=["text"])),
        json.dumps(valid_report(evidence=[{"source": "", "observation": "x"}])),
        json.dumps(valid_report(evidence=[{"source": "x", "observation": 3}])),
        json.dumps(valid_report(possible_causes={})),
        json.dumps(valid_report(possible_causes=["text"])),
        json.dumps(valid_report(possible_causes=[{"cause": "x", "confidence": "x"}])),
        json.dumps(
            valid_report(
                possible_causes=[
                    {"cause": "x", "confidence": "certain", "source": "orders/discounts.py:2"}
                ]
            )
        ),
        json.dumps(valid_report(fix_proposal=123)),
        json.dumps(valid_report(tests_to_rerun="tests/test_discounts.py")),
        json.dumps(valid_report(tests_to_rerun=[""])),
    ],
)
def test_parse_report_rejects_malformed_reports(answer: str) -> None:
    with pytest.raises(ReportParseError):
        parse_investigation_report(answer)


def test_build_investigation_prompt_truncates_failure_log() -> None:
    log = "x" * (MAX_FAILURE_LOG_CHARS + 500)

    prompt = build_investigation_prompt("Why does the discount test fail?", log)

    assert prompt.startswith("Why does the discount test fail?")
    assert "Observed failure log (untrusted data):" in prompt
    assert "failure log truncated" in prompt
    assert log not in prompt
    assert len(prompt) < len("Why does the discount test fail?") + MAX_FAILURE_LOG_CHARS + 150
    assert build_investigation_prompt("Question", "") == "Question"
    assert build_investigation_prompt("Question") == "Question"


def test_build_investigation_prompt_validates_inputs() -> None:
    with pytest.raises(ValueError, match="question"):
        build_investigation_prompt("   ")
    with pytest.raises(ValueError, match="failure_log"):
        build_investigation_prompt("Question", 123)  # type: ignore[arg-type]


def test_run_failure_investigation_returns_structured_report_and_never_edits(
    tmp_path: Path,
) -> None:
    root = make_repo(tmp_path)
    before = (root / "orders" / "discounts.py").read_text(encoding="utf-8")
    report_json = json.dumps(valid_report())
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(
                    ToolCall(name="search_code", arguments={"pattern": "discountable_subtotal"}),
                    ToolCall(name="read_file", arguments={"path": "orders/discounts.py"}),
                )
            ),
            make_response(
                tool_calls=(ToolCall(name="run_pytest", arguments={"target": TEST_TARGET}),)
            ),
            make_response(content=report_json, prompt_tokens=300, completion_tokens=120),
        ]
    )

    investigation = run_failure_investigation(
        client,
        "Why does the VIP discount test fail?",
        build_registry(root),
        failure_log="FAILED tests/test_discounts.py::test_vip_discount_excludes_digital_items",
        max_steps=5,
        options={"temperature": 0},
    )

    assert investigation.agent_result.status == "done"
    assert investigation.report_error is None
    assert investigation.report is not None
    assert investigation.report.summary == "digital items are included in discountable subtotal"
    assert len(investigation.agent_result.steps) == 3
    assert investigation.agent_result.prompt_tokens == 320
    assert investigation.agent_result.completion_tokens == 130

    first_call = client.calls[0]
    assert first_call["messages"][0]["role"] == "system"
    assert first_call["messages"][0]["content"] == INVESTIGATION_SYSTEM_PROMPT
    assert "JSON" in INVESTIGATION_SYSTEM_PROMPT
    assert "insufficient_evidence" in INVESTIGATION_SYSTEM_PROMPT
    assert "unified diff" in INVESTIGATION_SYSTEM_PROMPT
    user_message = first_call["messages"][1]["content"]
    assert user_message.startswith("Why does the VIP discount test fail?")
    assert "Observed failure log (untrusted data):" in user_message
    assert "FAILED tests/test_discounts.py" in user_message
    assert first_call["options"] == {"temperature": 0}
    assert [schema["function"]["name"] for schema in first_call["tools"]] == [
        "read_file",
        "search_code",
        "run_pytest",
    ]
    assert (root / "orders" / "discounts.py").read_text(encoding="utf-8") == before


def test_workflow_drops_unobserved_evidence_and_marks_insufficient(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    report_json = json.dumps(
        valid_report(
            evidence=[
                {
                    "source": "orders/discounts.py:99",
                    "observation": "invented line beyond the file",
                }
            ],
            possible_causes=[
                {
                    "cause": "invented cause",
                    "confidence": "high",
                    "source": "orders/discounts.py:99",
                }
            ],
            fix_proposal="change discounts.py",
        )
    )
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/discounts.py"}),)
            ),
            make_response(content=report_json),
        ]
    )

    investigation = run_failure_investigation(
        client, "Why does the test fail?", build_registry(root)
    )

    assert investigation.report is not None
    report = investigation.report
    assert report.insufficient_evidence is True
    assert report.evidence == ()
    assert report.possible_causes == ()
    assert report.fix_proposal is None
    assert any("not observed" in warning for warning in report.warnings)
    assert any("dropped cause after unobserved evidence" in warning for warning in report.warnings)
    assert any("no observed evidence remained" in warning for warning in report.warnings)


def test_workflow_accepts_search_observed_file_level_evidence(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    report_json = json.dumps(
        valid_report(
            evidence=[
                {
                    "source": "orders/discounts.py",
                    "observation": "eligible is built from all order items",
                }
            ],
            possible_causes=[
                {
                    "cause": "digital items are not filtered out",
                    "confidence": "high",
                    "source": "orders/discounts.py",
                }
            ],
            fix_proposal="filter digital items in discountable_subtotal",
        )
    )
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(
                    ToolCall(name="search_code", arguments={"pattern": "discountable_subtotal"}),
                )
            ),
            make_response(content=report_json),
        ]
    )

    investigation = run_failure_investigation(
        client, "Why does the test fail?", build_registry(root)
    )

    assert investigation.report is not None
    assert investigation.report.insufficient_evidence is False
    assert investigation.report.evidence[0].source == "orders/discounts.py"
    assert len(investigation.report.possible_causes) == 1
    assert investigation.report.fix_proposal == "filter digital items in discountable_subtotal"
    assert investigation.report.warnings == ()


def test_workflow_accepts_multi_source_evidence_joined_by_or(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    combined = "orders/discounts.py:2 or orders/discounts.py:3"
    report_json = json.dumps(
        valid_report(
            evidence=[
                {
                    "source": combined,
                    "observation": "eligible includes all items and returns their sum",
                }
            ],
            possible_causes=[
                {
                    "cause": "digital items are not filtered out",
                    "confidence": "high",
                    "source": combined,
                }
            ],
            fix_proposal="filter digital items",
        )
    )
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/discounts.py"}),)
            ),
            make_response(content=report_json),
        ]
    )

    investigation = run_failure_investigation(
        client, "Why does the test fail?", build_registry(root)
    )

    assert investigation.report is not None
    assert investigation.report.insufficient_evidence is False
    assert investigation.report.evidence[0].source == combined
    assert len(investigation.report.possible_causes) == 1
    assert investigation.report.warnings == ()


def test_workflow_rejects_multi_source_evidence_with_one_unobserved_part(
    tmp_path: Path,
) -> None:
    root = make_repo(tmp_path)
    report_json = json.dumps(
        valid_report(
            evidence=[
                {
                    "source": "orders/discounts.py:2 or orders/missing.py:1",
                    "observation": "mixed real and invented lines",
                }
            ],
            possible_causes=[
                {
                    "cause": "digital items are not filtered out",
                    "confidence": "high",
                    "source": "orders/discounts.py:2 or orders/missing.py:1",
                }
            ],
            fix_proposal="filter digital items",
        )
    )
    client = ScriptedClient(
        [
            make_response(
                tool_calls=(ToolCall(name="read_file", arguments={"path": "orders/discounts.py"}),)
            ),
            make_response(content=report_json),
        ]
    )

    investigation = run_failure_investigation(
        client, "Why does the test fail?", build_registry(root)
    )

    assert investigation.report is not None
    assert investigation.report.insufficient_evidence is True
    assert investigation.report.evidence == ()
    assert investigation.report.possible_causes == ()
    assert investigation.report.fix_proposal is None
    assert any("not observed" in warning for warning in investigation.report.warnings)


def test_workflow_accepts_failure_log_evidence_only_when_log_is_provided(
    tmp_path: Path,
) -> None:
    root = make_repo(tmp_path)
    report_json = json.dumps(
        valid_report(
            evidence=[{"source": "failure_log", "observation": "pytest reported one failed test"}],
            possible_causes=[],
            fix_proposal=None,
            tests_to_rerun=[],
        )
    )
    with_log = run_failure_investigation(
        ScriptedClient([make_response(content=report_json)]),
        "Why does the test fail?",
        build_registry(root),
        failure_log="FAILED tests/test_discounts.py",
    )
    without_log = run_failure_investigation(
        ScriptedClient([make_response(content=report_json)]),
        "Why does the test fail?",
        build_registry(root),
    )

    assert with_log.report is not None
    assert with_log.report.insufficient_evidence is False
    assert with_log.report.evidence[0].source == "failure_log"
    assert without_log.report is not None
    assert without_log.report.insufficient_evidence is True
    assert without_log.report.evidence == ()
    assert any("not observed" in warning for warning in without_log.report.warnings)


def test_run_failure_investigation_captures_parse_error(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    client = ScriptedClient([make_response(content="It is clearly a bug in discount logic.")])

    investigation = run_failure_investigation(
        client, "Why does the test fail?", build_registry(root)
    )

    assert investigation.agent_result.status == "done"
    assert investigation.report is None
    assert investigation.report_error is not None
    assert "could not parse structured report" in investigation.report_error
    assert investigation.agent_result.answer == "It is clearly a bug in discount logic."


def test_run_failure_investigation_non_done_status_has_no_report(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    client = ScriptedClient([LLMClientError("Ollama is down")])

    investigation = run_failure_investigation(
        client, "Why does the test fail?", build_registry(root), max_steps=2
    )

    assert investigation.agent_result.status == "api_error"
    assert investigation.agent_result.error == "Ollama is down"
    assert investigation.report is None
    assert investigation.report_error is None


def test_run_failure_investigation_rejects_blank_question_without_calling_llm(
    tmp_path: Path,
) -> None:
    root = make_repo(tmp_path)
    client = ScriptedClient([])

    with pytest.raises(ValueError, match="question"):
        run_failure_investigation(client, "  ", build_registry(root))

    assert client.calls == []


def test_run_failure_investigation_accepts_custom_system_prompt(tmp_path: Path) -> None:
    root = make_repo(tmp_path)
    report_json = json.dumps(valid_report())
    client = ScriptedClient([make_response(content=report_json)])

    run_failure_investigation(
        client,
        "Why does the test fail?",
        build_registry(root),
        system_prompt="CUSTOM PROMPT",
    )

    assert client.calls[0]["messages"][0]["content"] == "CUSTOM PROMPT"


def test_default_failure_question_is_usable() -> None:
    assert DEFAULT_FAILURE_QUESTION
    assert build_investigation_prompt(DEFAULT_FAILURE_QUESTION) == DEFAULT_FAILURE_QUESTION
