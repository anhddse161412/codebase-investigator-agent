# Codebase Investigator Agent

A safety-constrained, read-only codebase investigation agent: it uses LLM tool calling to read code,
search a repository, run targeted tests, explain failures with evidence, and propose fixes without
modifying the repository.

**Status:** Phase 2 complete — bounded, read-only agent loop with a sandboxed `read_file` tool,
plus the Phase 1 stateless/tool-call experiments. Search, targeted pytest, tracing, and eval are
built in later phases.

## Quickstart

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), and Ollama for live experiments
(offline tests do not need Ollama).

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The root project suite runs offline (54 tests) and never calls an LLM.

## Phase 1 live experiments

Requires Ollama and the baseline model `qwen2.5:3b` (`ollama list`). Optional local config:
copy `.env.example` to `.env` (`OLLAMA_HOST`, `OLLAMA_MODEL`, `OLLAMA_TIMEOUT_SECONDS`).

```powershell
uv run python scripts/phase1_stateless.py
uv run python scripts/phase1_tool_probe.py
```

- `phase1_stateless.py` calls the same client three times: setup, probe without history, probe with
  history. It prints tokens/time and demonstrates that "memory" comes from resending `messages`.
- `phase1_tool_probe.py` checks whether the model emits a native `read_file` tool call. It does
  **not** execute tools; safe execution lives in the Phase 2 agent loop.

Measured on `qwen2.5:3b` (Ollama, `temperature=0`, `seed=42`, n=1): the stateless probe without
history did not know the access phrase, while the probe with history did (prompt tokens 41 vs 80).
The tool-call probe emitted one valid native `read_file` call. Reliability is not yet established
from a single run.

## Run the agent (Phase 2)

Requires Ollama and the baseline model `qwen2.5:3b`; run from the project root.

```powershell
uv run python -m codebase_investigator "What does orders/money.py do? Read the file first and explain its purpose." --max-steps 6
```

The loop sends `read_file` as the only tool schema, executes only registered tools inside the
`sample_repo/` sandbox, feeds structured JSON results back (tool failures are
`{"ok": false, "error": "..."}` data, not crashes), and ends with one of `done`, `step_limit`,
`tool_error`, or `api_error`. Path validation rejects absolute paths and `..`, resolves
symlinks/junctions before checking the root, and truncates file content to 4000 characters.

Live smoke run (n=1, `qwen2.5:3b`, `temperature=0`, `seed=42`): the agent made 2 steps, called
`read_file`, and correctly explained `orders/money.py` (prompt tokens 652, completion tokens 196,
total 848, 16.1 s). Reliability is not yet established from a single run.

## Sample repository

`sample_repo/` is a small bookstore order-management app with **5 intentionally seeded bugs**.
After seeding, its suite has 35 passing and 9 failing tests. Do not fix the fixture while developing
the agent core.

```powershell
uv run pytest -c sample_repo/pytest.ini sample_repo/tests
```

The known causes and fix directions are in [`docs/bug_catalog.md`](docs/bug_catalog.md), which sits
outside `sample_repo/` and outside the product's tool sandbox. The root test suite verifies that the
seeded failure set still matches the catalog.

## Layout

- `src/codebase_investigator/` — installable package: `config.py`, `llm_client.py`, `safety.py`,
  `tools.py`, `agent.py`, `__main__.py`; later search/pytest tools, tracing, eval, optional API.
- `scripts/` — live learning experiments (`phase1_stateless.py`, `phase1_tool_probe.py`).
- `sample_repo/` — investigation target: order-management modules and behavior tests.
- `tests/` — offline project tests (config, HTTP client with a local stub server, experiment
  protocol, sandbox/tools, agent loop, CLI, fixture integrity).
- `docs/bug_catalog.md` — ground truth for the seeded bugs (not reachable by agent tools).
- `.env.example` — local Ollama configuration template; copy to `.env` (ignored by Git).
- `traces/` — gitignored runtime experiment outputs.
