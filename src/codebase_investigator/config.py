import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from dotenv import load_dotenv

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:3b"
DEFAULT_OLLAMA_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class OllamaConfig:
    host: str = DEFAULT_OLLAMA_HOST
    model: str = DEFAULT_OLLAMA_MODEL
    timeout_seconds: float = DEFAULT_OLLAMA_TIMEOUT_SECONDS

    def __post_init__(self) -> None:
        host = self.host.strip().rstrip("/")
        if not host:
            raise ValueError("OLLAMA_HOST must not be empty")
        parsed = urlsplit(host)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("OLLAMA_HOST must be an http(s) URL, e.g. http://127.0.0.1:11434")

        model = self.model.strip()
        if not model:
            raise ValueError("OLLAMA_MODEL must not be empty")
        if not self.timeout_seconds > 0:
            raise ValueError("OLLAMA_TIMEOUT_SECONDS must be greater than 0")

        object.__setattr__(self, "host", host)
        object.__setattr__(self, "model", model)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Self:
        values = os.environ if env is None else env
        timeout_raw = values.get("OLLAMA_TIMEOUT_SECONDS", str(DEFAULT_OLLAMA_TIMEOUT_SECONDS))
        try:
            timeout_seconds = float(timeout_raw)
        except ValueError as exc:
            raise ValueError("OLLAMA_TIMEOUT_SECONDS must be a number") from exc
        return cls(
            host=values.get("OLLAMA_HOST", DEFAULT_OLLAMA_HOST),
            model=values.get("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
            timeout_seconds=timeout_seconds,
        )


def load_config(env_file: str | Path | None = None) -> OllamaConfig:
    """Load an optional .env file without overriding real env vars, then return config."""
    load_dotenv(dotenv_path=env_file, override=False)
    return OllamaConfig.from_env()
