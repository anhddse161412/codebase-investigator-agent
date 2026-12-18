import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from codebase_investigator.agent import AgentResult, AgentStep
from codebase_investigator.workflow import InvestigationReport

MAX_TRACE_TEXT_CHARS = 2000


def _clip(text: str, limit: int = MAX_TRACE_TEXT_CHARS) -> str:
    if len(text) <= limit:
        return text
    marker = "...[truncated]"
    if limit <= len(marker):
        return text[:limit]
    return text[: limit - len(marker)] + marker


def _clip_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
    clipped: dict[str, Any] = {}
    for key, value in arguments.items():
        if isinstance(value, str):
            clipped[key] = _clip(value)
        else:
            clipped[key] = _clip(json.dumps(value, ensure_ascii=False), 500)
    return clipped


def _trace_step(step: AgentStep) -> dict[str, Any]:
    return {
        "step": step.step,
        "content": _clip(step.content),
        "tool_calls": [
            {"name": call.name, "arguments": _clip_arguments(call.arguments)}
            for call in step.tool_calls
        ],
        "tool_results": [
            _clip(json.dumps(result, ensure_ascii=False)) for result in step.tool_results
        ],
        "prompt_tokens": step.prompt_tokens,
        "completion_tokens": step.completion_tokens,
        "total_tokens": step.total_tokens,
        "duration_ms": round(step.duration_ms, 2),
    }


def build_trace_record(
    result: AgentResult,
    *,
    mode: str,
    question: str,
    failure_log: str | None = None,
    report: InvestigationReport | None = None,
    report_error: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build one JSON-serializable trace record for an agent run."""
    if mode not in {"ask", "investigate_failure"}:
        raise ValueError("mode must be 'ask' or 'investigate_failure'")
    record: dict[str, Any] = {
        "run_id": uuid4().hex,
        "timestamp": datetime.now(UTC).isoformat(),
        "mode": mode,
        "question": _clip(question),
        "failure_log": _clip(failure_log) if failure_log is not None else None,
        "status": result.status,
        "error": result.error,
        "answer": _clip(result.answer),
        "steps": [_trace_step(step) for step in result.steps],
        "totals": {
            "steps": len(result.steps),
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "total_tokens": result.total_tokens,
            "duration_ms": round(result.duration_ms, 2),
        },
    }
    if mode == "investigate_failure":
        record["report"] = {
            "parsed": report is not None,
            "report_error": _clip(report_error) if report_error else None,
            "insufficient_evidence": report.insufficient_evidence if report else None,
            "warnings": list(report.warnings) if report else [],
            "evidence_count": len(report.evidence) if report else 0,
            "cause_count": len(report.possible_causes) if report else 0,
            "fix_proposal_present": bool(report and report.fix_proposal),
        }
    if metadata:
        record["metadata"] = {
            str(key): _clip(value) if isinstance(value, str) else value
            for key, value in metadata.items()
        }
    return record


def write_trace_line(trace_file: str | Path, record: Mapping[str, Any]) -> None:
    """Append one run record as a JSON line, creating parent directories."""
    path = Path(trace_file)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(dict(record), ensure_ascii=False)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
    except (OSError, TypeError) as exc:
        raise ValueError(f"could not write trace {path}: {exc}") from exc
