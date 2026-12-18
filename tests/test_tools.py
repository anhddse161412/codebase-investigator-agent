import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codebase_investigator import tools
from codebase_investigator.safety import PathSandbox, SandboxError
from codebase_investigator.tools import (
    MAX_PATTERN_CHARS,
    MAX_PYTEST_OUTPUT_CHARS,
    MAX_READ_CHARS,
    MAX_SEARCH_RESULTS,
    PYTEST_TIMEOUT_SECONDS,
    ToolSpec,
    build_registry,
    serialize_tool_result,
)

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_REPO = ROOT / "sample_repo"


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


def make_dir_link_or_skip(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("cannot create directory symlink on this platform")
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            pytest.skip(f"cannot create symlink or junction: {created.stderr}")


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


def test_registry_exposes_all_three_tool_schemas(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root)

    schemas = registry.schemas()
    by_name = {schema["function"]["name"]: schema for schema in schemas}

    assert [schema["function"]["name"] for schema in schemas] == [
        "read_file",
        "search_code",
        "run_pytest",
    ]
    assert all(schema["type"] == "function" for schema in schemas)

    read_file = by_name["read_file"]["function"]
    assert "truncated" in read_file["description"]
    assert read_file["parameters"]["required"] == ["path"]
    assert read_file["parameters"]["properties"]["path"]["type"] == "string"

    search_code = by_name["search_code"]["function"]
    assert "Case-insensitive" in search_code["description"]
    assert search_code["parameters"]["required"] == ["pattern"]

    run_pytest = by_name["run_pytest"]["function"]
    assert "timeout" in run_pytest["description"]
    assert "target" in run_pytest["parameters"]["properties"]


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


def test_read_file_line_numbers_variant_keeps_limit_and_marks_lines(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root, read_file_line_numbers=True)

    result = registry.execute("read_file", {"path": "orders/money.py"})

    assert result["ok"] is True
    assert result["line_numbers"] is True
    assert result["truncated"] is False
    assert result["content"] == ("   1: def money(value):\n   2:     return value.quantize(CENT)\n")
    assert "line numbers" in registry.schemas()[0]["function"]["description"]

    (root / "big.txt").write_text("a" * (MAX_READ_CHARS + 10), encoding="utf-8")
    big = registry.execute("read_file", {"path": "big.txt"})
    assert big["truncated"] is True
    assert len(big["content"]) == MAX_READ_CHARS
    assert big["content"].startswith("   1: aaa")


def test_short_tool_description_style_only_changes_descriptions(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    detailed = build_registry(root)
    short = build_registry(root, tool_description_style="short")

    detailed_schemas = detailed.schemas()
    short_schemas = short.schemas()
    assert [schema["function"]["name"] for schema in short_schemas] == [
        "read_file",
        "search_code",
        "run_pytest",
    ]
    for detailed_schema, short_schema in zip(detailed_schemas, short_schemas, strict=True):
        assert short_schema["function"]["description"] != detailed_schema["function"]["description"]
        assert len(short_schema["function"]["description"]) < len(
            detailed_schema["function"]["description"]
        )
        assert short_schema["function"]["parameters"] == detailed_schema["function"]["parameters"]
    read_result = short.execute("read_file", {"path": "orders/money.py"})
    assert read_result == detailed.execute("read_file", {"path": "orders/money.py"})
    with pytest.raises(ValueError, match="tool_description_style"):
        build_registry(root, tool_description_style="tiny")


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
    make_dir_link_or_skip(root / "escape", outside)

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


def make_search_repo(tmp_path: Path) -> tuple[Path, Path]:
    root, outside = make_repo(tmp_path)
    (root / "tests").mkdir()
    (root / "tests" / "test_money.py").write_text(
        "from orders.money import money\n\n\n"
        "def test_money_ROUND_SHAPE() -> None:\n"
        "    assert money is not None\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / "orders" / "notes.txt").write_text(
        "first line\nSecond line mentions Money(value)\n",
        encoding="utf-8",
        newline="\n",
    )
    (root / ".pytest_cache").mkdir()
    (root / ".pytest_cache" / "cached.txt").write_text("money in cache", encoding="utf-8")
    (root / "binary.dat").write_bytes(b"\xff\xfe money \x00")
    (root / "huge.txt").write_text("money " * 40_000, encoding="utf-8")
    (outside / "secret.txt").write_text("TOPSECRETTOKEN", encoding="utf-8")
    return root, outside


def test_search_code_finds_case_insensitive_matches_with_line_numbers(tmp_path: Path) -> None:
    root, _ = make_search_repo(tmp_path)
    registry = build_registry(root)

    result = registry.execute("search_code", {"pattern": "money"})

    assert result["ok"] is True
    assert result["pattern"] == "money"
    assert result["truncated"] is False
    paths = {match["path"] for match in result["matches"]}
    assert "orders/money.py" in paths
    assert "orders/notes.txt" in paths
    assert ".pytest_cache/cached.txt" not in paths
    assert "binary.dat" not in paths
    assert "huge.txt" not in paths

    notes_match = next(match for match in result["matches"] if match["path"] == "orders/notes.txt")
    assert notes_match == {
        "path": "orders/notes.txt",
        "line": 2,
        "preview": "Second line mentions Money(value)",
    }


def test_search_code_truncates_preview_and_result_count(tmp_path: Path) -> None:
    root, _ = make_search_repo(tmp_path)
    (root / "long.txt").write_text("x" * 300 + " needle " + "y" * 300, encoding="utf-8")
    for index in range(MAX_SEARCH_RESULTS + 3):
        (root / f"hit_{index:02d}.py").write_text(f"needle = {index}\n", encoding="utf-8")
    (root / "orders" / "money.py").write_text("needle = 1\n", encoding="utf-8")
    registry = build_registry(root)

    result = registry.execute("search_code", {"pattern": "NEEDLE"})

    assert result["ok"] is True
    assert result["truncated"] is True
    assert len(result["matches"]) == MAX_SEARCH_RESULTS
    long_match = registry.execute("search_code", {"pattern": "needle"})
    assert long_match["truncated"] is True

    fresh_root = tmp_path / "fresh_repo"
    fresh_root.mkdir()
    (fresh_root / "long.txt").write_text("x" * 300 + " needle " + "y" * 300, encoding="utf-8")
    fresh = build_registry(fresh_root).execute("search_code", {"pattern": "needle"})
    assert fresh["ok"] is True
    preview = fresh["matches"][0]["preview"]
    assert len(preview) <= tools.MAX_SEARCH_PREVIEW_CHARS
    assert preview.endswith("...")


def test_search_code_does_not_follow_symlink_or_junction_escape(tmp_path: Path) -> None:
    root, outside = make_repo(tmp_path)
    make_dir_link_or_skip(root / "escape", outside)
    registry = build_registry(root)

    result = registry.execute("search_code", {"pattern": "TOPSECRETTOKEN"})

    assert result["ok"] is True
    assert result["matches"] == []


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"pattern": 5},
        {"pattern": "   "},
        {"pattern": "x" * (MAX_PATTERN_CHARS + 1)},
        {"pattern": "bad\x00pattern"},
        {"pattern": "money", "extra": 1},
        "money",
    ],
)
def test_search_code_rejects_bad_arguments(tmp_path: Path, arguments: object) -> None:
    root, _ = make_repo(tmp_path)
    registry = build_registry(root)

    result = registry.execute("search_code", arguments)

    assert result["ok"] is False
    assert result["error"]


