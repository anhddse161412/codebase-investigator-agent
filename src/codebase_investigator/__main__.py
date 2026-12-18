import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from codebase_investigator.agent import DEFAULT_MAX_STEPS, AgentResult, run_agent
from codebase_investigator.config import load_config
from codebase_investigator.llm_client import LLMClientError, OllamaClient
from codebase_investigator.tools import build_registry
from codebase_investigator.tracing import build_trace_record, write_trace_line
from codebase_investigator.workflow import (
    DEFAULT_FAILURE_QUESTION,
    MAX_FAILURE_LOG_CHARS,
    FailureInvestigation,
    run_failure_investigation,
)

DEFAULT_SAMPLE_REPO = Path("sample_repo")


def _format_stats(result: AgentResult) -> str:
    tool_names = [call.name for step in result.steps for call in step.tool_calls]
    tools = ", ".join(tool_names) if tool_names else "(none)"
    return (
        f"status={result.status} steps={len(result.steps)} tools={tools} "
        f"prompt_tokens={result.prompt_tokens} completion_tokens={result.completion_tokens} "
        f"total_tokens={result.total_tokens} duration_ms={result.duration_ms:.2f}"
    )


def format_result(result: AgentResult) -> str:
    parts = [result.answer] if result.answer else []
    if result.error:
        parts.append(f"Error: {result.error}")
    parts.append(_format_stats(result))
    return "\n".join(parts)


def format_investigation(investigation: FailureInvestigation) -> str:
    result = investigation.agent_result
    report = investigation.report
    lines: list[str] = []
    if report is not None:
        lines.append(f"Summary: {report.summary}")
        lines.append(f"Insufficient evidence: {'yes' if report.insufficient_evidence else 'no'}")
        if report.evidence:
            lines.append("Evidence:")
            lines.extend(f"  - {item.source}: {item.observation}" for item in report.evidence)
        else:
            lines.append("Evidence: (none)")
        if report.possible_causes:
            lines.append("Possible causes:")
            lines.extend(
                f"  - [{cause.confidence}] {cause.cause} (source: {cause.source})"
                for cause in report.possible_causes
            )
        else:
            lines.append("Possible causes: (none)")
        if report.fix_proposal:
            lines.append("Fix proposal (not applied):")
            lines.append(report.fix_proposal)
        else:
            lines.append("Fix proposal: (none)")
        if report.tests_to_rerun:
            lines.append("Tests to rerun:")
            lines.extend(f"  - {test}" for test in report.tests_to_rerun)
        else:
            lines.append("Tests to rerun: (none)")
        if report.warnings:
            lines.append("Warnings:")
            lines.extend(f"  - {warning}" for warning in report.warnings)
    else:
        if result.answer:
            lines.append(result.answer)
        if investigation.report_error:
            lines.append(f"Report error: {investigation.report_error}")
    if result.error:
        lines.append(f"Error: {result.error}")
    lines.append(_format_stats(result))
    return "\n".join(lines)


def _read_failure_log(path: str) -> str:
    try:
        with Path(path).open("r", encoding="utf-8", newline="") as handle:
            return handle.read(MAX_FAILURE_LOG_CHARS + 1)
    except UnicodeDecodeError as exc:
        raise ValueError(f"failure log is not valid UTF-8: {path}") from exc
    except OSError as exc:
        detail = exc.strerror or str(exc)
        raise ValueError(f"could not read failure log {path}: {detail}") from exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="codebase-investigator",
        description="Ask the read-only codebase investigator about sample_repo.",
    )
    parser.add_argument("question", nargs="?", default=None, help="Question about the codebase")
    parser.add_argument(
        "--mode",
        choices=("ask", "investigate_failure"),
        default="ask",
        help="Run a question-answer session or a structured failure investigation",
    )
    parser.add_argument(
        "--failure-log",
        default=None,
        help="Path to a test failure log (only with --mode investigate_failure)",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=DEFAULT_MAX_STEPS,
        help=f"Maximum LLM steps before stopping (default: {DEFAULT_MAX_STEPS})",
    )
    parser.add_argument(
        "--trace-file",
        default=None,
        help="Optional JSONL file to append one trace record per run",
    )
    args = parser.parse_args(argv)

    failure_log: str | None = None
    try:
        client = OllamaClient(load_config())
        registry = build_registry(DEFAULT_SAMPLE_REPO)
        if args.mode == "ask":
            if args.failure_log is not None:
                raise ValueError("--failure-log requires --mode investigate_failure")
            if not args.question or not args.question.strip():
                raise ValueError("question is required in ask mode")
            result = run_agent(client, args.question, registry, max_steps=args.max_steps)
            if args.trace_file:
                write_trace_line(
                    args.trace_file,
                    build_trace_record(result, mode="ask", question=args.question),
                )
        else:
            failure_log = (
                _read_failure_log(args.failure_log) if args.failure_log is not None else None
            )
            question = (
                args.question.strip()
                if args.question and args.question.strip()
                else DEFAULT_FAILURE_QUESTION
            )
            investigation = run_failure_investigation(
                client,
                question,
                registry,
                failure_log=failure_log,
                max_steps=args.max_steps,
            )
            if args.trace_file:
                write_trace_line(
                    args.trace_file,
                    build_trace_record(
                        investigation.agent_result,
                        mode="investigate_failure",
                        question=question,
                        failure_log=failure_log,
                        report=investigation.report,
                        report_error=investigation.report_error,
                    ),
                )
    except (LLMClientError, ValueError) as exc:
        print(f"Agent failed: {exc}", file=sys.stderr)
        return 1

    if args.mode == "ask":
        print(format_result(result))
        return 0 if result.status == "done" else 1
    print(format_investigation(investigation))
    return (
        0 if investigation.agent_result.status == "done" and investigation.report is not None else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
