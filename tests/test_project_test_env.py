"""Phase 2, item 3 (docs/plano_interface_web.md, 4.5): the project's own virtualenv runs its tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import cli.main as cli_main
from featureflow.config import get_allowed_command_prefixes, get_allowed_commands, get_tests_config
from featureflow.repo_init import init_target_repo
from featureflow.shell import is_command_allowed
from featureflow.workflow.nodes import full_suite_command
from project_api_support import Workspace, isolate, project_config
from repo_option_support import TOOL_ROOT, write_files
from web.api import app

EXAMPLE = TOOL_ROOT / "featureflow.yaml.example"
DEFAULT_COMMAND = ["python", "-m", "pytest", "-q"]


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def _make_venv(
    repo: Path, folder: str, *, with_pytest: bool = True, with_cfg: bool = True, with_python: bool = True
) -> str:
    """A fake virtualenv in this platform's layout; returns the path of its interpreter."""
    env = repo / folder
    if sys.platform == "win32":
        python = env / "Scripts" / "python.exe"
        site_packages = env / "Lib" / "site-packages"
    else:
        python = env / "bin" / "python"
        site_packages = env / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    python.parent.mkdir(parents=True, exist_ok=True)
    site_packages.mkdir(parents=True, exist_ok=True)
    if with_cfg:
        (env / "pyvenv.cfg").write_text("home = /nowhere\n", encoding="utf-8")
    if with_python:
        if sys.platform == "win32":
            python.write_bytes(b"")
        else:
            # Like a real venv: following this link would lose the environment.
            os.symlink(sys.executable, python)
    if with_pytest:
        write_files(site_packages, {"pytest/__init__.py": "", "pytest-8.0.0.dist-info/METADATA": "Name: pytest\n"})
    return str(python)


def _venv_command(python: str) -> list[str]:
    return [python, "-m", "pytest", "-q"]


def _init(repo: Path) -> dict[str, Any]:
    assert init_target_repo(repo, EXAMPLE) is not None
    return yaml.safe_load((repo / "featureflow.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("folders", "chosen"),
    [([".venv"], ".venv"), (["venv"], "venv"), (["venv", ".venv"], ".venv")],
    ids=["dot-venv", "venv", "dot-venv-first"],
)
def test_init_uses_the_environment_at_the_root(ws: Workspace, folders: list[str], chosen: str) -> None:
    repo = ws.add("my target")
    pythons = {folder: _make_venv(repo, folder) for folder in folders}

    cfg = _init(repo)

    command = _venv_command(pythons[chosen])
    assert cfg["tests"]["command"] == command
    assert command in cfg["security"]["allowed_commands"]
    assert command in cfg["security"]["allowed_command_prefixes"]


def test_the_written_command_is_allowed_and_is_the_one_that_runs(ws: Workspace) -> None:
    repo = ws.add("target")
    command = _venv_command(_make_venv(repo, ".venv"))

    cfg = _init(repo)

    allowed, prefixes = get_allowed_commands(cfg), get_allowed_command_prefixes(cfg)
    assert full_suite_command(allowed, get_tests_config(cfg)["command"]) == command
    assert is_command_allowed(command, allowed, prefixes)
    assert is_command_allowed([*command, "tests/test_calc.py"], allowed, prefixes)


def test_without_an_environment_the_command_is_todays(ws: Workspace) -> None:
    cfg = _init(ws.add("target"))

    assert cfg["tests"]["command"] == DEFAULT_COMMAND


def test_an_environment_in_a_subfolder_is_ignored(ws: Workspace) -> None:
    repo = ws.add("target")
    _make_venv(repo, "orchestrator/.venv")

    cfg = _init(repo)

    assert cfg["tests"]["command"] == DEFAULT_COMMAND


@pytest.mark.parametrize("missing", ["with_cfg", "with_python"])
def test_an_incomplete_environment_is_ignored(ws: Workspace, missing: str) -> None:
    repo = ws.add("target")
    _make_venv(repo, ".venv", **{missing: False})

    cfg = _init(repo)

    assert cfg["tests"]["command"] == DEFAULT_COMMAND


def test_an_incomplete_dot_venv_gives_way_to_venv(ws: Workspace) -> None:
    repo = ws.add("target")
    _make_venv(repo, ".venv", with_python=False)
    python = _make_venv(repo, "venv")

    cfg = _init(repo)

    assert cfg["tests"]["command"] == _venv_command(python)


def test_cli_init_uses_the_environment_too(ws: Workspace) -> None:
    repo = ws.add("target")
    python = _make_venv(repo, ".venv")

    result = CliRunner().invoke(cli_main.app, ["--repo", str(repo), "init"])

    assert result.exit_code == 0, f"{result.output}\n{result.exception!r}"
    cfg = yaml.safe_load((repo / "featureflow.yaml").read_text(encoding="utf-8"))
    assert cfg["tests"]["command"] == _venv_command(python)


@pytest.mark.parametrize("with_pytest", [True, False], ids=["has-pytest", "no-pytest"])
def test_prepared_project_shows_its_python_and_warns_without_pytest(ws: Workspace, with_pytest: bool) -> None:
    repo = ws.add("target")
    python = _make_venv(repo, ".venv", with_pytest=with_pytest)
    client = TestClient(app)

    prepared = client.post("/projects/init", params={"project": "target"}, json={"provider": "ollama", "model": "m"})
    status = client.get("/projects/status", params={"project": "target"})

    for response in (prepared, status):
        assert response.status_code == 200, response.text
        assert response.json()["test_command"] == _venv_command(python)
        assert response.json().get("test_env_warning") == (None if with_pytest else "pytest_missing")


def test_a_project_without_environment_has_no_warning(ws: Workspace) -> None:
    ws.add("target", config=project_config())

    status = TestClient(app).get("/projects/status", params={"project": "target"})

    assert status.status_code == 200, status.text
    assert status.json()["test_command"] == DEFAULT_COMMAND
    assert status.json().get("test_env_warning") is None
