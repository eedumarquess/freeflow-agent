"""Shared setup for the ``--repo`` tests (change-request repo-e-opencode, R1-R6).

Targets are real git repositories under ``tmp_path`` and nothing here patches
``get_project_root``: the real resolution is what is under test.

Tests that need the *default* root (no ``--repo``) or want to prove the tool folder stays
untouched run a disposable copy of the tool in a subprocess, never the real repository.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from llm_patch_support import CALC_AFTER, CALC_BEFORE, CHANGE_REQUEST, SAMPLE_PATCH, git

TOOL_ROOT = Path(__file__).resolve().parents[1]

CALC_TEST = "from src.calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"


def init_git(repo: Path, branch: str = "main") -> None:
    git(repo, "init", "-q")
    git(repo, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "config", "commit.gpgsign", "false")


def commit_all(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "initial")


def write_files(root: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))


def target_config() -> dict[str, Any]:
    """LLM disabled: nothing in these flows may reach a model."""
    return {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": "outputs/runs", "max_iters": 2, "timeout_seconds": 120},
        "security": {
            "allowed_commands": [["pytest", "-q"], ["python", "-m", "pytest", "-q"]],
            "allowed_write_roots": ["src", "tests"],
        },
        "llm": {"enabled": False},
    }


def make_target(path: Path, *, config: bool = True) -> Path:
    """A git repository whose only test fails until ``SAMPLE_PATCH`` is applied."""
    write_files(
        path,
        {
            "src/calc.py": CALC_BEFORE,
            "tests/test_calc.py": CALC_TEST,
            "conftest.py": "",
            ".gitignore": "__pycache__/\n.pytest_cache/\n",
        },
    )
    init_git(path)
    commit_all(path)
    if config:
        (path / "featureflow.yaml").write_text(yaml.safe_dump(target_config()), encoding="utf-8")
    return path.resolve()


def run_ids(root: Path) -> list[str]:
    runs = root / "outputs" / "runs"
    if not runs.is_dir():
        return []
    return sorted(item.name for item in runs.iterdir() if item.is_dir())


def snapshot(root: Path) -> dict[str, bytes]:
    """Every file under ``root`` except git internals and bytecode, with its content."""
    files: dict[str, bytes] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if {".git", "__pycache__", ".pytest_cache"} & set(relative.parts):
            continue
        files[relative.as_posix()] = path.read_bytes() if path.is_file() else b"<dir>"
    return files


def flat(output: str) -> str:
    """CLI errors are drawn in a box and wrapped: drop the frame and all whitespace."""
    return re.sub(r"[\s\u2500-\u257f]+", "", output)


def created_run_id(output: str) -> str:
    match = re.search(r"Run created: (\S+)", output)
    assert match, output
    return match.group(1)


Invoke = Callable[[list[str]], str]


def drive_flow(invoke: Invoke, target: Path, patch_dir: Path) -> str:
    """run -> approve plan -> apply -> next (tests) -> gates -> FINALIZED.

    ``invoke`` runs one command against ``target``, asserts success and returns the output.
    """
    run_id = created_run_id(invoke(["run", "Double the result"]))
    run_dir = target / "outputs" / "runs" / run_id
    (run_dir / "change-request.md").write_text(CHANGE_REQUEST, encoding="utf-8")
    invoke(["approve", "--run-id", run_id, "--gate", "plan"])
    assert "VALID" in invoke(["validate", "--run-id", run_id])

    patch_file = patch_dir / "calc.diff"
    patch_file.write_bytes(SAMPLE_PATCH.encode("utf-8"))
    invoke(["apply", run_id, str(patch_file)])
    assert (target / "src" / "calc.py").read_text(encoding="utf-8") == CALC_AFTER

    invoke(["next", "--run-id", run_id])
    invoke(["approve", "--run-id", run_id, "--gate", "patch"])
    invoke(["next", "--run-id", run_id])
    invoke(["approve", "--run-id", run_id, "--gate", "final"])
    return run_id


@dataclass
class ToolCopy:
    """A disposable copy of the tool: its folder is the default project root."""

    root: Path

    def run(self, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return self.python("-m", "cli.main", *args, cwd=cwd, env=env)

    def python(
        self, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess:
        child_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("FEATUREFLOW_")}
        child_env.update(
            PYTHONPATH=str(self.root),
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONIOENCODING="utf-8",
            COLUMNS="200",
        )
        child_env.update(env or {})
        return subprocess.run(
            [sys.executable, *args],
            cwd=cwd or self.root,
            env=child_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )


def make_tool_copy(path: Path) -> ToolCopy:
    for package in ("featureflow", "cli", "web"):
        shutil.copytree(TOOL_ROOT / package, path / package, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(TOOL_ROOT / "featureflow.yaml.example", path / "featureflow.yaml.example")
    (path / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    init_git(path)
    commit_all(path)
    return ToolCopy(root=path.resolve())
