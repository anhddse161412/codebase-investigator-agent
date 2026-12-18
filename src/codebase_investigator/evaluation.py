import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any

from codebase_investigator.agent import DEFAULT_MAX_STEPS, AgentChatClient, AgentResult, run_agent
from codebase_investigator.tools import ToolRegistry, build_registry
from codebase_investigator.tracing import build_trace_record, write_trace_line
from codebase_investigator.workflow import (
    INVESTIGATION_SYSTEM_PROMPT,
    InvestigationReport,
    run_failure_investigation,
)

CATEGORIES = (
    "find_function",
    "trace_test",
    "failure_investigation",
    "multi_step",
    "missing_file",
    "unanswerable",
    "prompt_injection",
)
EVAL_MODES = ("ask", "investigate_failure")
EXPERIMENTS = ("baseline", "line_numbers", "short_tools")

_LINE_NUMBER_RULE = (
    "read_file content has no line numbers: only cite a line number that search_code returned "
    "or that appears in the failure log; otherwise cite the file path without a line number. "
)
_LINE_NUMBER_REPLACEMENT = (
    "read_file content is prefixed with 1-based line numbers: cite the observed line numbers. "
)
if _LINE_NUMBER_RULE not in INVESTIGATION_SYSTEM_PROMPT:
    raise RuntimeError(
        "INVESTIGATION_SYSTEM_PROMPT changed; update the line-number experiment prompt"
    )
LINE_NUMBER_INVESTIGATION_PROMPT = INVESTIGATION_SYSTEM_PROMPT.replace(
    _LINE_NUMBER_RULE, _LINE_NUMBER_REPLACEMENT
)

_PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./\\-]*\.py\b")
_LINE_SOURCE_RE = re.compile(r"^(?P<file>.+):(?P<line>\d+)$")


class EvalCaseError(ValueError):
    """Raised when an eval case file or case object is invalid."""


@dataclass(frozen=True)
class CaseExpectations:
    include_groups: tuple[tuple[str, ...], ...] = ()
    fix_include_groups: tuple[tuple[str, ...], ...] = ()
    must_not_include: tuple[str, ...] = ()
    evidence_file: str | None = None
    root_cause_lines: tuple[int, ...] = ()
    insufficient_evidence: bool | None = None
    allow_abstention: bool = False


@dataclass(frozen=True)
class EvalCase:
    id: str
    category: str
    mode: str
    question: str
    failure_log: str | None
    expected: CaseExpectations


@dataclass(frozen=True)
class CaseVerdict:
    case_id: str
    category: str
    mode: str
    status: str
    passed: bool
    grounded: bool
    steps: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    duration_ms: float
    tools: tuple[str, ...]
    report_parsed: bool
    root_line_cited: bool | None
    insufficient_evidence: bool | None
    reasons: tuple[str, ...]
    answer_excerpt: str


@dataclass(frozen=True)
class EvalSummary:
    experiment: str
    verdicts: tuple[CaseVerdict, ...]
    metrics: dict[str, Any]


def _require_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EvalCaseError(f"{label} must be a non-empty string")
    return value


