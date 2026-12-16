# Codebase Investigator Agent

A safety-constrained, read-only codebase investigation agent: it uses LLM tool calling to read code,
search a repository, run targeted tests, explain failures with evidence, and propose fixes without
modifying the repository.

**Status:** Phase 0 complete — controlled test world (`sample_repo/` with 5 seeded bugs and a known
answer key). The agent core is built in the next phases.

## Quickstart

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), and Ollama (needed from Phase 1;
Phase 0 tests run offline).

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The root project suite runs offline and never calls an LLM.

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

- `sample_repo/` — investigation target: order-management modules and behavior tests.
- `tests/` — offline project tests, including fixture integrity checks.
- `docs/bug_catalog.md` — ground truth for the seeded bugs (not reachable by agent tools).
- `docs/notes/` — phase-by-phase learning notes (first principles + systems thinking).
- `src/codebase_investigator/`, `eval/` — introduced in later phases.
- `.env.example` — local Ollama configuration template; copy to `.env` (ignored by Git).

## Environment

Baseline local model: `qwen2.5:3b` through Ollama. Configuration variables are `OLLAMA_HOST` and
`OLLAMA_MODEL`. No API key is required for local Ollama.
