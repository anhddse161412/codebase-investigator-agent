# Codebase Investigator Agent

A safety-constrained, read-only codebase investigation agent: it uses LLM tool calling to read code,
search a repository, run targeted tests, explain failures with evidence, and propose fixes without
modifying the repository.

**Status:** Phase 3 complete — bounded, read-only agent loop with sandboxed `read_file`,
`search_code`, and `run_pytest` tools, plus the Phase 1 stateless/tool-call experiments. Tracing,
eval, and optional API/CI are built in later phases.

## Quickstart

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), and Ollama for live experiments
(offline tests do not need Ollama).

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The root project suite runs offline (82 tests) and never calls an LLM.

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
  **not** execute tools; safe execution lives in the Phase 2+ agent loop.

Measured on `qwen2.5:3b` (Ollama, `temperature=0`, `seed=42`, n=1): the stateless probe without
history did not know the access phrase, while the probe with history did (prompt tokens 41 vs 80).
The tool-call probe emitted one valid native `read_file` call. Reliability is not yet established
from a single run.

## Run the agent (Phase 3)

Requires Ollama and the baseline model `qwen2.5:3b`; run from the project root.

```powershell
uv run python -m codebase_investigator "Run tests/test_tax.py with run_pytest, then read orders/tax.py and explain whether those tests pass and what the module does." --max-steps 6
```

The loop exposes three read-only tool schemas, routes every call through `ToolRegistry` and
`PathSandbox` rooted at `sample_repo/`, feeds structured JSON results back (failures are
`{"ok": false, "error": "..."}` data, not crashes), and ends with one of `done`, `step_limit`,
`tool_error`, or `api_error`. Path validation rejects absolute paths and `..` and resolves
symlinks/junctions before checking the root.

- `read_file(path)` reads UTF-8 text, truncated to 4000 characters.
- `search_code(pattern)` does case-insensitive plain-text search over text files in the sandbox,
  skips cache/VCS directories, binary files, and files over 200 KB, caps patterns at 200
  characters, previews at 200 characters, and returns at most 20 matches with line numbers.
- `run_pytest(target=None)` runs only targets inside `sample_repo/tests/` (file, directory, or
  node id) via `sys.executable -m pytest`, `shell=False`, `cwd=sample_repo/`, a 30 s timeout,
  `-p no:cacheprovider`, `PYTHONDONTWRITEBYTECODE=1`, and strips `PYTEST_ADDOPTS` /
  `PYTEST_CURRENT_TEST`. Failing tests are valid observations (`ok: true`, `exit_code: 1`);
  timeout, spawn errors, and invalid targets are structured errors. Output is truncated to 4000
  characters.

Live smoke runs (n=3, same question, `qwen2.5:3b`, `temperature=0`, `seed=42`) all ended `done`
and correctly read `orders/tax.py`; two correctly reported that `tests/test_tax.py` passes, while
one ran the whole suite (`run_pytest` without `target`) and misattributed unrelated failures to
`test_tax.py`. Tokens (prompt/completion/total) and duration: run 1 = 2589/221/2810, 31.5 s
(2 steps, 3 tool calls); run 2 = 2504/559/3063, 41.4 s (2 steps, 2 tool calls); run 3 =
2633/205/2838, 22.9 s (2 steps, 3 tool calls). Even at `temperature=0` with a fixed seed the
3B model was not deterministic, so this is not reliability evidence.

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
  `tools.py`, `agent.py`, `__main__.py`; later tracing, eval, optional API.
- `scripts/` — live learning experiments (`phase1_stateless.py`, `phase1_tool_probe.py`).
- `sample_repo/` — investigation target: order-management modules and behavior tests.
- `tests/` — offline project tests (config, HTTP client with a local stub server, experiment
  protocol, sandbox/tools, agent loop, CLI, fixture integrity).
- `docs/bug_catalog.md` — ground truth for the seeded bugs (not reachable by agent tools).
- `.env.example` — local Ollama configuration template; copy to `.env` (ignored by Git).
- `traces/` — gitignored runtime experiment outputs.
