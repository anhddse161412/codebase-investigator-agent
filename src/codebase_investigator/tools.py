import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codebase_investigator.safety import PathSandbox, SandboxError

MAX_READ_CHARS = 4000
MAX_PATTERN_CHARS = 200
MAX_SEARCH_RESULTS = 20
MAX_SEARCH_PREVIEW_CHARS = 200
MAX_SEARCH_FILE_BYTES = 200_000
PYTEST_TIMEOUT_SECONDS = 30.0
MAX_PYTEST_OUTPUT_CHARS = 4000
IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "node_modules",
        "venv",
    }
)
_NODE_PART_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\[[^\[\]\r\n]{1,120}\])?$")

ToolHandler = Callable[[Mapping[str, Any]], dict[str, Any]]


class _InvalidToolArgument(ValueError):
    """Internal validation error converted into structured tool data."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    """Expose tool schemas and route untrusted calls to validated handlers."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, tool: ToolSpec) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    def execute(self, name: str, arguments: Any) -> dict[str, Any]:
        """Execute a tool; every failure is returned as structured data."""
        tool = self._tools.get(name)
        if tool is None:
            available = ", ".join(sorted(self._tools)) or "(none)"
            return {"ok": False, "error": f"unknown tool: {name!r}; available: {available}"}
        if not isinstance(arguments, Mapping):
            return {"ok": False, "error": "tool arguments must be a JSON object"}
        try:
            result = tool.handler(arguments)
        except Exception as exc:
            return {"ok": False, "error": f"tool {name!r} failed: {exc}"}
        if not isinstance(result, dict):
            return {"ok": False, "error": f"tool {name!r} returned an invalid result"}
        return result


def _unexpected_arguments(arguments: Mapping[str, Any], allowed: set[str]) -> dict[str, Any] | None:
    extra = sorted(set(arguments) - allowed)
    if extra:
        return {"ok": False, "error": f"unexpected argument(s): {', '.join(extra)}"}
    return None


def _make_read_file_handler(sandbox: PathSandbox, *, line_numbers: bool = False) -> ToolHandler:
    def read_file(arguments: Mapping[str, Any]) -> dict[str, Any]:
        invalid = _unexpected_arguments(arguments, {"path"})
        if invalid is not None:
            return invalid
        raw_path = arguments.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return {"ok": False, "error": "argument 'path' must be a non-empty string"}

        try:
            target = sandbox.resolve(raw_path)
        except SandboxError as exc:
            return {"ok": False, "error": str(exc)}
        if not target.is_file():
            return {"ok": False, "error": f"not a regular file: {raw_path}"}

        try:
            with target.open("r", encoding="utf-8", newline="") as handle:
                content = handle.read(MAX_READ_CHARS + 1)
        except UnicodeDecodeError:
            return {"ok": False, "error": f"file is not valid UTF-8 text: {raw_path}"}
        except OSError as exc:
            detail = exc.strerror or str(exc)
            return {"ok": False, "error": f"could not read {raw_path}: {detail}"}

        truncated = len(content) > MAX_READ_CHARS
        if truncated:
            content = content[:MAX_READ_CHARS]
        if line_numbers and content:
            numbered = "".join(
                f"{line_number:4d}: {line}"
                for line_number, line in enumerate(content.splitlines(keepends=True), start=1)
            )
            truncated = truncated or len(numbered) > MAX_READ_CHARS
            content = numbered[:MAX_READ_CHARS]
        result: dict[str, Any] = {
            "ok": True,
            "path": sandbox.relative_posix(target),
            "content": content,
            "truncated": truncated,
        }
        if line_numbers:
            result["line_numbers"] = True
        if truncated:
            result["note"] = f"content truncated to {MAX_READ_CHARS} characters"
        return result

    return read_file


def _iter_search_files(sandbox: PathSandbox) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(sandbox.root, topdown=True, followlinks=False):
        current = Path(dirpath)
        kept_directories: list[str] = []
        for name in sorted(dirnames):
            if name in IGNORED_DIR_NAMES:
                continue
            candidate = current / name
            try:
                resolved = sandbox.resolve(sandbox.relative_posix(candidate))
            except (SandboxError, ValueError):
                continue
            if resolved.is_dir():
                kept_directories.append(name)
        dirnames[:] = kept_directories

        for filename in sorted(filenames):
            candidate = current / filename
            try:
                resolved = sandbox.resolve(sandbox.relative_posix(candidate))
            except (SandboxError, ValueError):
                continue
            if not resolved.is_file():
                continue
            try:
                if resolved.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
            except OSError:
                continue
            yield resolved


