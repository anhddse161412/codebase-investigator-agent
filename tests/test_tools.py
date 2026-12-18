import json
import os
import subprocess
from pathlib import Path

import pytest

from codebase_investigator.safety import PathSandbox, SandboxError
from codebase_investigator.tools import (
    MAX_READ_CHARS,
    ToolSpec,
    build_registry,
    serialize_tool_result,
)


def make_repo(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "sample_repo"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "money.py").write_text(
        "def money(value):\n    return value.quantize(CENT)\n", encoding="utf-8", newline="\n"
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("TOP-SECRET-CONTENT", encoding="utf-8")
    return root, outside


def test_read_file_reads_utf8_file_inside_root(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root)

    result = registry.execute("read_file", {"path": "orders/money.py"})

    assert result == {
        "ok": True,
        "path": "orders/money.py",
        "content": "def money(value):\n    return value.quantize(CENT)\n",
        "truncated": False,
    }
    assert json.loads(serialize_tool_result(result)) == result


def test_registry_exposes_read_file_schema(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root)

    schemas = registry.schemas()

    assert len(schemas) == 1
    function = schemas[0]["function"]
    assert schemas[0]["type"] == "function"
    assert function["name"] == "read_file"
    assert "truncated" in function["description"]
    assert function["parameters"]["required"] == ["path"]
    assert function["parameters"]["properties"]["path"]["type"] == "string"


def test_read_file_truncates_large_content_and_says_so(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    (root / "big.txt").write_text("x" * (MAX_READ_CHARS + 25), encoding="utf-8")
    registry = build_registry(root)

    result = registry.execute("read_file", {"path": "big.txt"})

    assert result["ok"] is True
    assert result["truncated"] is True
    assert len(result["content"]) == MAX_READ_CHARS
    assert str(MAX_READ_CHARS) in result["note"]
    assert json.loads(serialize_tool_result(result))["truncated"] is True


@pytest.mark.parametrize(
    "bad_path",
    [
        "../outside/secret.txt",
        "..\\outside\\secret.txt",
        "orders/../../outside/secret.txt",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
    ],
)
def test_read_file_blocks_path_traversal_and_absolute_paths(tmp_path: Path, bad_path: str) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root)

    result = registry.execute("read_file", {"path": bad_path})

    assert result["ok"] is False
    assert result["error"]
    assert "TOP-SECRET-CONTENT" not in str(result)


def test_read_file_blocks_symlink_or_junction_escape(tmp_path: Path) -> None:
    root, outside = make_repo(tmp_path)
    link = root / "escape"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("cannot create directory symlink on this platform")
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            pytest.skip(f"cannot create symlink or junction: {created.stderr}")

    registry = build_registry(root)
    result = registry.execute("read_file", {"path": "escape/secret.txt"})

    assert result["ok"] is False
    assert "escapes" in result["error"]
    assert "TOP-SECRET-CONTENT" not in str(result)


def test_read_file_reports_missing_file_directory_and_bad_utf8(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    (root / "binary.bin").write_bytes(b"\xff\xfe\xfd")
    registry = build_registry(root)

    missing = registry.execute("read_file", {"path": "missing.py"})
    directory = registry.execute("read_file", {"path": "orders"})
    binary = registry.execute("read_file", {"path": "binary.bin"})

    assert missing["ok"] is False
    assert "not found" in missing["error"]
    assert directory["ok"] is False
    assert "not a regular file" in directory["error"]
    assert binary["ok"] is False
    assert "UTF-8" in binary["error"]


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"path": 5},
        {"path": "   "},
        {"path": "orders/money.py", "extra": 1},
        "orders/money.py",
    ],
)
def test_read_file_rejects_bad_arguments(tmp_path: Path, arguments: object) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root)

    result = registry.execute("read_file", arguments)

    assert result["ok"] is False
    assert result["error"]


def test_registry_unknown_tool_and_handler_failure_are_data(tmp_path: Path) -> None:
    registry = build_registry(tmp_path)

    unknown = registry.execute("write_file", {"path": "x"})

    assert unknown["ok"] is False
    assert "unknown tool" in unknown["error"]
    assert "read_file" in unknown["error"]

    def broken_handler(arguments: object) -> dict[str, object]:
        raise RuntimeError("boom")

    registry.register(
        ToolSpec(
            name="broken", description="test", parameters={"type": "object"}, handler=broken_handler
        )
    )

    failed = registry.execute("broken", {})

    assert failed["ok"] is False
    assert "boom" in failed["error"]

    def wrong_result(arguments: object) -> dict[str, object]:
        return "not a dict"  # type: ignore[return-value]

    registry.register(
        ToolSpec(
            name="wrong", description="test", parameters={"type": "object"}, handler=wrong_result
        )
    )
    invalid = registry.execute("wrong", {})
    assert invalid["ok"] is False
    assert "invalid result" in invalid["error"]


def test_sandbox_constructor_requires_existing_directory(tmp_path: Path) -> None:
    a_file = tmp_path / "file.txt"
    a_file.write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="not accessible"):
        PathSandbox(tmp_path / "missing")
    with pytest.raises(ValueError, match="not a directory"):
        PathSandbox(a_file)


def test_sandbox_resolve_rejects_nul_and_empty_paths(tmp_path: Path) -> None:
    sandbox = PathSandbox(tmp_path)

    with pytest.raises(SandboxError, match="empty|non-empty"):
        sandbox.resolve("   ")
    with pytest.raises(SandboxError, match="NUL"):
        sandbox.resolve("bad\x00name")
