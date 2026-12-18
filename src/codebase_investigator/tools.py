import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from codebase_investigator.safety import PathSandbox, SandboxError

MAX_READ_CHARS = 4000

ToolHandler = Callable[[Mapping[str, Any]], dict[str, Any]]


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


def _make_read_file_handler(sandbox: PathSandbox) -> ToolHandler:
    def read_file(arguments: Mapping[str, Any]) -> dict[str, Any]:
        extra = sorted(set(arguments) - {"path"})
        if extra:
            return {"ok": False, "error": f"unexpected argument(s): {', '.join(extra)}"}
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
        result: dict[str, Any] = {
            "ok": True,
            "path": sandbox.relative_posix(target),
            "content": content,
            "truncated": truncated,
        }
        if truncated:
            result["note"] = f"content truncated to {MAX_READ_CHARS} characters"
        return result

    return read_file


def build_registry(root: str | Path) -> ToolRegistry:
    """Build the default read-only tool registry rooted at one directory."""
    sandbox = PathSandbox(root)
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="read_file",
            description=(
                "Read a UTF-8 text file inside sample_repo. Paths are relative to the repository "
                f"root. Content is truncated to {MAX_READ_CHARS} characters."
            ),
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
            handler=_make_read_file_handler(sandbox),
        )
    )
    return registry


def serialize_tool_result(result: Mapping[str, Any]) -> str:
    """Serialize a structured tool result for a model tool message."""
    return json.dumps(dict(result), ensure_ascii=False)
