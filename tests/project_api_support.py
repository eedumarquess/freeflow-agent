"""Shared setup for the phase 2 tests (docs/plano_interface_web.md): projects and AI settings.

Everything lives under ``tmp_path``. ``FEATUREFLOW_PROJECTS_DIR`` points at a disposable folder
and ``FEATUREFLOW_REPO`` at a disposable decoy, so code that still ignores ``project`` cannot
reach a real repository of this machine. Nothing reaches the network or a model.
"""

from __future__ import annotations

import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

import featureflow.llm.service as llm_service
from llm_patch_support import CALC_BEFORE, git
from repo_option_support import commit_all, init_git, target_config, write_files

API_KEY_ENV_VARS = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY")
DEFAULT_FILES = {"src/calc.py": CALC_BEFORE, ".gitignore": "__pycache__/\n.venv/\nvenv/\n"}
OLLAMA_LLM = {"enabled": True, "generate_patch": True, "provider": "ollama", "model": "qwen2.5:7b"}


def project_config(llm: dict[str, Any] | None = None, **sections: Any) -> dict[str, Any]:
    """A valid config with the AI on (provider ollama); ``llm`` replaces the whole section."""
    cfg = target_config()
    cfg["llm"] = dict(OLLAMA_LLM if llm is None else llm)
    cfg.update(sections)
    return cfg


def exclude_freeflow_files(repo: Path) -> None:
    """What ``init`` does: freeflow's own files do not make the repository dirty."""
    exclude = repo / git(repo, "rev-parse", "--git-path", "info/exclude").strip()
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("outputs/\nfeatureflow.yaml\n", encoding="utf-8")


def head_commit(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


@dataclass
class Workspace:
    base: Path  # tmp_path
    projects: Path  # FEATUREFLOW_PROJECTS_DIR
    decoy: Path  # FEATUREFLOW_REPO: not a project, not configured

    def add(
        self,
        project_id: str,
        *,
        config: dict[str, Any] | str | None = None,
        files: dict[str, str] | None = None,
        commit: bool = True,
        branch: str = "main",
    ) -> Path:
        """A git repository under the projects folder; ``config`` becomes its featureflow.yaml."""
        return make_repo(self.projects / project_id, config=config, files=files, commit=commit, branch=branch)


def make_repo(
    path: Path,
    *,
    config: dict[str, Any] | str | None = None,
    files: dict[str, str] | None = None,
    commit: bool = True,
    branch: str = "main",
) -> Path:
    write_files(path, DEFAULT_FILES if files is None else files)
    path.mkdir(parents=True, exist_ok=True)
    init_git(path, branch)
    if commit:
        commit_all(path)
    exclude_freeflow_files(path)
    if config is not None:
        text = config if isinstance(config, str) else yaml.safe_dump(config, sort_keys=False)
        (path / "featureflow.yaml").write_bytes(text.encode("utf-8"))
    return path.resolve()


def isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Workspace:
    base = tmp_path.resolve()
    projects = base / "projects"
    decoy = base / "decoy"
    projects.mkdir()
    decoy.mkdir()
    monkeypatch.setenv("FEATUREFLOW_PROJECTS_DIR", str(projects))
    monkeypatch.setenv("FEATUREFLOW_REPO", str(decoy))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(base))
    monkeypatch.delenv("FEATUREFLOW_CONFIG_PATH", raising=False)
    for name in API_KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    def _no_llm(*_args: Any, **_kwargs: Any) -> Any:
        raise llm_service.LLMServiceError("no model in tests")

    def _no_network(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("network disabled in tests")

    def _no_ollama(*_args: Any, **_kwargs: Any) -> Any:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(llm_service, "_invoke_llm", _no_llm)
    monkeypatch.setattr(socket, "create_connection", _no_network)
    monkeypatch.setattr(urllib.request, "urlopen", _no_ollama)
    return Workspace(base=base, projects=projects, decoy=decoy)


def assert_error(response: Any, status: int, code: str) -> dict[str, Any]:
    """The error format of section 3: ``{"detail": "<text>", "code": "<code>", ...}``."""
    assert response.status_code == status, response.text
    body = response.json()
    assert body.get("code") == code, body
    assert isinstance(body.get("detail"), str) and body["detail"], body
    return body
