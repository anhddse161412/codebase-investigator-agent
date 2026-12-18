# Codebase Investigator Agent

A safety-constrained, read-only codebase investigation agent: it uses LLM tool calling to read code,
search a repository, run targeted tests, explain failures with evidence, and propose fixes without
modifying the repository.

**Status:** Phase 1 complete — stateless LLM experiment + Ollama client + native tool-call probe.
The agent loop, safe tools, tracing, and eval are built in later phases.

## Quickstart

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), and Ollama for live experiments
(offline tests do not need Ollama).

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The root project suite runs offline (25 tests) and never calls an LLM.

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
  **not** execute tools; safe execution arrives in Phase 2.

Measured on `qwen2.5:3b` (Ollama, `temperature=0`, `seed=42`, n=1): the stateless probe without
history did not know the access phrase, while the probe with history did (prompt tokens 41 vs 80).
The tool-call probe emitted one valid native `read_file` call. Reliability is not yet established
from a single run.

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

- `src/codebase_investigator/` — installable package: `config.py`, `llm_client.py`; later the agent
  loop, safe tools, tracing, CLI/API.
- `scripts/` — live learning experiments (`phase1_stateless.py`, `phase1_tool_probe.py`).
- `sample_repo/` — investigation target: order-management modules and behavior tests.
- `tests/` — offline project tests (config, HTTP client with a local stub server, experiment
  protocol, fixture integrity).
- `docs/bug_catalog.md` — ground truth for the seeded bugs (not reachable by agent tools).
- `.env.example` — local Ollama configuration template; copy to `.env` (ignored by Git).
- `traces/` — gitignored runtime experiment outputs.
