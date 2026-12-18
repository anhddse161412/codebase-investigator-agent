from pathlib import Path

import pytest

from codebase_investigator.config import (
    DEFAULT_OLLAMA_HOST,
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_TIMEOUT_SECONDS,
    OllamaConfig,
    load_config,
)


def test_default_config_uses_local_ollama_defaults() -> None:
    config = OllamaConfig.from_env({})

    assert config.host == DEFAULT_OLLAMA_HOST
    assert config.model == DEFAULT_OLLAMA_MODEL
    assert config.timeout_seconds == DEFAULT_OLLAMA_TIMEOUT_SECONDS


def test_env_overrides_and_host_normalization() -> None:
    config = OllamaConfig.from_env(
        {
            "OLLAMA_HOST": "http://localhost:12345/",
            "OLLAMA_MODEL": "  qwen2.5:3b  ",
            "OLLAMA_TIMEOUT_SECONDS": "45.5",
        }
    )

    assert config.host == "http://localhost:12345"
    assert config.model == "qwen2.5:3b"
    assert config.timeout_seconds == 45.5


@pytest.mark.parametrize(
    "env",
    [
        {"OLLAMA_HOST": "localhost:11434"},
        {"OLLAMA_HOST": "   "},
        {"OLLAMA_MODEL": "   "},
        {"OLLAMA_TIMEOUT_SECONDS": "0"},
        {"OLLAMA_TIMEOUT_SECONDS": "not-a-number"},
    ],
)
def test_invalid_config_is_rejected(env: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="OLLAMA_"):
        OllamaConfig.from_env(env)


def test_load_config_reads_env_file_without_overriding_real_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OLLAMA_MODEL=from-file\nOLLAMA_TIMEOUT_SECONDS=33\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.delenv("OLLAMA_TIMEOUT_SECONDS", raising=False)

    from_file = load_config(env_file)
    assert from_file.host == DEFAULT_OLLAMA_HOST
    assert from_file.model == "from-file"
    assert from_file.timeout_seconds == 33.0

    monkeypatch.setenv("OLLAMA_MODEL", "from-real-env")
    overridden = load_config(env_file)
    assert overridden.model == "from-real-env"