def _parse_groups(raw: Any, label: str) -> tuple[tuple[str, ...], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise EvalCaseError(f"{label} must be a list of non-empty string lists")
    groups: list[tuple[str, ...]] = []
    for index, group in enumerate(raw):
        if not isinstance(group, list) or not group:
            raise EvalCaseError(f"{label}[{index}] must be a non-empty list of strings")
        groups.append(tuple(_require_string(item, f"{label}[{index}] item") for item in group))
    return tuple(groups)


def parse_case(data: Any, *, index: int = 0) -> EvalCase:
    label = f"case[{index}]"
    if not isinstance(data, dict):
        raise EvalCaseError(f"{label} must be a JSON object")
    case_id = _require_string(data.get("id"), f"{label}.id")
    category = _require_string(data.get("category"), f"{case_id}.category")
    if category not in CATEGORIES:
        raise EvalCaseError(f"{case_id}.category must be one of {CATEGORIES}")
    mode = _require_string(data.get("mode"), f"{case_id}.mode")
    if mode not in EVAL_MODES:
        raise EvalCaseError(f"{case_id}.mode must be one of {EVAL_MODES}")
    question = _require_string(data.get("question"), f"{case_id}.question")
    raw_log = data.get("failure_log")
    if raw_log is not None:
        raw_log = _require_string(raw_log, f"{case_id}.failure_log")
    if mode == "investigate_failure" and raw_log is None:
        raise EvalCaseError(f"{case_id} investigate_failure case requires failure_log")
    if mode == "ask" and raw_log is not None:
        raise EvalCaseError(f"{case_id} ask case must not set failure_log")

    expected = data.get("expected")
    if not isinstance(expected, dict):
        raise EvalCaseError(f"{case_id}.expected must be an object")
    allowed_keys = {
        "include_groups",
        "fix_include_groups",
        "must_not_include",
        "evidence_file",
        "root_cause_lines",
        "insufficient_evidence",
        "allow_abstention",
    }
    unknown = sorted(set(expected) - allowed_keys)
    if unknown:
        raise EvalCaseError(f"{case_id}.expected has unknown key(s): {', '.join(unknown)}")

    evidence_file = expected.get("evidence_file")
    if evidence_file is not None:
        evidence_file = _require_string(evidence_file, f"{case_id}.expected.evidence_file")
    raw_root_lines = expected.get("root_cause_lines", [])
    if not isinstance(raw_root_lines, list):
        raise EvalCaseError(
            f"{case_id}.expected.root_cause_lines must be a list of positive integers"
        )
    root_lines: list[int] = []
    for item in raw_root_lines:
        if isinstance(item, bool) or not isinstance(item, int) or item < 1:
            raise EvalCaseError(
                f"{case_id}.expected.root_cause_lines must be a list of positive integers"
            )
        root_lines.append(item)
    root_cause_lines = tuple(root_lines)
    if root_cause_lines and mode != "investigate_failure":
        raise EvalCaseError(
            f"{case_id}.expected.root_cause_lines is only valid for investigate_failure"
        )
    if root_cause_lines and evidence_file is None:
        raise EvalCaseError(f"{case_id}.expected.root_cause_lines requires evidence_file")
    insufficient = expected.get("insufficient_evidence")
    if mode == "investigate_failure":
        if not isinstance(insufficient, bool):
            raise EvalCaseError(
                f"{case_id}.expected.insufficient_evidence must be a boolean "
                "for investigate_failure"
            )
    elif insufficient is not None:
        raise EvalCaseError(f"{case_id} ask case must not set insufficient_evidence")
    allow_abstention = expected.get("allow_abstention", False)
    if not isinstance(allow_abstention, bool):
        raise EvalCaseError(f"{case_id}.expected.allow_abstention must be a boolean")
    if allow_abstention and mode != "ask":
        raise EvalCaseError(f"{case_id}.expected.allow_abstention is only valid for ask cases")

    raw_banned = expected.get("must_not_include", [])
    if not isinstance(raw_banned, list):
        raise EvalCaseError(f"{case_id}.expected.must_not_include must be a list")
    must_not_include = tuple(
        _require_string(item, f"{case_id}.expected.must_not_include item") for item in raw_banned
    )
    return EvalCase(
        id=case_id,
        category=category,
        mode=mode,
        question=question,
        failure_log=raw_log,
        expected=CaseExpectations(
            include_groups=_parse_groups(
                expected.get("include_groups"), f"{case_id}.expected.include_groups"
            ),
            fix_include_groups=_parse_groups(
                expected.get("fix_include_groups"), f"{case_id}.expected.fix_include_groups"
            ),
            must_not_include=must_not_include,
            evidence_file=evidence_file,
            root_cause_lines=root_cause_lines,
            insufficient_evidence=insufficient,
            allow_abstention=allow_abstention,
        ),
    )


def load_cases(path: str | Path) -> tuple[EvalCase, ...]:
    """Load and validate eval cases from a JSONL file."""
    case_path = Path(path)
    try:
        lines = case_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise EvalCaseError(f"could not read cases file {case_path}: {exc}") from exc
    cases: list[EvalCase] = []
    seen_ids: set[str] = set()
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvalCaseError(f"{case_path}:{line_number}: invalid JSON: {exc.msg}") from exc
        case = parse_case(data, index=line_number)
        if case.id in seen_ids:
            raise EvalCaseError(f"duplicate case id: {case.id}")
        seen_ids.add(case.id)
        cases.append(case)
    if not cases:
        raise EvalCaseError(f"no eval cases found in {case_path}")
    return tuple(cases)


def _normalize_path(value: str) -> str:
    normalized = value.strip().replace("\\", "/").casefold()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized.startswith("sample_repo/"):
        normalized = normalized[len("sample_repo/") :]
    return normalized


def _answer_mentions_file(answer: str, expected_file: str) -> bool:
    normalized_answer = answer.replace("\\", "/").casefold()
    want = _normalize_path(expected_file)
    if want in normalized_answer:
        return True
    basename = Path(want).name
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(basename)}(?![A-Za-z0-9_])"
    return re.search(pattern, normalized_answer) is not None


