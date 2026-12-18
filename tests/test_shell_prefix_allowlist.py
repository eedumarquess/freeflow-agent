from __future__ import annotations

import sys
from pathlib import Path

import pytest

from featureflow.shell import is_command_allowed, run_command


PYTEST_PREFIX = ["python", "-m", "pytest", "-q"]


def test_exact_command_is_allowed() -> None:
    assert is_command_allowed(["git", "diff"], [["git", "diff"]], [])


def test_prefix_with_repo_relative_paths_is_allowed() -> None:
    cmd = [*PYTEST_PREFIX, "tests/test_a.py", "tests/sub/test_b.py"]
    assert is_command_allowed(cmd, [], [PYTEST_PREFIX])


def test_prefix_alone_is_allowed() -> None:
    assert is_command_allowed(list(PYTEST_PREFIX), [], [PYTEST_PREFIX])


@pytest.mark.parametrize(
    "extra",
    [
        "--rootdir=/",
        "-p",
        "../outside.py",
        "/etc/passwd",
        "C:/Windows/system32",
        "C:\\Windows",
        "tests/../../x.py",
        "",
        "a;rm -rf",
        "a|b",
        "$(whoami)",
    ],
)
def test_prefix_rejects_flags_and_unsafe_paths(extra: str) -> None:
    assert not is_command_allowed([*PYTEST_PREFIX, extra], [], [PYTEST_PREFIX])


def test_command_not_matching_any_prefix_is_rejected() -> None:
    assert not is_command_allowed(["ruff", "check", "a.py"], [["git", "diff"]], [PYTEST_PREFIX])


def test_partial_prefix_is_rejected() -> None:
    assert not is_command_allowed(["python", "-m"], [], [PYTEST_PREFIX])


def test_run_command_accepts_prefix_allowlist(tmp_path: Path) -> None:
    script = tmp_path / "hello.py"
    script.write_text("print('hi')\n", encoding="utf-8")
    prefix = [sys.executable]
    result = run_command(
        [sys.executable, "hello.py"],
        [],
        None,
        str(tmp_path),
        timeout_seconds=10,
        cwd=tmp_path,
        allowed_prefixes=[prefix],
    )
    assert result["exit_code"] == 0
    assert "hi" in result["stdout"]


def test_run_command_still_rejects_unknown_command(tmp_path: Path) -> None:
    with pytest.raises(PermissionError):
        run_command(
            ["echo", "nope"],
            [],
            None,
            str(tmp_path),
            timeout_seconds=10,
            allowed_prefixes=[PYTEST_PREFIX],
        )
