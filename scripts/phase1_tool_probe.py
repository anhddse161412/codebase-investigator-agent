"""Phase 1 capability probe: does the local model emit a native tool call?

This only checks the model's raw protocol behavior. It does NOT execute any tool and is not the
agent loop; the safe read_file tool and loop arrive in Phase 2.

Run (requires a live Ollama server):
    uv run python scripts/phase1_tool_probe.py
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from codebase_investigator.config import load_config
from codebase_investigator.llm_client import ChatResponse, LLMClientError, OllamaClient

READ_FILE_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": (
            "Read a UTF-8 text file inside sample_repo and return its contents. "
            "Paths are relative to sample_repo/."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Relative path inside sample_repo, e.g. 'orders/money.py'.",
                }
            },
            "required": ["path"],
        },
    },
}
SYSTEM_PROMPT = (
    "You are a codebase investigator. Use the provided tools to inspect files before answering. "
    "Never guess file contents."
)
USER_PROMPT = (
    "Investigate what `orders/money.py` does. Start by calling the read_file tool with "
    "path 'orders/money.py'. Do not answer before using the tool."
)
DETERMINISTIC_OPTIONS = {"temperature": 0, "seed": 42}


class ToolProbeClient(Protocol):
    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        options: Mapping[str, Any] | None = None,
    ) -> ChatResponse: ...


def run_tool_probe(client: ToolProbeClient) -> dict[str, Any]:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": USER_PROMPT},
    ]
    response = client.chat(messages, tools=[READ_FILE_TOOL], options=DETERMINISTIC_OPTIONS)
    return {
        "model": response.model,
        "tool_call_count": len(response.tool_calls),
        "tool_calls": [
            {"name": call.name, "arguments": call.arguments} for call in response.tool_calls
        ],
        "content": response.content,
        "prompt_tokens": response.prompt_tokens,
        "completion_tokens": response.completion_tokens,
        "total_tokens": response.total_tokens,
        "duration_ms": response.duration_ms,
    }


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"Model: {report['model']}",
        f"Tool calls emitted: {report['tool_call_count']}",
        f"Tool calls: {json.dumps(report['tool_calls'], ensure_ascii=False)}",
        f"Content: {report['content'] or '(empty)'}",
        (
            f"Tokens: prompt={report['prompt_tokens']} completion={report['completion_tokens']} "
            f"total={report['total_tokens']} | duration_ms={report['duration_ms']:.2f}"
        ),
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional path for the JSON report")
    args = parser.parse_args(argv)

    try:
        client = OllamaClient(load_config())
        report = run_tool_probe(client)
    except (LLMClientError, ValueError) as exc:
        print(f"Phase 1 tool probe failed: {exc}", file=sys.stderr)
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