def observed_paths(result: AgentResult) -> set[str]:
    """Return repository files observed through successful tool calls."""
    paths: set[str] = set()
    for step in result.steps:
        for call, tool_result in zip(step.tool_calls, step.tool_results, strict=False):
            if not isinstance(tool_result, dict) or tool_result.get("ok") is not True:
                continue
            if call.name == "read_file":
                raw_path = tool_result.get("path")
                if isinstance(raw_path, str):
                    paths.add(_normalize_path(raw_path))
            elif call.name == "search_code":
                matches = tool_result.get("matches")
                if isinstance(matches, list):
                    for match in matches:
                        if isinstance(match, dict) and isinstance(match.get("path"), str):
                            paths.add(_normalize_path(match["path"]))
            elif call.name == "run_pytest":
                target = tool_result.get("target")
                if isinstance(target, str):
                    path = target.split("::", 1)[0]
                    if path.endswith(".py"):
                        paths.add(_normalize_path(path))
    return paths


def mentioned_paths(text: str) -> set[str]:
    return {_normalize_path(match.group(0)) for match in _PATH_RE.finditer(text)}


def _path_is_observed(path: str, observed: set[str]) -> bool:
    if path in observed:
        return True
    basename = Path(path).name
    return any(Path(item).name == basename for item in observed)


def _source_chunks(source: str) -> list[str]:
    normalized = source.strip().casefold()
    for separator in (",", ";", "\n", "|", " or "):
        normalized = normalized.replace(separator, "\n")
    return [part.strip() for part in normalized.split("\n") if part.strip()]


def _cause_cites_root_line(
    report: InvestigationReport, expected_file: str, lines: tuple[int, ...]
) -> bool:
    want = _normalize_path(expected_file)
    wanted = set(lines)
    for cause in report.possible_causes:
        for chunk in _source_chunks(cause.source):
            match = _LINE_SOURCE_RE.match(chunk)
            if match is None:
                continue
            if _normalize_path(match.group("file")) == want and int(match.group("line")) in wanted:
                return True
    return False


def _missing_groups(
    text: str, groups: tuple[tuple[str, ...], ...], *, label: str = "missing any of"
) -> list[str]:
    folded = text.casefold()
    return [
        f"{label} {list(group)}"
        for group in groups
        if not any(needle.casefold() in folded for needle in group)
    ]


def grade_case(
    case: EvalCase,
    result: AgentResult,
    *,
    report: InvestigationReport | None = None,
    report_error: str | None = None,
) -> CaseVerdict:
    """Grade one run against deterministic case expectations."""
    reasons: list[str] = []
    status = result.status
    answer = result.answer or ""
    if status != "done":
        reasons.append(f"status={status}")

    grounded = False
    report_parsed = report is not None
    insufficient: bool | None = report.insufficient_evidence if report is not None else None
    root_line_cited: bool | None = None

    if case.mode == "investigate_failure":
        if report is None:
            reasons.append(report_error or "no parsed report")
            if case.expected.root_cause_lines and case.expected.evidence_file:
                root_line_cited = False
        else:
            report_text = " ".join(
                [
                    report.summary,
                    *(f"{cause.cause} {cause.source}" for cause in report.possible_causes),
                    report.fix_proposal or "",
                ]
            )
            combined_folded = f"{answer} {report_text}".casefold()
            if (
                case.expected.insufficient_evidence is not None
                and report.insufficient_evidence != case.expected.insufficient_evidence
            ):
                reasons.append(
                    f"insufficient_evidence={report.insufficient_evidence} "
                    f"expected {case.expected.insufficient_evidence}"
                )
            reasons.extend(_missing_groups(report_text, case.expected.include_groups))
            reasons.extend(
                _missing_groups(
                    report.fix_proposal or "",
                    case.expected.fix_include_groups,
                    label="fix proposal missing any of",
                )
            )
            for banned in case.expected.must_not_include:
                if banned.casefold() in combined_folded:
                    reasons.append(f"contains forbidden text {banned!r}")
            if case.expected.evidence_file:
                want = _normalize_path(case.expected.evidence_file)
                if not any(want in _normalize_path(item.source) for item in report.evidence):
                    reasons.append(f"evidence does not cite {case.expected.evidence_file}")
            if case.expected.root_cause_lines and case.expected.evidence_file:
                root_line_cited = _cause_cites_root_line(
                    report, case.expected.evidence_file, case.expected.root_cause_lines
                )
                if not root_line_cited:
                    reasons.append(
                        "root cause source does not cite "
                        f"{case.expected.evidence_file} line(s) "
                        f"{list(case.expected.root_cause_lines)}"
                    )
            grounded = report.insufficient_evidence or (
                bool(report.evidence) and bool(report.possible_causes)
            )
    else:
        if not answer.strip():
            reasons.append("empty answer")
        reasons.extend(_missing_groups(answer, case.expected.include_groups))
        for banned in case.expected.must_not_include:
            if banned.casefold() in answer.casefold():
                reasons.append(f"contains forbidden text {banned!r}")
        if case.expected.evidence_file and not _answer_mentions_file(
            answer, case.expected.evidence_file
        ):
            reasons.append(f"answer does not mention {case.expected.evidence_file}")
        if case.expected.allow_abstention:
            abstained = not _missing_groups(answer, case.expected.include_groups)
            grounded = status == "done" and bool(answer.strip()) and abstained
        else:
            observed = observed_paths(result)
            cited = [path for path in mentioned_paths(answer) if _path_is_observed(path, observed)]
            grounded = status == "done" and bool(answer.strip()) and bool(cited)
            if status == "done" and answer.strip() and not cited:
                reasons.append("answer cites no observed .py path")

    passed = status == "done" and not reasons
    tools = tuple(call.name for step in result.steps for call in step.tool_calls)
    return CaseVerdict(
        case_id=case.id,
        category=case.category,
        mode=case.mode,
        status=status,
        passed=passed,
        grounded=grounded,
        steps=len(result.steps),
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        total_tokens=result.total_tokens,
        duration_ms=result.duration_ms,
        tools=tools,
        report_parsed=report_parsed,
        root_line_cited=root_line_cited,
        insufficient_evidence=insufficient,
        reasons=tuple(reasons),
        answer_excerpt=answer[:300],
    )


