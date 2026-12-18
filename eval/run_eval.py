"""Run offline-graded live evaluation against sample_repo using Ollama."""

import argparse
import json
from pathlib import Path

from codebase_investigator.agent import DEFAULT_OPTIONS
from codebase_investigator.config import load_config
from codebase_investigator.evaluation import (
    EXPERIMENTS,
    format_eval_summary,
    load_cases,
    run_eval,
)
from codebase_investigator.llm_client import OllamaClient


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", default="eval/cases.jsonl", help="JSONL case file")
    parser.add_argument(
        "--experiment",
        choices=EXPERIMENTS,
        default="baseline",
        help="Single experimental condition to run",
    )
    parser.add_argument("--max-steps", type=int, default=8)
    parser.add_argument(
        "--results-file",
        default=None,
        help="Append per-case JSONL results here (default: eval/results/<experiment>.jsonl)",
    )
    parser.add_argument(
        "--summary-file",
        default=None,
        help="Write summary JSON here (default: eval/results/<experiment>.summary.json)",
    )
    parser.add_argument(
        "--trace-file",
        default=None,
        help="Append JSONL trace records here (default: traces/eval-<experiment>.jsonl)",
    )
    parser.add_argument("--no-trace", action="store_true", help="Do not write trace records")
    args = parser.parse_args(argv)

    config = load_config()
    cases = load_cases(args.cases)
    results_file = Path(args.results_file or f"eval/results/{args.experiment}.jsonl")
    summary_file = Path(args.summary_file or f"eval/results/{args.experiment}.summary.json")
    trace_file = (
        None if args.no_trace else args.trace_file or f"traces/eval-{args.experiment}.jsonl"
    )

    client = OllamaClient(config)
    summary = run_eval(
        cases,
        client,
        experiment=args.experiment,
        root=Path("sample_repo"),
        max_steps=args.max_steps,
        trace_file=trace_file,
        results_file=results_file,
    )
    summary_file.parent.mkdir(parents=True, exist_ok=True)
    summary_file.write_text(
        json.dumps(
            {
                "experiment": summary.experiment,
                "model": config.model,
                "options": dict(DEFAULT_OPTIONS),
                "max_steps": args.max_steps,
                "cases_file": str(args.cases),
                "metrics": summary.metrics,
                "verdicts": [
                    {
                        "case_id": verdict.case_id,
                        "status": verdict.status,
                        "passed": verdict.passed,
                        "grounded": verdict.grounded,
                        "root_line_cited": verdict.root_line_cited,
                        "reasons": list(verdict.reasons),
                    }
                    for verdict in summary.verdicts
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(format_eval_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
