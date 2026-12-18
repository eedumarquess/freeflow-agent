from __future__ import annotations

import sys
from pathlib import Path

from featureflow.artifacts import create_run_artifacts
from featureflow.storage import STATUS_TESTS_FAILED, STATUS_TESTS_PASSED, init_run, read_run, write_run
from featureflow.workflow.nodes import NodeContext, run_tests_node

PYTEST = [sys.executable, "-m", "pytest", "-q"]


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _setup(tmp_path: Path, selection: str, prefixes: list[list[str]] | None = None) -> tuple[NodeContext, str, Path]:
    repo = tmp_path
    _write(repo, "app/__init__.py", "")
    _write(repo, "app/good.py", "def one():\n    return 1\n")
    _write(repo, "app/bad.py", "def two():\n    return 2\n")
    _write(repo, "tests/test_good.py", "from app.good import one\n\ndef test_one():\n    assert one() == 1\n")
    # Fails on purpose: proves it is NOT executed when only app/good.py changed.
    _write(repo, "tests/test_bad.py", "from app.bad import two\n\ndef test_two():\n    assert two() == 3\n")

    outputs_dir = repo / "outputs" / "runs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": outputs_dir.as_posix(), "max_iters": 2, "timeout_seconds": 120},
        "tests": {"selection": selection, "command": PYTEST},
        "security": {
            "allowed_commands": [PYTEST],
            "allowed_command_prefixes": prefixes if prefixes is not None else [PYTEST],
            "allowed_write_roots": [repo.as_posix()],
        },
    }
    run_id = f"run_sel_{selection}"
    init_run(run_id, {"story": "x"}, str(outputs_dir), [str(repo)])
    create_run_artifacts(run_id, str(outputs_dir), [str(repo)])
    data = read_run(run_id, str(outputs_dir))
    data["edits"] = {"applied_files": ["app/good.py"]}
    write_run(run_id, str(outputs_dir), data, [str(repo)])
    ctx = NodeContext(cfg=cfg, repo_root=repo, outputs_dir=str(outputs_dir), allowed_roots=[str(repo)])
    return ctx, run_id, outputs_dir


def test_affected_mode_runs_only_dependent_tests(tmp_path: Path) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, "affected")
    out = run_tests_node(read_run(run_id, str(outputs_dir)), ctx)

    assert out["status"] == STATUS_TESTS_PASSED
    assert out["tests"]["selection"]["mode"] == "affected"
    assert out["tests"]["selection"]["tests"] == ["tests/test_good.py"]
    assert out["tests"]["results"][-1]["command"] == [*PYTEST, "tests/test_good.py"]
    report = (outputs_dir / run_id / "run-report.md").read_text(encoding="utf-8")
    assert "Test selection: `affected`" in report


def test_all_mode_runs_full_suite(tmp_path: Path) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, "all")
    out = run_tests_node(read_run(run_id, str(outputs_dir)), ctx)

    assert out["status"] == STATUS_TESTS_FAILED
    assert out["tests"]["selection"]["mode"] == "all"
    assert out["tests"]["results"][-1]["command"] == PYTEST


def test_affected_mode_falls_back_when_prefix_not_allowlisted(tmp_path: Path) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, "affected", prefixes=[])
    out = run_tests_node(read_run(run_id, str(outputs_dir)), ctx)

    assert out["tests"]["selection"]["mode"] == "all"
    assert "allowlist" in out["tests"]["selection"]["reason"]
    assert out["tests"]["results"][-1]["command"] == PYTEST
