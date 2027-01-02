"""Repositories offered to the UI: discovery, status, run blockers and preparation."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import (
    get_allowed_commands,
    get_llm_config,
    get_tests_config,
    get_tool_root,
    load_config,
)
from .errors import CodedError
from .git_ops import get_dirty_files
from .github_pr import get_github_config
from .llm_settings import updated_llm_section, write_llm_settings
from .repo_init import CONFIG_FILENAME, find_venv_python, git_output, init_target_repo, venv_has_pytest
from .test_selection import IGNORED_DIRS
from .workflow.nodes import full_suite_command

PROJECTS_DIR_ENV_VAR = "FEATUREFLOW_PROJECTS_DIR"
MAX_DEPTH = 5


@dataclass(frozen=True)
class Project:
    id: str  # path relative to the projects folder, with "/"
    name: str
    path: Path

    @property
    def configured(self) -> bool:
        return (self.path / CONFIG_FILENAME).is_file()

    @property
    def has_python(self) -> bool:
        """Runs git: computed only when asked, never just to validate an id."""
        return bool(git_output(self.path, "ls-files", "*.py"))


def get_projects_dir() -> Path:
    configured = os.getenv(PROJECTS_DIR_ENV_VAR, "").strip()
    return Path(configured).resolve() if configured else get_tool_root().parents[1]


def discover_projects() -> list[Project]:
    """Git repositories under the projects folder, without entering one or following links."""
    base = get_projects_dir()
    found: list[Project] = []
    for current, dirs, _files in os.walk(base):
        folder = Path(current)
        parts = folder.relative_to(base).parts
        if parts and (folder / ".git").exists():
            found.append(Project(id="/".join(parts), name=folder.name, path=folder))
            dirs.clear()
        elif len(parts) >= MAX_DEPTH:
            dirs.clear()
        else:
            # resolve(): a link or a Windows junction (os.walk follows those) points elsewhere.
            dirs[:] = [
                name
                for name in dirs
                if not name.startswith(".") and name not in IGNORED_DIRS and (folder / name).resolve() == folder / name
            ]
    return sorted(found, key=lambda project: project.id)


# (projects folder, id) -> project already discovered: walking the folder takes most of a
# request, and the UI sends one every couple of seconds while work is running.
_discovered: dict[tuple[Path, str], Project] = {}


def find_project(project_id: str) -> Project:
    """The id is looked up in the discovered list: a path is never built from it."""
    base = get_projects_dir()
    known = _discovered.get((base, project_id))
    if known is not None and (known.path / ".git").exists():
        return known
    for project in discover_projects():
        _discovered[(base, project.id)] = project
        if project.id == project_id:
            return project
    raise CodedError("unknown_project", f"Unknown project: {project_id}", status=404)


def _project_config(project: Project) -> dict[str, Any] | None:
    if not project.configured:
        return None
    try:
        cfg = load_config(str(project.path / CONFIG_FILENAME))
        if not all(isinstance(cfg.get(key), dict) for key in ("project", "runs", "security")):
            raise ValueError("sections must be mappings")
    except (ValueError, TypeError, AttributeError, yaml.YAMLError) as exc:
        # The parser's message quotes lines of the file, which may hold an API key.
        raise CodedError("invalid_config", f"{CONFIG_FILENAME} of {project.id} is not valid") from exc
    return cfg


def _blockers(project: Project, cfg: dict[str, Any] | None, branch: str | None) -> list[dict[str, Any]]:
    blockers: list[dict[str, Any]] = []

    def _block(code: str, message: str, **extras: Any) -> None:
        blockers.append({"code": code, "message": message, **extras})

    if cfg is None:
        _block("not_configured", f"The project has no {CONFIG_FILENAME}")
    else:
        llm = get_llm_config(cfg)
        if not (llm["enabled"] and llm["generate_patch"]):
            _block("ai_disabled", "AI code generation is off (llm.enabled and llm.generate_patch)")
    if not git_output(project.path, "rev-parse", "--verify", "-q", "HEAD"):
        _block("no_commits", "The repository has no commit yet")
    if branch is None:
        _block("detached_head", "The repository has no active branch (detached HEAD)")
    elif branch.startswith("agent/"):
        _block("on_agent_branch", f"The active branch is a run's branch: {branch}")
    dirty = get_dirty_files(project.path)
    if dirty:
        _block("dirty", "The repository has uncommitted changes", files=dirty)
    return blockers


def project_status(project: Project) -> dict[str, Any]:
    branch = git_output(project.path, "symbolic-ref", "--short", "-q", "HEAD") or None
    status: dict[str, Any] = {
        "id": project.id,
        "branch": branch,
        "write_roots": [],
        "test_command": None,
        "llm": None,
        "github_enabled": False,
    }
    cfg = _project_config(project)
    if cfg is not None:
        llm = get_llm_config(cfg)
        command = full_suite_command(get_allowed_commands(cfg), get_tests_config(cfg)["command"])
        status["write_roots"] = list(cfg["security"].get("allowed_write_roots") or [])
        status["test_command"] = command
        # Chosen fields only: the section may hold a key or a URL with credentials.
        status["llm"] = {
            "enabled": llm["enabled"],
            "provider": llm["provider"],
            "model": llm["model"],
            "has_api_key": bool(llm["api_key"]),
        }
        status["github_enabled"] = get_github_config(cfg)["enabled"]
        python = find_venv_python(project.path)
        if python is not None and command[0] == str(python) and not venv_has_pytest(python):
            status["test_env_warning"] = "pytest_missing"
    status["blockers"] = _blockers(project, cfg, branch)
    return status


def start_point_for_new_run(project: Project) -> dict[str, str]:
    """Where a run starts from; refuses with the first blocker."""
    status = project_status(project)
    if status["blockers"]:
        first = dict(status["blockers"][0])
        raise CodedError(first.pop("code"), first.pop("message"), **first)
    return {"branch": status["branch"], "commit": git_output(project.path, "rev-parse", "HEAD")}


def prepare_project(project: Project, provider: str, model: str) -> None:
    """``init`` plus the chosen AI. An existing config is never overwritten."""
    already = CodedError("already_configured", f"The project already has a {CONFIG_FILENAME}")
    if (project.path / CONFIG_FILENAME).exists():
        raise already
    example = get_tool_root() / "featureflow.yaml.example"
    example_llm = (yaml.safe_load(example.read_text(encoding="utf-8")) or {}).get("llm") or {}
    updated_llm_section(example_llm, enabled=True, provider=provider, model=model)  # refuse before writing
    if init_target_repo(project.path, example) is None:
        raise already
    write_llm_settings(project.path, enabled=True, provider=provider, model=model)
