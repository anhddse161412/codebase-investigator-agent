FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

WORKDIR /app

RUN pip install --no-cache-dir uv

# Dependency layer first: it only invalidates when the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Application code and the read-only investigation target.
COPY src/ src/
COPY sample_repo/ sample_repo/
RUN uv sync --frozen --no-dev

# Non-root runtime user: a compromised process gets no root inside the container.
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
CMD ["uv", "run", "--no-sync", "uvicorn", "codebase_investigator.api:app", "--host", "0.0.0.0", "--port", "8000"]