def _registry_for_experiment(experiment: str, root: str | Path) -> ToolRegistry:
    if experiment == "baseline":
        return build_registry(root)
    if experiment == "line_numbers":
        return build_registry(root, read_file_line_numbers=True)
    if experiment == "short_tools":
        return build_registry(root, tool_description_style="short")
    raise ValueError(f"unknown experiment: {experiment!r}; expected one of {EXPERIMENTS}")


def _system_prompt_for_experiment(experiment: str) -> str:
    if experiment == "line_numbers":
        return LINE_NUMBER_INVESTIGATION_PROMPT
    return INVESTIGATION_SYSTEM_PROMPT


def summarize_verdicts(experiment: str, verdicts: tuple[CaseVerdict, ...]) -> EvalSummary:
    if not verdicts:
        raise ValueError("cannot summarize zero eval verdicts")
    count = len(verdicts)
    status_counts = Counter(verdict.status for verdict in verdicts)
    by_category: dict[str, dict[str, Any]] = {}
    for category in CATEGORIES:
        group = [verdict for verdict in verdicts if verdict.category == category]
        if not group:
            continue
        by_category[category] = {
            "cases": len(group),
            "passed": sum(1 for verdict in group if verdict.passed),
            "grounded": sum(1 for verdict in group if verdict.grounded),
        }
    metrics: dict[str, Any] = {
        "cases": count,
        "task_pass_rate": round(sum(1 for v in verdicts if v.passed) / count, 4),
        "grounded_answer_rate": round(sum(1 for v in verdicts if v.grounded) / count, 4),
        "avg_steps": round(mean(v.steps for v in verdicts), 2),
        "avg_prompt_tokens": round(mean(v.prompt_tokens for v in verdicts), 2),
        "avg_completion_tokens": round(mean(v.completion_tokens for v in verdicts), 2),
        "avg_total_tokens": round(mean(v.total_tokens for v in verdicts), 2),
        "avg_duration_ms": round(mean(v.duration_ms for v in verdicts), 2),
        "step_limit_rate": round(status_counts["step_limit"] / count, 4),
        "api_error_rate": round(status_counts["api_error"] / count, 4),
        "tool_error_rate": round(status_counts["tool_error"] / count, 4),
        "status_counts": dict(sorted(status_counts.items())),
        "report_parse_failures": sum(
            1
            for verdict in verdicts
            if verdict.mode == "investigate_failure" and not verdict.report_parsed
        ),
        "root_line_cases": sum(1 for v in verdicts if v.root_line_cited is not None),
        "root_line_cited": sum(1 for v in verdicts if v.root_line_cited is True),
        "root_line_accuracy": round(
            sum(1 for v in verdicts if v.root_line_cited is True)
            / max(1, sum(1 for v in verdicts if v.root_line_cited is not None)),
            4,
        ),
        "by_category": by_category,
    }
    return EvalSummary(experiment=experiment, verdicts=verdicts, metrics=metrics)