def _make_search_code_handler(sandbox: PathSandbox) -> ToolHandler:
    def search_code(arguments: Mapping[str, Any]) -> dict[str, Any]:
        invalid = _unexpected_arguments(arguments, {"pattern"})
        if invalid is not None:
            return invalid
        pattern = arguments.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            return {"ok": False, "error": "argument 'pattern' must be a non-empty string"}
        if "\x00" in pattern:
            return {"ok": False, "error": "pattern must not contain NUL bytes"}
        if len(pattern) > MAX_PATTERN_CHARS:
            return {
                "ok": False,
                "error": f"pattern too long (max {MAX_PATTERN_CHARS} characters)",
            }

        needle = pattern.casefold()
        matches: list[dict[str, Any]] = []
        truncated = False
        for file_path in _iter_search_files(sandbox):
            relative = sandbox.relative_posix(file_path)
            try:
                with file_path.open("r", encoding="utf-8", newline="") as handle:
                    for line_number, line in enumerate(handle, start=1):
                        if needle not in line.casefold():
                            continue
                        if len(matches) >= MAX_SEARCH_RESULTS:
                            truncated = True
                            return {
                                "ok": True,
                                "pattern": pattern,
                                "matches": matches,
                                "truncated": truncated,
                            }
                        preview = line.strip()
                        if len(preview) > MAX_SEARCH_PREVIEW_CHARS:
                            preview = preview[: MAX_SEARCH_PREVIEW_CHARS - 3] + "..."
                        matches.append({"path": relative, "line": line_number, "preview": preview})
            except (OSError, UnicodeDecodeError):
                continue
        return {
            "ok": True,
            "pattern": pattern,
            "matches": matches,
            "truncated": truncated,
        }

    return search_code


def _resolve_pytest_target(sandbox: PathSandbox, raw_target: Any) -> str:
    tests_root = (sandbox.root / "tests").resolve()
    try:
        tests_root.relative_to(sandbox.root)
    except ValueError as exc:
        raise _InvalidToolArgument("tests directory escapes the repository root") from exc
    if not tests_root.is_dir():
        raise _InvalidToolArgument("tests directory not found inside the repository root")

    if raw_target is None:
        return "tests"
    if not isinstance(raw_target, str) or not raw_target.strip():
        raise _InvalidToolArgument("target must be a non-empty string or null")
    target = raw_target.strip()
    if any(char in target for char in ("\x00", "\r", "\n")):
        raise _InvalidToolArgument("target must not contain control characters")
    if target.startswith("-"):
        raise _InvalidToolArgument("target must not start with '-'")

    path_part, separator, node_part = target.partition("::")
    if not path_part.strip():
        raise _InvalidToolArgument("target must include a test path")
    try:
        candidate = sandbox.resolve(path_part)
    except SandboxError as exc:
        raise _InvalidToolArgument(str(exc)) from exc
    try:
        candidate.relative_to(tests_root)
    except ValueError as exc:
        raise _InvalidToolArgument("target must stay inside tests/") from exc

    if candidate.is_dir():
        if separator:
            raise _InvalidToolArgument("a pytest node id requires a test file target")
    elif candidate.suffix != ".py":
        raise _InvalidToolArgument("target must be a Python test file or directory inside tests/")

    canonical = sandbox.relative_posix(candidate)
    if separator:
        node_parts = node_part.split("::")
        if any(not _NODE_PART_RE.fullmatch(part) for part in node_parts):
            raise _InvalidToolArgument("invalid pytest node id")
        canonical = f"{canonical}::{node_part}"
    return canonical


