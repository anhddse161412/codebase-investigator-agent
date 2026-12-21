"""HTTP boundary around the read-only codebase investigator agent.

The endpoint is a thin adapter: validate untrusted JSON, run the same agent core used by
the CLI, and serialize only redacted results. It never accepts filesystem paths, never
exposes the internal message history, and never modifies sample_repo.
"""

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from codebase_investigator.agent import (
    DEFAULT_MAX_STEPS,
    AgentChatClient,
    AgentResult,
    run_agent,
)
from codebase_investigator.config import load_config
from codebase_investigator.llm_client import OllamaClient
from codebase_investigator.tools import ToolRegistry, build_registry
from codebase_investigator.workflow import (
    DEFAULT_FAILURE_QUESTION,
    MAX_FAILURE_LOG_CHARS,
    FailureInvestigation,
    InvestigationReport,
    run_failure_investigation,
)

DEFAULT_SAMPLE_REPO = Path("sample_repo")
MAX_QUESTION_CHARS = 2000
MAX_STEPS_LIMIT = 16
InvestigationMode = Literal["ask", "investigate_failure"]


@dataclass(frozen=True)
class AgentDependencies:
    """Collaborators injected into the endpoint so tests can run offline."""

    client: AgentChatClient
    registry: ToolRegistry


def get_dependencies() -> AgentDependencies:
    """Default production dependencies; tests override them with ``dependency_overrides``."""
    return AgentDependencies(
        client=OllamaClient(load_config()),
        registry=build_registry(DEFAULT_SAMPLE_REPO),
    )


class InvestigateRequest(BaseModel):
    """Validated request body: text only, bounded, no paths."""

    question: str | None = Field(default=None, max_length=MAX_QUESTION_CHARS)
    mode: InvestigationMode = "ask"
    failure_log: str | None = Field(default=None, max_length=MAX_FAILURE_LOG_CHARS)
    max_steps: int = Field(default=DEFAULT_MAX_STEPS, ge=1, le=MAX_STEPS_LIMIT, strict=True)

    @field_validator("question", "failure_log")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @model_validator(mode="after")
    def _require_input(self) -> "InvestigateRequest":
        if self.mode == "ask" and self.question is None:
            raise ValueError("question is required in ask mode")
        if (
            self.mode == "investigate_failure"
            and self.question is None
            and self.failure_log is None
        ):
            raise ValueError("question or failure_log is required in investigate_failure mode")
        return self


class RunStats(BaseModel):
    steps: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    duration_ms: float


class InvestigateResponse(BaseModel):
    """Redacted response: terminal status plus the final answer or grounded report."""

    status: str
    answer: str
    error: str | None = None
    report: dict[str, Any] | None = None
    report_error: str | None = None
    stats: RunStats


def _stats(result: AgentResult) -> RunStats:
    return RunStats(
        steps=len(result.steps),
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        total_tokens=result.total_tokens,
        duration_ms=result.duration_ms,
    )


def _report_payload(report: InvestigationReport) -> dict[str, Any]:
    return asdict(report)


def create_app() -> FastAPI:
    """Build the FastAPI app; a factory keeps tests isolated from the module-level app."""
    app = FastAPI(
        title="Codebase Investigator Agent",
        version="0.1.0",
        description="Read-only investigation of sample_repo with bounded tool calling.",
    )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/investigate", response_model=InvestigateResponse)
    def investigate(
        request: InvestigateRequest,
        dependencies: AgentDependencies = Depends(get_dependencies),
    ) -> InvestigateResponse:
        # Sync endpoint on purpose: the Ollama client is blocking, so FastAPI runs it
        # in its threadpool instead of blocking the event loop.
        if request.mode == "ask":
            if request.question is None:  # pragma: no cover - enforced by InvestigateRequest
                raise HTTPException(status_code=422, detail="question is required in ask mode")
            result = run_agent(
                dependencies.client,
                request.question,
                dependencies.registry,
                max_steps=request.max_steps,
            )
            return InvestigateResponse(
                status=result.status,
                answer=result.answer,
                error=result.error,
                stats=_stats(result),
            )

        investigation: FailureInvestigation = run_failure_investigation(
            dependencies.client,
            request.question or DEFAULT_FAILURE_QUESTION,
            dependencies.registry,
            failure_log=request.failure_log,
            max_steps=request.max_steps,
        )
        report = investigation.report
        return InvestigateResponse(
            status=investigation.agent_result.status,
            answer=investigation.agent_result.answer,
            error=investigation.agent_result.error,
            report=_report_payload(report) if report is not None else None,
            report_error=investigation.report_error,
            stats=_stats(investigation.agent_result),
        )

    return app


app = create_app()
