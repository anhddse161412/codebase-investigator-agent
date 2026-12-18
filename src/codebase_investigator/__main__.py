import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from codebase_investigator.agent import DEFAULT_MAX_STEPS, AgentResult, run_agent
from codebase_investigator.config import load_config
from codebase_investigator.llm_client import LLMClientError, OllamaClient
from codebase_investigator.tools import build_registry

DEFAULT_SAMPLE_REPO = Path("sample_repo")


def format_result(result: AgentResult) -> str:
    tool_names = [call.name for step in result.steps for call in step.tool_calls]
    tools = ", ".join(tool_names) if tool_names else "(none)"
    line = (
        f"status={result.status} steps={len(result.steps)} tools={tools} "
        f"prompt_tokens={result.prompt_tokens} completion_tokens={result.completion_tokens} "
        f"total_tokens={result.total_tokens} duration_ms={result.duration_ms:.2f}"
    )
    parts = [result.answer] if result.answer else []
    if result.error:
        parts.append(f"Error: {result.error}")
    parts.append(line)
    return "\n".join(parts)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="codebase-investigator",
        description="Ask the read-only codebase investigator about sample_repo.",
    )
    parser.add_argument("question", help="Question about the codebase")
    parser.add_argument(
        "--max-steps",
        type=int,
        default=DEFAULT_MAX_STEPS,
        help=f"Maximum LLM steps before stopping (default: {DEFAULT_MAX_STEPS})",
    )
    args = parser.parse_args(argv)

    try:
        client = OllamaClient(load_config())
        registry = build_registry(DEFAULT_SAMPLE_REPO)
        result = run_agent(client, args.question, registry, max_steps=args.max_steps)
    except (LLMClientError, ValueError) as exc:
        print(f"Agent failed: {exc}", file=sys.stderr)
        return 1

    print(format_result(result))
    return 0 if result.status == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())
