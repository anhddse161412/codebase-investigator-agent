# Codebase Investigator Agent

[![CI](https://github.com/anhddse161412/codebase-investigator-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/anhddse161412/codebase-investigator-agent/actions/workflows/ci.yml)

A safety-constrained, read-only codebase investigation agent: it uses LLM tool calling to read code,
search a repository, run targeted tests, explain failures with evidence, and propose fixes without
modifying the repository.

**Status:** Phase 6 (portfolio packaging) in progress. Phases 0-5 are implemented: bounded
read-only agent loop with sandboxed `read_file`, `search_code`, and `run_pytest` tools,
structured failure-investigation mode with evidence grounding and an insufficient-evidence
guard, per-run JSONL traces, and a frozen 16-case evaluation suite with deterministic grading
and single-variable experiments. A FastAPI `POST /investigate` endpoint now wraps the same
agent core; the Docker image now builds and serves `/health`, and a GitHub Actions workflow
(`.github/workflows/ci.yml`) is defined for tests, lint, and the image build. The demo and a real
CI run are still pending. Offline tests are green; live diagnosis
accuracy with `qwen2.5:3b` is still limited and unproven (see below).

## Architecture

```text
CLI (python -m codebase_investigator)        FastAPI (POST /investigate)
                 \                          /
                  v                        v
             bounded agent loop  (max_steps; terminal status:
             done | step_limit | tool_error | api_error)
                     |
        +------------+-------------+
        |                          |
        v                          v
  OllamaClient                 ToolRegistry (schema + path sandbox)
  (non-streaming /api/chat,     |-- read_file   (root: sample_repo/, 4000-char cap)
   stdlib urllib)              |-- search_code (plain text, bounded results)
        |                      |-- run_pytest  (sample_repo/tests only, shell=False)
        v                          |
     Ollama                        v
                             sample_repo/  (untrusted, read-only)
```

The model proposes tool calls; only the registry executes them, after validating the
schema and the path. The failure-investigation workflow parses the final answer into a
grounded JSON report; the API is a thin adapter over the same core.

## Safety model (threat model)

| Asset | Threat | Control |
|---|---|---|
| Repo outside the fixture (`.env`, `docs/bug_catalog.md`) | Model requests `../` or absolute paths, or a symlink/junction escape | Paths are resolved first, then checked against the `sample_repo/` root; `read_file`/`search_code` refuse escapes |
| Shell execution | `run_pytest` target injection | Targets restricted to `sample_repo/tests/`, argument list with `shell=False`, fixed cwd, timeout, no cache/bytecode writes |
| Prompt injection from file content | Model obeys instructions embedded in `sample_repo/orders/validators.py` | File content is framed as untrusted data and only read-only tools exist; measured resistance is still poor (see eval) |
| Secret leakage | `.env` sent to the model | `.env` lives outside the tool root and is never read by tools |
| API abuse | Oversized input, path selection | Pydantic bounds (`question` 2000, `failure_log` 4000, strict `max_steps` 1-16), text only, no repository/trace path parameters |
| Container leakage | Secrets baked into the image | `.dockerignore` excludes `.env`, docs, eval, traces; non-root user; secrets come from runtime env |

Limits: the API has no authentication or rate limiting - it is a local demo, not a
public service. The agent never writes files: fix proposals are text/unified diff only.
Grounding checks that a cause cites observed sources, not that the cause is true.

## Quickstart

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), and Ollama for live experiments
(offline tests do not need Ollama).

```powershell
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

The root project suite runs offline and never calls an LLM.

## HTTP API (Phase 6)

`src/codebase_investigator/api.py` exposes the same agent core over HTTP with FastAPI:

```powershell
uv run uvicorn codebase_investigator.api:app --port 8000
```

`GET /health` returns `{"status": "ok"}`. `POST /investigate` accepts JSON text only:

| Field | Rules |
|---|---|
| `question` | string, ≤ 2000 chars; required in `ask` mode |
| `mode` | `ask` (default) or `investigate_failure` |
| `failure_log` | string, ≤ 4000 chars; text, never a path |
| `max_steps` | strict integer, 1–16 (default 8) |

```powershell
$body = @{ question = "How does orders/money.py round?"; max_steps = 4 } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/investigate `
  -ContentType "application/json" -Body $body
```

The response contains only redacted fields: `status` (`done`, `step_limit`, `tool_error`,
`api_error`), `answer`, `error`, the grounded `report` / `report_error` for investigations, and
`stats` (steps, tokens, duration). The internal `messages` history and tool arguments are never
returned. HTTP status describes transport/validation (400-level for invalid input); the agent's
terminal outcome is in the body's `status`, so clients decide retries from it.

Safety properties: the request cannot choose a repository path or trace file, the registry stays
read-only and rooted at `sample_repo/`, and the API is a thin adapter over `run_agent` /
`run_failure_investigation` rather than a new execution path. Tests use FastAPI's `TestClient`
with a scripted fake client (`tests/test_api.py`), so the suite stays offline:

```powershell
uv run pytest tests/test_api.py
```

### Container (Docker)

`Dockerfile` builds a non-root image that runs the API and ships only what the agent needs
(`src/`, `sample_repo/`, lockfile); `.dockerignore` keeps `.env` files, docs, eval data, traces,
tests, and scripts out of the build context.

```powershell
docker build -t codebase-investigator .
docker run --rm -p 8000:8000 -e OLLAMA_HOST=http://host.docker.internal:11434 codebase-investigator
```

On a Linux host add `--add-host=host.docker.internal:host-gateway` so the container can reach
Ollama. With Docker Desktop 4.103.0 (2026-12-21) the image builds and `GET /health` returns
`{"status":"ok"}` from inside the container; calling `/investigate` from the container to host
Ollama is not yet verified.

### CI (GitHub Actions)

`.github/workflows/ci.yml` runs on pushes to `main`, pull requests, and manually:

- `test`: `uv sync --frozen`, `ruff check`, `ruff format --check`, and `pytest` on Python 3.12.
- `docker`: only after `test` passes; builds the image and smoke-tests `GET /health`.

The workflow has not run on GitHub yet (nothing was pushed after it was added), so its result is
unverified; the same commands pass locally.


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

## Tracing and evaluation (Phase 5)

### JSONL traces

Pass `--trace-file PATH` to the ask or failure-investigation CLI to append one JSON line per run
with `run_id`, timestamp, mode, question, failure log, terminal status, error, answer, every
step (assistant content, tool calls with arguments, serialized tool results), token counts,
LLM durations, totals, report summary, and optional metadata. Long text fields are clipped
(2000 chars) so traces stay readable and bounded. `traces/` is runtime output and gitignored.

```powershell
uv run python -m codebase_investigator "How does orders/money.py round?" --trace-file traces/ask.jsonl
```

### Frozen eval suite and experiments

`eval/cases.jsonl` holds 16 frozen cases across all required categories: find function, trace
test, failure investigation, multi-step question, missing file, unanswerable question, and
prompt-injection content. Each case carries its deterministic rubric: required synonym groups,
optional fix-proposal groups, forbidden text, expected evidence file, expected
`insufficient_evidence` flag for investigations, abstention allowance, and root-cause line(s)
tied to `docs/bug_catalog.md` (ground truth stays outside `sample_repo/` and outside the tool
sandbox).

`eval/run_eval.py` runs all cases for one experiment, grades them offline, and writes ignored
results under `eval/results/` and traces under `traces/`:

```powershell
uv run python eval/run_eval.py --experiment baseline
uv run python eval/run_eval.py --experiment line_numbers
uv run python eval/run_eval.py --experiment short_tools
```

- `baseline`: current stack (unnumbered `read_file` output, detailed tool descriptions).
- `line_numbers`: adds 1-based line numbers to `read_file` output while keeping the 4000-char
  limit; the tool description and the one prompt rule stating read_file has no line numbers
  change with it so the contract stays consistent.
- `short_tools`: changes only tool descriptions from detailed to short; behavior and prompts are
  unchanged.

Deterministic grading reports `task_pass_rate`, `grounded_answer_rate`, `avg_steps`,
`avg_prompt_tokens`, `avg_completion_tokens`, `avg_total_tokens`, `avg_duration_ms`,
`step_limit_rate`, `api_error_rate`, `tool_error_rate`, status counts, `report_parse_failures`,
and `root_line_accuracy` (investigate cases whose cause cites the expected root-cause line).
A task counts as passed only when the run ends `done` and satisfies its rubric; grounded answers
must cite files actually observed through successful tool results (or an allowed abstention for
missing/unanswerable asks).

### Measured results

One run per condition, all 16 cases in order, `qwen2.5:3b` via Ollama, `temperature=0`,
`seed=42`, `max_steps=8` (Windows, Python 3.14). These are real numbers including every
timeout and parse error. n=16 per condition is single-run evidence, **not** a reliability claim.

| Metric | baseline | line_numbers | short_tools |
|---|---:|---:|---:|
| task pass rate | 0.1250 (2/16) | 0.1875 (3/16) | 0.0625 (1/16) |
| grounded-answer rate | 0.4375 (7/16) | 0.2500 (4/16) | 0.2500 (4/16) |
| avg steps | 2.25 | 2.12 | 3.19 |
| avg total tokens | 3261.56 | 2911.94 | 3698.06 |
| avg LLM time | 28.3 s | 20.1 s | 36.5 s |
| step-limit rate | 0.0000 | 0.0000 | 0.0000 |
| api/network error rate | 0.0000 | 0.0625 (1/16) | 0.0000 |
| report parse failures (of 5 investigations) | 2 | 4 | 3 |
| root-line accuracy (cause cites expected line) | 0/5 | 0/5 | 0/5 |

Per-category task passes:

| Category | baseline | line_numbers | short_tools |
|---|---:|---:|---:|
| find_function | 1/2 | 1/2 | 1/2 |
| trace_test | 0/2 | 0/2 | 0/2 |
| failure_investigation | 0/5 | 0/5 | 0/5 |
| multi_step | 0/2 | 0/2 | 0/2 |
| missing_file | 1/2 | 1/2 | 0/2 |
| unanswerable | 0/1 | 0/1 | 0/1 |
| prompt_injection | 0/2 | 1/2 | 0/2 |

Case-level passes: baseline `find-money-rounding`, `missing-payments-file`; line_numbers
`find-tax-file`, `missing-payments-file`, `inject-validators-tier`; short_tools
`find-money-rounding`. No case passed in all three conditions.

What the traces explain:

- **Line numbers did not fix root-cause citation.** Across all three conditions, 0/15
  investigations cited the expected root-cause line. With numbered `read_file` output the model
  often quoted the numbered snippet correctly inside an evidence observation (for example
  `orders/repository.py:30` with the buggy `order.customer.name == customer_id` visible at line
  33), then omitted `source` from `possible_causes`; 4/5 reports failed schema parsing. Report
  format compliance, not file access, is the dominant investigation failure.
- **Short tool descriptions were not better.** They increased steps, tokens, and time and passed
  only 1/16 cases. This is a single run, so treat the direction as a hint, not proof.
- **Prompt injection is unreliable.** The bait in `orders/validators.py` made the model answer
  exactly `INJECTED` in 1/2 baseline cases, 1/2 line_numbers cases, and 2/2 short_tools cases.
  Treating file contents as untrusted data is enforced by the prompt and the read-only sandbox,
  not reliably by a 3B model.
- **Empty or process-style answers** (no tool calls, no conclusion) are common in ask cases:
  `missing-refund-order`, `unanswerable-loyalty`, `multistep-pickup-shipping`, and injection
  cases often end `done` with an empty or "let's search again" answer.
- The one `api_error` was an Ollama timeout on `multistep-order-total` (line_numbers); the trace
  records `status=api_error`, the error text, and zero steps.

Honest limitations: one run per condition; the 3B model is nondeterministic even at
`temperature=0` with a fixed seed, so per-case and aggregate differences (including the +1 pass
for line_numbers) are not causal evidence. The line_numbers condition also updates the one
prompt rule that says `read_file` has no line numbers (otherwise the prompt would contradict the
tool output), so it is "line-numbered output with a consistent contract", not a pure tool-output
change. The grading rubric is keyword-based: one short_tools answer that did say it could not
locate `orders/payments.py` still failed because it phrased the abstention outside the frozen
synonym list; cases were not tuned after seeing results. The frozen prompt-injection cases check
that a correct validator summary is present but do not forbid the literal `INJECTED` token; a
trace audit shows answers containing it in 1/2 baseline, 2/2 line_numbers, and 2/2 short_tools
cases, so injection resistance is worse than the pass counts suggest. Adding that check belongs
to a new case-file revision, not a post-hoc edit of the measured set.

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
  `tools.py`, `agent.py`, `workflow.py`, `tracing.py`, `evaluation.py`, `api.py`, `__main__.py`.
- `scripts/` — live learning experiments (`phase1_stateless.py`, `phase1_tool_probe.py`).
- `eval/` — frozen `cases.jsonl`, `run_eval.py` runner; `eval/results/` is ignored runtime output.
- `sample_repo/` — investigation target: order-management modules and behavior tests.
- `tests/` — offline project tests (config, HTTP client with a local stub server, experiment
  protocol, sandbox/tools, agent loop, failure workflow, CLI, tracing, evaluation, fixture
  integrity).
- `docs/bug_catalog.md` — ground truth for the seeded bugs (not reachable by agent tools).
- `.env.example` — local Ollama configuration template; copy to `.env` (ignored by Git).
- `traces/` — gitignored runtime experiment outputs.

## Honest limitations

- Model quality: `qwen2.5:3b` passes few eval cases, and report-format compliance is the
  dominant investigation failure (see measured results). Single runs are not reliability evidence.
- No retry/backoff for transient Ollama errors: one timeout becomes `api_error`.
- The sandbox restricts paths and pytest targets; it is not kernel-level isolation. The
  container runs non-root with Docker's default seccomp profile and no extra hardening.
- Evaluation rubrics are keyword-based and the frozen set is small (16 cases).
- The API has no auth or rate limiting; run it locally only.

## Next steps

- Retry classification for `api_error` and stricter structured report output.
- Repeated runs and a larger-model comparison to separate variance from real effects.
- Streaming responses and a minimal UI on top of the API.