def _truncate_pytest_output(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_PYTEST_OUTPUT_CHARS:
        return text, False
    marker = "\n...[output truncated]...\n"
    remaining = MAX_PYTEST_OUTPUT_CHARS - len(marker)
    head = remaining // 2
    tail = remaining - head
    return text[:head] + marker + text[-tail:], True


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _make_run_pytest_handler(sandbox: PathSandbox) -> ToolHandler:
    def run_pytest(arguments: Mapping[str, Any]) -> dict[str, Any]:
        invalid = _unexpected_arguments(arguments, {"target"})
        if invalid is not None:
            return invalid
        try:
            target = _resolve_pytest_target(sandbox, arguments.get("target"))
        except _InvalidToolArgument as exc:
            return {"ok": False, "error": str(exc)}

        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("PYTEST_ADDOPTS", None)
        env.pop("PYTEST_CURRENT_TEST", None)
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "--color=no",
            "--tb=short",
            "-q",
            target,
        ]
        try:
            completed = subprocess.run(
                command,
                cwd=sandbox.root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=PYTEST_TIMEOUT_SECONDS,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            output, truncated = _truncate_pytest_output(_as_text(exc.stdout))
            result: dict[str, Any] = {
                "ok": False,
                "error": f"pytest timed out after {PYTEST_TIMEOUT_SECONDS} seconds",
                "target": target,
                "timed_out": True,
                "output": output,
                "truncated": truncated,
            }
            if truncated:
                result["note"] = f"output truncated to {MAX_PYTEST_OUTPUT_CHARS} characters"
            return result
        except OSError as exc:
            return {"ok": False, "error": f"could not run pytest: {exc}", "target": target}

        output, truncated = _truncate_pytest_output(completed.stdout or "")
        result = {
            "ok": True,
            "target": target,
            "exit_code": completed.returncode,
            "passed": completed.returncode == 0,
            "timed_out": False,
            "output": output,
            "truncated": truncated,
        }
        if truncated:
            result["note"] = f"output truncated to {MAX_PYTEST_OUTPUT_CHARS} characters"
        return result

    return run_pytest


def build_registry(
    root: str | Path,
    *,
    read_file_line_numbers: bool = False,
    tool_description_style: str = "detailed",
) -> ToolRegistry:
    """Build the default read-only tool registry rooted at one directory."""
    if tool_description_style not in {"detailed", "short"}:
        raise ValueError("tool_description_style must be 'detailed' or 'short'")
    sandbox = PathSandbox(root)
    registry = ToolRegistry()
    if tool_description_style == "short":
        read_description = f"Read a UTF-8 file in sample_repo, truncated to {MAX_READ_CHARS} chars."
        search_description = (
            "Case-insensitive text search in sample_repo; returns path, line, preview."
        )
        pytest_description = "Run tests in sample_repo/tests; optional target path or node id."
    else:
        read_description = (
            "Read a UTF-8 text file inside sample_repo. Paths are relative to the repository root. "
            f"Content is truncated to {MAX_READ_CHARS} characters"
        )
        if read_file_line_numbers:
            read_description += " and prefixed with 1-based line numbers."
        else:
            read_description += "; it has no line numbers, use search_code to locate exact lines."
        search_description = (
            "Case-insensitive plain-text search inside sample_repo. Returns up to "
            f"{MAX_SEARCH_RESULTS} matches with relative path, 1-based line number, and a "
            "short line preview. Use this to locate functions, constants, or tests before "
            "reading files."
        )
        pytest_description = (
            "Run trusted pytest tests under sample_repo/tests with a timeout and no cache writes. "
            "Pass 'target' explicitly when asked about a specific test file or test, e.g. "
            "'tests/test_x.py' or 'tests/test_x.py::test_name'. Omit 'target' only to run the "
            "whole tests/ suite. Returns exit code, pass/fail, and truncated output."
        )
    if read_file_line_numbers and tool_description_style == "short":
        read_description += " Lines are 1-based numbered."
    registry.register(
        ToolSpec(
            name="read_file",
            description=read_description,
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path inside sample_repo, e.g. 'orders/money.py'.",
                    }
                },
                "required": ["path"],
            },
            handler=_make_read_file_handler(sandbox, line_numbers=read_file_line_numbers),
        )
    )
    registry.register(
        ToolSpec(
            name="search_code",
            description=search_description,
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": (
                            "Plain text to search for (not regex), e.g. 'calculate_tax' or 'tax'."
                        ),
                    }
                },
                "required": ["pattern"],
            },
            handler=_make_search_code_handler(sandbox),
        )
    )
    registry.register(
        ToolSpec(
            name="run_pytest",
            description=pytest_description,
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": (
                            "Optional test path or node id under tests/, e.g. "
                            "'tests/test_tax.py::test_tax_rates'. Omit to run all tests."
                        ),
                    }
                },
            },
            handler=_make_run_pytest_handler(sandbox),
        )
    )
    return registry


def serialize_tool_result(result: Mapping[str, Any]) -> str:
    """Serialize a structured tool result for a model tool message."""
    return json.dumps(dict(result), ensure_ascii=False)