@pytest.mark.parametrize(
    "target",
    [
        "",
        "   ",
        "-q",
        "-p no:cacheprovider",
        "../outside/secret.txt",
        "C:\\Windows\\win.ini",
        "orders/money.py",
        "tests/../orders/money.py",
        "tests/test_x.py::../escape",
        "tests/test_x.py::test_bad\nname",
        "tests/test_x.txt",
        123,
    ],
)
def test_run_pytest_rejects_unsafe_targets_without_running(
    tmp_path: Path, monkeypatch, target: object
) -> None:
    root, _ = make_search_repo(tmp_path)
    registry = build_registry(root)

    def forbidden_run(*args: object, **kwargs: object) -> object:
        raise AssertionError("pytest subprocess must not start for invalid target")

    monkeypatch.setattr(tools.subprocess, "run", forbidden_run)
    result = registry.execute("run_pytest", {"target": target})

    assert result["ok"] is False
    assert result["error"]


def test_run_pytest_rejects_missing_tests_directory(tmp_path: Path) -> None:
    root, _ = make_repo(tmp_path)
    result = build_registry(root).execute("run_pytest", {})

    assert result["ok"] is False
    assert "tests directory" in result["error"]


def test_run_pytest_passes_and_fails_as_structured_data(tmp_path: Path) -> None:
    root = tmp_path / "sample_repo"
    (root / "tests").mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8")
    (root / "tests" / "test_sample.py").write_text(
        "def test_ok():\n    assert 1 + 1 == 2\n\ndef test_fail():\n    assert 1 + 1 == 3\n",
        encoding="utf-8",
        newline="\n",
    )
    registry = build_registry(root)

    passing = registry.execute("run_pytest", {"target": "tests/test_sample.py::test_ok"})
    assert passing["ok"] is True
    assert passing["exit_code"] == 0
    assert passing["passed"] is True
    assert passing["timed_out"] is False
    assert passing["target"] == "tests/test_sample.py::test_ok"

    failing = registry.execute("run_pytest", {"target": "tests/test_sample.py"})
    assert failing["ok"] is True
    assert failing["exit_code"] == 1
    assert failing["passed"] is False
    assert failing["truncated"] is False
    assert "test_fail" in failing["output"]
    assert "FAILED" in failing["output"]

    assert not (root / ".pytest_cache").exists()
    assert list(root.rglob("__pycache__")) == []


