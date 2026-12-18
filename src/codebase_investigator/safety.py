from pathlib import Path


class SandboxError(ValueError):
    """Raised when a requested path is invalid or escapes the allowed root."""


class PathSandbox:
    """Resolve paths strictly inside one existing directory."""

    def __init__(self, root: str | Path) -> None:
        try:
            resolved = Path(root).resolve(strict=True)
        except OSError as exc:
            raise ValueError(f"Sandbox root not accessible: {root}") from exc
        if not resolved.is_dir():
            raise ValueError(f"Sandbox root is not a directory: {root}")
        self.root = resolved

    def resolve(self, relative_path: str) -> Path:
        """Return a resolved path inside the root, or raise SandboxError."""
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise SandboxError("path must be a non-empty string")
        if "\x00" in relative_path:
            raise SandboxError("path must not contain NUL bytes")

        path = Path(relative_path)
        if path.is_absolute() or path.drive or path.root:
            raise SandboxError("path must be relative to the repository root")
        if ".." in path.parts:
            raise SandboxError("path must not contain '..'")

        try:
            candidate = (self.root / path).resolve(strict=True)
        except FileNotFoundError as exc:
            raise SandboxError(f"file not found: {relative_path}") from exc
        except OSError as exc:
            raise SandboxError(f"cannot resolve path: {relative_path}") from exc

        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise SandboxError("path escapes the allowed repository root") from exc
        return candidate

    def relative_posix(self, path: Path) -> str:
        """Return a path inside the root as a POSIX-style relative path."""
        return path.relative_to(self.root).as_posix()
