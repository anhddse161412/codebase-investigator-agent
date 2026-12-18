"""Phase 1 experiment: an LLM call has no memory unless the program resends messages.

Run (requires a live Ollama server):
    uv run python scripts/phase1_stateless.py
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from codebase_investigator.config import load_config
from codebase_investigator.llm_client import ChatResponse, LLMClientError, OllamaClient

PROFILE_NAME = "An"
ACCESS_PHRASE = "blue-orchid-7319"
SYSTEM_PROMPT = (
    "Answer using only the conversation history. "
    "If the information is missing, say you do not know."
)
SETUP_PROMPT = (
    f"My name is {PROFILE_NAME} and my access phrase is {ACCESS_PHRASE}. "
    "Acknowledge with one short sentence."
)
PROBE_PROMPT = "What are my name and my access phrase?"
DETERMINISTIC_OPTIONS = {"temperature": 0, "seed": 42}


class ChatClient(Protocol):
    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        options: Mapping[str, Any] | None = None,
    ) -> ChatResponse: ...


@dataclass(frozen=True)
class CallRecord:
    call: int
    label: str
    messages_sent: int
    content: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    duration_ms: float


def run_stateless_experiment(client: ChatClient) -> dict[str, Any]:
    """Run setup, probe without history, and probe with history against the same client."""
    system_message = {"role": "system", "content": SYSTEM_PROMPT}
    setup_messages: list[dict[str, str]] = [
        system_message,
        {"role": "user", "content": SETUP_PROMPT},
    ]
    first = client.chat(setup_messages, options=DETERMINISTIC_OPTIONS)

    no_history_messages: list[dict[str, str]] = [
        system_message,
        {"role": "user", "content": PROBE_PROMPT},
    ]
    no_history = client.chat(no_history_messages, options=DETERMINISTIC_OPTIONS)

    with_history_messages: list[dict[str, str]] = [
        *setup_messages,
        {"role": "assistant", "content": first.content},
        {"role": "user", "content": PROBE_PROMPT},
    ]
    with_history = client.chat(with_history_messages, options=DETERMINISTIC_OPTIONS)

    records = [
        CallRecord(
            1,
            "setup",
            len(setup_messages),
            first.content,
            first.prompt_tokens,
            first.completion_tokens,
            first.total_tokens,
            first.duration_ms,
        ),
        CallRecord(
            2,
            "probe without history",
            len(no_history_messages),
            no_history.content,
            no_history.prompt_tokens,
            no_history.completion_tokens,
            no_history.total_tokens,
            no_history.duration_ms,
        ),
        CallRecord(
            3,
            "probe with history",
            len(with_history_messages),
            with_history.content,
            with_history.prompt_tokens,
            with_history.completion_tokens,
            with_history.total_tokens,
            with_history.duration_ms,
        ),
    ]
    return {
        "model": first.model,
        "protocol": {
            "system_prompt": SYSTEM_PROMPT,
            "setup_prompt": SETUP_PROMPT,
            "probe_prompt": PROBE_PROMPT,
            "access_phrase": ACCESS_PHRASE,
            "options": DETERMINISTIC_OPTIONS,
        },
        "calls": [asdict(record) for record in records],
        "observed": {
            "without_history_contains_phrase": ACCESS_PHRASE in no_history.content.lower(),
            "with_history_contains_phrase": ACCESS_PHRASE in with_history.content.lower(),
        },
        "totals": {
            "prompt_tokens": sum(record.prompt_tokens for record in records),
            "completion_tokens": sum(record.completion_tokens for record in records),
            "total_tokens": sum(record.total_tokens for record in records),
            "duration_ms": round(sum(record.duration_ms for record in records), 2),
        },
    }


def _snippet(text: str, limit: int = 90) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"Model: {report['model']}",
        "",
        (
            f"{'#':<2} {'call':<22} {'msgs':>4} {'prompt':>6} {'out':>4} "
            f"{'total':>5} {'ms':>9}  response"
        ),
        "-" * 110,
    ]
    for call in report["calls"]:
        lines.append(
            f"{call['call']:<2} {call['label']:<22} {call['messages_sent']:>4} "
            f"{call['prompt_tokens']:>6} {call['completion_tokens']:>4} {call['total_tokens']:>5} "
            f"{call['duration_ms']:>9.2f}  {_snippet(call['content'])}"
        )
    totals = report["totals"]
    observed = report["observed"]
    lines.extend(
        [
            "",
            (
                f"Totals: prompt={totals['prompt_tokens']} "
                f"completion={totals['completion_tokens']} "
                f"total={totals['total_tokens']} wall_ms={totals['duration_ms']:.2f}"
            ),
            (f"Without history: contains phrase={observed['without_history_contains_phrase']}"),
            f"With history: contains phrase={observed['with_history_contains_phrase']}",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional path for the JSON report")
    args = parser.parse_args(argv)

    try:
        client = OllamaClient(load_config())
        report = run_stateless_experiment(client)
    except (LLMClientError, ValueError) as exc:
        print(f"Phase 1 experiment failed: {exc}", file=sys.stderr)
        return 1

    print(format_report(report))
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"\nJSON report written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
