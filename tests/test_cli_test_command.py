"""Phase 1, item 4 (docs/plano_interface_web.md): ``cli test`` runs the configured test command.

A command that does not exist is a failed test run (exit code 127), never a traceback.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

import cli.main as cli_main
from featureflow.artifacts import create_run_artifacts
from featureflow.shell import run_command
from featureflow.storage import (
    STATUS_APPROVED_PATCH,
    STATUS_TESTS_FAILED,
    STATUS_TESTS_PASSED,
    init_run,
    read_run,
    write_run,
)

from repo_option_support import make_target, target_config

RUN_ID = "run_cli_test"
MISSING = ["freeflow-no-such-command", "-q"]
CUSTOM = [sys.executable, "-c", "print('custom suite ran')"]
PYTHON_PYTEST = ["python", "-m", "pytest", "-q"]
BARE_PYTEST = ["pytest", "-q"]


def _target_with_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    allowed: list[list[str]],
    command: list[str] | None,
) -> Path:
    repo = make_target(tmp_path / "target")
    cfg = target_config()
    cfg["security"]["allowed_commands"] = allowed
    if command is not None:
        cfg["tests"] = {"command": command}
    (repo / "featureflow.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.delenv("FEATUREFLOW_REPO", raising=False)
    monkeypatch.delenv("FEATUREFLOW_CONFIG_PATH", raising=False)
    monkeypatch.setenv("FEATUREFLOW_REPO", str(repo))

    outputs = repo / "outputs" / "runs"
    roots = [str(repo)]
    init_run(RUN_ID, {"story": "s"}, str(outputs), roots)
    create_run_artifacts(RUN_ID, str(outputs), roots)
    data = read_run(RUN_ID, str(outputs))
    data["status"] = STATUS_APPROVED_PATCH
    write_run(RUN_ID, str(outputs), data, roots)
    return repo


def _invoke_test() -> Any:
    return CliRunner().invoke(cli_main.app, ["test", RUN_ID])


def _data(repo: Path) -> dict[str, Any]:
    return read_run(RUN_ID, str(repo / "outputs" / "runs"))


def test_runs_the_configured_test_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _target_with_run(tmp_path, monkeypatch, allowed=[BARE_PYTEST, CUSTOM], command=CUSTOM)

    result = _invoke_test()

    assert result.exit_code == 0, result.output
    data = _data(repo)
    assert data["commands"][-1]["command"] == CUSTOM
    assert "custom suite ran" in data["test_results"]["stdout"]
    assert data["status"] == STATUS_TESTS_PASSED


@pytest.mark.parametrize(
    "command",
    [None, ["make", "check"]],
    ids=["no-tests-command", "configured-command-not-allowed"],
)
def test_without_a_usable_configured_command_prefers_python_m_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str] | None
) -> None:
    # "pytest" is often not on PATH on Windows; "python -m pytest" is what the workflow already uses.
    _target_with_run(tmp_path, monkeypatch, allowed=[BARE_PYTEST, PYTHON_PYTEST], command=command)
    seen: list[list[str]] = []

    def _record(cmd: list[str], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        seen.append(cmd)
        return {"command": cmd, "exit_code": 0, "stdout": "1 passed", "stderr": ""}

    monkeypatch.setattr(cli_main, "run_command", _record)

    result = _invoke_test()

    assert result.exit_code == 0, result.output
    assert seen == [PYTHON_PYTEST]


def test_missing_command_ends_in_tests_failed_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _target_with_run(tmp_path, monkeypatch, allowed=[MISSING], command=MISSING)

    result = _invoke_test()

    assert result.exception is None, repr(result.exception)
    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.output
    data = _data(repo)
    assert data["status"] == STATUS_TESTS_FAILED
    assert data["test_results"]["exit_code"] == 127
    assert data["test_results"]["stderr"].strip()
    assert data["commands"][-1]["command"] == MISSING


def test_run_command_records_a_missing_executable_as_exit_127(tmp_path: Path) -> None:
    outputs = str(tmp_path / "outputs" / "runs")
    roots = [str(tmp_path)]
    init_run(RUN_ID, {"story": "s"}, outputs, roots)

    record = run_command(MISSING, [MISSING], RUN_ID, outputs, 10, cwd=tmp_path, allowed_write_roots=roots)

    assert record["command"] == MISSING
    assert record["exit_code"] == 127
    assert record["stderr"].strip()
    assert record["stdout"] == ""
    assert record["started_at"] and record["finished_at"]
    assert read_run(RUN_ID, outputs)["commands"] == [record]
