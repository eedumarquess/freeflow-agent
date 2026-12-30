"""Phase 2, item 2 (docs/plano_interface_web.md, 4.5): which repositories are offered."""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import featureflow.config as config
from featureflow.test_selection import IGNORED_DIRS
from llm_patch_support import git
from project_api_support import Workspace, isolate, make_repo, project_config
from repo_option_support import write_files
from web.api import app


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def _projects() -> Any:
    return importlib.import_module("featureflow.projects")


def _found() -> list[str]:
    return [project.id for project in _projects().discover_projects()]


def test_projects_folder_comes_from_the_env_var(ws: Workspace) -> None:
    assert _projects().get_projects_dir() == ws.projects


def test_default_projects_folder_is_two_levels_above_the_tool(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FEATUREFLOW_PROJECTS_DIR")

    # Only the path: listing it would look at the real projects of this machine.
    assert _projects().get_projects_dir() == config.get_tool_root().parents[1]


def test_projects_are_found_with_relative_ids_sorted(ws: Workspace) -> None:
    beta = ws.add("zeta/beta", config=project_config())
    ws.add("alpha")
    ws.add("group/sub/gamma")
    write_files(ws.projects, {"group/notes.txt": "not a project\n", "empty/readme.md": ""})

    found = _projects().discover_projects()

    assert [project.id for project in found] == ["alpha", "group/sub/gamma", "zeta/beta"]
    assert [project.name for project in found] == ["alpha", "gamma", "beta"]
    assert [project.configured for project in found] == [False, False, True]
    assert found[2].path == beta


def test_a_git_file_also_marks_a_project(ws: Workspace) -> None:
    linked = ws.projects / "linked"
    write_files(linked, {"app.py": "x = 1\n"})
    git(linked, "init", "-q", f"--separate-git-dir={ws.base / 'linked-git-dir'}")
    git(linked, "add", "-A")
    assert (linked / ".git").is_file()

    assert _found() == ["linked"]


def test_hidden_and_ignored_folders_are_not_searched(ws: Workspace) -> None:
    ws.add("visible")
    for folder in [".hidden", *sorted(IGNORED_DIRS - {".git"})]:
        ws.add(f"{folder}/inner")
    ws.add("group/node_modules/dependency")

    assert _found() == ["visible"]


def test_a_found_repository_is_not_entered(ws: Workspace) -> None:
    outer = ws.add("outer")
    make_repo(outer / "vendor" / "inner")

    assert _found() == ["outer"]


def test_the_search_stops_at_five_levels(ws: Workspace) -> None:
    ws.add("a/b/c/d/fifth")
    ws.add("a/b/c/e/f/sixth")

    assert _found() == ["a/b/c/d/fifth"]


def test_has_python_means_a_tracked_python_file(ws: Workspace) -> None:
    ws.add("nested-python", files={"deep/er/mod.py": ""})
    ws.add("no-python", files={"index.js": ""})
    untracked = ws.add("untracked-python", files={"index.js": ""})
    write_files(untracked, {"later.py": ""})

    found = {project.id: project.has_python for project in _projects().discover_projects()}

    assert found == {"nested-python": True, "no-python": False, "untracked-python": False}


def test_symbolic_links_are_not_followed(ws: Workspace) -> None:
    make_repo(ws.base / "elsewhere" / "linked-repo")
    ws.add("real")
    try:
        os.symlink(ws.base / "elsewhere", ws.projects / "shortcut", target_is_directory=True)
    except OSError:
        pytest.skip("this user cannot create symbolic links")

    assert _found() == ["real"]


@pytest.mark.skipif(sys.platform != "win32", reason="junctions exist on Windows only")
def test_windows_junctions_are_not_followed(ws: Workspace) -> None:
    import _winapi

    make_repo(ws.base / "elsewhere" / "linked-repo")
    ws.add("real")
    _winapi.CreateJunction(str(ws.base / "elsewhere"), str(ws.projects / "junction"))

    assert _found() == ["real"]


def test_a_missing_projects_folder_has_no_projects(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FEATUREFLOW_PROJECTS_DIR", str(ws.base / "not-there"))

    assert _found() == []


def test_get_projects_returns_the_list(ws: Workspace) -> None:
    ws.add("group/reserva-api", config=project_config())
    ws.add("docs-only", files={"readme.md": ""})

    response = TestClient(app).get("/projects")

    assert response.status_code == 200, response.text
    assert response.json() == [
        {"id": "docs-only", "name": "docs-only", "has_python": False, "configured": False},
        {"id": "group/reserva-api", "name": "reserva-api", "has_python": True, "configured": True},
    ]


def test_get_projects_is_empty_without_repositories(ws: Workspace) -> None:
    response = TestClient(app).get("/projects")

    assert response.status_code == 200, response.text
    assert response.json() == []
