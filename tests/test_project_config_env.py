"""Phase 2, item 1: a request naming a project reads that repository's config only."""

from __future__ import annotations

import contextvars
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

import featureflow.config as config
import featureflow.fs_ops as fs_ops
from project_api_support import Workspace, isolate, project_config
from repo_option_support import run_ids
from web.api import app


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def _foreign_config(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A config of somewhere else, chosen by FEATUREFLOW_CONFIG_PATH."""
    cfg = project_config({"enabled": False, "provider": "openai", "model": "foreign"})
    cfg["runs"]["outputs_dir"] = "outputs/foreign"
    cfg["security"]["allowed_write_roots"] = ["foreign"]
    cfg["security"]["fs_ops"] = {"max_files_changed": 1}
    path = ws.base / "foreign.yaml"
    path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setenv("FEATUREFLOW_CONFIG_PATH", str(path))


def test_a_project_reads_its_own_config_despite_the_env_var(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = ws.add("target", config=project_config())
    _foreign_config(ws, monkeypatch)
    client = TestClient(app)
    params = {"project": "target"}

    status = client.get("/projects/status", params=params)
    created = client.post("/runs", params=params, json={"story": "Double the result"})

    assert status.status_code == 200, status.text
    assert status.json()["llm"]["model"] == "qwen2.5:7b"
    assert status.json()["write_roots"] == ["src", "tests"]
    assert status.json()["blockers"] == []
    assert created.status_code == 200, created.text
    assert run_ids(repo) == [created.json()["run"]["run_id"]]
    assert not (repo / "outputs" / "foreign").exists()


def test_patch_limits_of_a_project_come_from_its_config(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = ws.add("target", config=project_config())
    _foreign_config(ws, monkeypatch)

    def _inspect() -> Any:
        config.select_project(repo)
        return fs_ops.inspect_patch_limits("")

    limits = contextvars.copy_context().run(_inspect)

    assert limits["max_files_changed"] == fs_ops.DEFAULT_MAX_FILES_CHANGED


def test_without_project_the_env_var_still_wins(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    ws.add("target", config=project_config())
    _foreign_config(ws, monkeypatch)

    assert config.load_config()["llm"]["model"] == "foreign"
    assert fs_ops.inspect_patch_limits("")["max_files_changed"] == 1


def test_validating_the_project_id_does_not_look_for_python(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import featureflow.projects as projects

    ws.add("target", config=project_config())
    ws.add("other")

    def _unexpected(_self: Any) -> bool:
        raise AssertionError("has_python computed to validate an id")

    monkeypatch.setattr(projects.Project, "has_python", property(_unexpected))

    response = TestClient(app).get("/runs", params={"project": "target"})

    assert response.status_code == 200, response.text