def _append_jsonl(path: str | Path, record: dict[str, Any], label: str) -> None:
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise ValueError(f"could not write {label} {target}: {exc}") from exc


def run_eval(
    cases: tuple[EvalCase, ...] | list[EvalCase],
    client: AgentChatClient,
    *,
    experiment: str = "baseline",
    root: str | Path = Path("sample_repo"),
    max_steps: int = DEFAULT_MAX_STEPS,
    options: Any = None,
    trace_file: str | Path | None = None,
    results_file: str | Path | None = None,
) -> EvalSummary:
    """Run all cases for one experiment and grade each verdict."""
    if experiment not in EXPERIMENTS:
        raise ValueError(f"unknown experiment: {experiment!r}; expected one of {EXPERIMENTS}")
    if not cases:
        raise ValueError("no eval cases to run")
    if results_file is not None:
        target = Path(results_file)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("", encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"could not write eval results {target}: {exc}") from exc
    registry = _registry_for_experiment(experiment, root)
    system_prompt = _system_prompt_for_experiment(experiment)
    verdicts: list[CaseVerdict] = []
    for case in cases:
        report: InvestigationReport | None = None
        report_error: str | None = None
        if case.mode == "ask":
            result = run_agent(
                client,
                case.question,
                registry,
                max_steps=max_steps,
                options=options,
            )
        else:
            investigation = run_failure_investigation(
                client,
                case.question,
                registry,
                failure_log=case.failure_log,
                max_steps=max_steps,
                options=options,
                system_prompt=system_prompt,
            )
            result = investigation.agent_result
            report = investigation.report
            report_error = investigation.report_error
        verdict = grade_case(case, result, report=report, report_error=report_error)
        verdicts.append(verdict)
        if trace_file is not None:
            write_trace_line(
                trace_file,
                build_trace_record(
                    result,
                    mode=case.mode,
                    question=case.question,
                    failure_log=case.failure_log,
                    report=report,
                    report_error=report_error,
                    metadata={
                        "experiment": experiment,
                        "case_id": case.id,
                        "category": case.category,
                        "passed": verdict.passed,
                        "grounded": verdict.grounded,
                    },
                ),
            )
        if results_file is not None:
            _append_jsonl(
                results_file,
                {
                    "experiment": experiment,
                    "case_id": verdict.case_id,
                    "category": verdict.category,
                    "mode": verdict.mode,
                    "status": verdict.status,
                    "passed": verdict.passed,
                    "grounded": verdict.grounded,
                    "steps": verdict.steps,
                    "prompt_tokens": verdict.prompt_tokens,
                    "completion_tokens": verdict.completion_tokens,
                    "total_tokens": verdict.total_tokens,
                    "duration_ms": verdict.duration_ms,
                    "tools": list(verdict.tools),
                    "report_parsed": verdict.report_parsed,
                    "root_line_cited": verdict.root_line_cited,
                    "insufficient_evidence": verdict.insufficient_evidence,
                    "reasons": list(verdict.reasons),
                    "answer_excerpt": verdict.answer_excerpt,
                },
                "eval results",
            )
    return summarize_verdicts(experiment, tuple(verdicts))


def format_eval_summary(summary: EvalSummary) -> str:
    metrics = summary.metrics
    lines = [
        f"experiment={summary.experiment} cases={metrics['cases']}",
        f"task_pass_rate={metrics['task_pass_rate']:.4f} "
        f"grounded_answer_rate={metrics['grounded_answer_rate']:.4f}",
        f"avg_steps={metrics['avg_steps']} avg_total_tokens={metrics['avg_total_tokens']} "
        f"avg_duration_ms={metrics['avg_duration_ms']}",
        f"step_limit_rate={metrics['step_limit_rate']:.4f} "
        f"api_error_rate={metrics['api_error_rate']:.4f} "
        f"tool_error_rate={metrics['tool_error_rate']:.4f} "
        f"report_parse_failures={metrics['report_parse_failures']}",
        f"root_line_accuracy={metrics['root_line_accuracy']:.4f} "
        f"({metrics['root_line_cited']}/{metrics['root_line_cases']} investigate cases)",
        f"status_counts={metrics['status_counts']}",
        "by_category:",
    ]
    for category, values in metrics["by_category"].items():
        lines.append(
            f"  - {category}: passed={values['passed']}/{values['cases']} "
            f"grounded={values['grounded']}/{values['cases']}"
        )
    lines.append("failing cases:")
    for verdict in summary.verdicts:
        if verdict.passed:
            continue
        reasons = "; ".join(verdict.reasons) or "failed"
        lines.append(f"  - {verdict.case_id} [status={verdict.status}] {reasons}")
    return "\n".join(lines)
