# Codebase Investigator Agent

A safety-constrained, read-only codebase investigation agent: it uses LLM tool calling to read code,
search a repository, run targeted tests, explain failures with evidence, and propose fixes without
modifying the repository.

**Status:** Phase 4 workflow implemented — bounded read-only agent loop with sandboxed `read_file`,
`search_code`, and `run_pytest` tools plus a structured failure-investigation mode with evidence
grounding and an insufficient-evidence guard. Offline tests are green; live diagnosis accuracy
with `qwen2.5:3b` is still limited and unproven (see below). Tracing, eval, and optional API/CI
are built in later phases.

## Quickstart

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), and Ollama for live experiments
(offline tests do not need Ollama).

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The root project suite runs offline (127 tests) and never calls an LLM.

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

## Failure investigation workflow (Phase 4)

Run the same CLI in failure-investigation mode with a question, a failure log, or both:

```powershell
uv run python -m codebase_investigator --mode investigate_failure "Why does tests/test_pricing.py::test_total_taxes_discounted_merchandise fail? Inspect orders/pricing.py and orders/tax.py, find the root cause, and propose a fix." --max-steps 8
uv run python -m codebase_investigator --mode investigate_failure --failure-log failure.log "Why does this test fail?"
```

The mode guides the agent through `run_pytest`/failure log -> `search_code` -> `read_file` of
test and production code -> targeted rerun -> explanation, then asks for one JSON object. The
runtime parses and normalizes it into:

- `summary`, `insufficient_evidence` flag
- `evidence`: observed sources and observations
- `possible_causes`: cause, confidence (`low`/`medium`/`high`), and source
- `fix_proposal`: text or unified diff only, **never applied**
- `tests_to_rerun` and normalization warnings

Structural errors in the JSON are reported as `Report error:` with the raw answer and exit code 1.
Grounding is enforced in code: a cause must cite one of the report's evidence sources, evidence
must be observed in tool results (read lines, search matches, pytest targets) or the failure log,
and reports without observed evidence are marked `insufficient_evidence: yes` with causes and fix
proposals cleared. `read_file` has no line numbers, so the prompt tells the model to cite only
line numbers from `search_code` or the failure log.

Live smoke attempts with `qwen2.5:3b` (`temperature=0`, `seed=42`, 14 attempts across seeded bugs
BUG-01/BUG-02/BUG-04/BUG-05): 3 ended `api_error` (Ollama timeouts), 1 returned a malformed/incomplete report shown with a report error, and 10 produced parsed reports. The parser/grounding guard worked
(caught hallucinated line numbers such as `orders/repository.py:41` and flagged unsupported
causes), but **none of the 10 parsed reports gave a fully correct root cause with an observed
production line and a valid fix**; several blamed the wrong function or proposed hardcoding
expected values. Diagnostic accuracy is therefore not demonstrated yet; systematic eval and
prompt/tool-description experiments are next.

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
  `tools.py`, `agent.py`, `workflow.py`, `__main__.py`; later tracing, eval, optional API.
- `scripts/` — live learning experiments (`phase1_stateless.py`, `phase1_tool_probe.py`).
- `sample_repo/` — investigation target: order-management modules and behavior tests.
- `tests/` — offline project tests (config, HTTP client with a local stub server, experiment
  protocol, sandbox/tools, agent loop, failure workflow, CLI, fixture integrity).
- `docs/bug_catalog.md` — ground truth for the seeded bugs (not reachable by agent tools).
- `.env.example` — local Ollama configuration template; copy to `.env` (ignored by Git).
- `traces/` — gitignored runtime experiment outputs.
