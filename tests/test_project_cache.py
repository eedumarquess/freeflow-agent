"""Phase 3: ``find_project`` reuses a discovered project instead of walking the folder again."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from featureflow.errors import CodedError
from featureflow.projects import find_project
from project_api_support import Workspace, assert_error, isolate, make_repo, project_config
from web.api import app


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def _count_walks(monkeypatch: pytest.MonkeyPatch, base: Path) -> list[Any]:
    """Walks of the projects folder made from now on."""
    walks: list[Any] = []
    real_walk = os.walk

    def _walk(top: Any, *args: Any, **kwargs: Any) -> Any:
        if Path(top).resolve() == base:
            walks.append(top)
        return real_walk(top, *args, **kwargs)

    monkeypatch.setattr(os, "walk", _walk)
    return walks


def _assert_unknown(project_id: str) -> None:
    with pytest.raises(CodedError) as refusal:
        find_project(project_id)
    assert refusal.value.code == "unknown_project"
    assert refusal.value.status == 404


def test_a_discovered_project_is_not_searched_for_again(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    alpha = ws.add("group/alpha")
    assert find_project("group/alpha").path == alpha
    walks = _count_walks(monkeypatch, ws.projects)

    project = find_project("group/alpha")

    assert project.path == alpha
    assert project.id == "group/alpha"
    assert project.name == "alpha"
    assert walks == []


def test_requests_for_the_same_project_do_not_walk_again(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    ws.add("alpha", config=project_config())
    client = TestClient(app)
    assert client.get("/runs", params={"project": "alpha"}).status_code == 200
    walks = _count_walks(monkeypatch, ws.projects)

    for path in ("/runs", "/projects/status"):
        assert client.get(path, params={"project": "alpha"}).status_code == 200

    assert walks == []


@pytest.mark.parametrize("removed", [".git", ""], ids=["git-folder", "repository"])
def test_a_removed_repository_is_unknown(ws: Workspace, removed: str) -> None:
    alpha = ws.add("alpha", config=project_config())
    client = TestClient(app)
    assert client.get("/runs", params={"project": "alpha"}).status_code == 200

    # Moved out of the projects folder: Windows refuses to delete git's read-only objects.
    (alpha / removed).rename(ws.base / "removed")

    assert_error(client.get("/runs", params={"project": "alpha"}), 404, "unknown_project")
    _assert_unknown("alpha")


def test_another_projects_folder_does_not_reuse_the_cache(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    ws.add("alpha")
    ws.add("only-here")
    assert find_project("alpha") and find_project("only-here")
    other = ws.base / "other-projects"
    moved = make_repo(other / "alpha")
    monkeypatch.setenv("FEATUREFLOW_PROJECTS_DIR", str(other))

    assert find_project("alpha").path == moved
    _assert_unknown("only-here")


def test_a_repository_added_later_is_still_found(ws: Workspace) -> None:
    ws.add("alpha")
    find_project("alpha")
    beta = ws.add("beta")

    assert find_project("beta").path == beta
    _assert_unknown("gamma")