def test_run_pytest_truncates_noisy_output(tmp_path: Path) -> None:
    root = tmp_path / "sample_repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_noisy.py").write_text(
        "def test_noisy():\n    assert False, 'A' * 6000\n",
        encoding="utf-8",
        newline="\n",
    )
    result = build_registry(root).execute("run_pytest", {"target": "tests/test_noisy.py"})

    assert result["ok"] is True
    assert result["exit_code"] == 1
    assert result["truncated"] is True
    assert len(result["output"]) <= MAX_PYTEST_OUTPUT_CHARS
    assert "output truncated" in result["note"]


def test_run_pytest_timeout_and_spawn_error_are_structured(tmp_path: Path, monkeypatch) -> None:
    root, _ = make_search_repo(tmp_path)
    registry = build_registry(root)

    def raise_timeout(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(
            cmd=["pytest"], timeout=PYTEST_TIMEOUT_SECONDS, output=b"partial output"
        )

    monkeypatch.setattr(tools.subprocess, "run", raise_timeout)
    timed_out = registry.execute("run_pytest", {"target": "tests/test_money.py"})
    assert timed_out["ok"] is False
    assert timed_out["timed_out"] is True
    assert "timed out" in timed_out["error"]
    assert "partial output" in timed_out["output"]

    def raise_os_error(*args: object, **kwargs: object) -> object:
        raise OSError("python not executable")

    monkeypatch.setattr(tools.subprocess, "run", raise_os_error)
    broken = registry.execute("run_pytest", {})
    assert broken["ok"] is False
    assert "could not run pytest" in broken["error"]


def test_run_pytest_command_is_hardened(tmp_path: Path, monkeypatch) -> None:
    root, _ = make_search_repo(tmp_path)
    captured: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["command"] = command
        captured.update(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout="1 passed in 0.01s\n")

    monkeypatch.setenv("PYTEST_ADDOPTS", "-x --maxfail=1")
    monkeypatch.setattr(tools.subprocess, "run", fake_run)

    result = build_registry(root).execute(
        "run_pytest", {"target": "tests/test_money.py::test_money_ROUND_SHAPE"}
    )

    assert result["ok"] is True
    assert captured["command"] == [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "--color=no",
        "--tb=short",
        "-q",
        "tests/test_money.py::test_money_ROUND_SHAPE",
    ]
    assert captured["cwd"] == root
    assert captured["shell"] is False
    assert captured["timeout"] == PYTEST_TIMEOUT_SECONDS
    env = captured["env"]
    assert isinstance(env, dict)
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "PYTEST_ADDOPTS" not in env
    assert "PYTEST_CURRENT_TEST" not in env
