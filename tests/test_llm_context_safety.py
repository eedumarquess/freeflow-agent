from __future__ import annotations

import json
import subprocess
from pathlib import Path

from featureflow.artifacts import create_run_artifacts
from featureflow.storage import init_run, read_run
from featureflow.workflow.nodes import NodeContext, load_context_node


def _load_context(repo: Path) -> dict:
    outputs_dir = repo / "outputs" / "runs"
    outputs_dir.mkdir(parents=True)
    cfg = {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": outputs_dir.as_posix()},
        "security": {"allowed_commands": [], "allowed_write_roots": [repo.as_posix()]},
    }
    init_run("run_ctx", {"story": "s"}, str(outputs_dir), [str(repo)])
    create_run_artifacts("run_ctx", str(outputs_dir), [str(repo)])
    ctx = NodeContext(cfg=cfg, repo_root=repo, outputs_dir=str(outputs_dir), allowed_roots=[str(repo)])
    load_context_node(read_run("run_ctx", str(outputs_dir)), ctx)
    return read_run("run_ctx", str(outputs_dir))


def _touch(path: Path, content: str = "x\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_config_with_api_key_never_enters_the_run_context(tmp_path: Path) -> None:
    _touch(tmp_path / "featureflow.yaml", "llm:\n  api_key: sk-super-secret\n")

    run_data = _load_context(tmp_path)

    assert "sk-super-secret" not in json.dumps(run_data)


def test_repo_tree_respects_gitignore(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _touch(tmp_path / ".gitignore", ".mypy_cache/\noutputs/\n")
    _touch(tmp_path / ".mypy_cache" / "cache.json")
    _touch(tmp_path / "pkg" / "ação.py")

    tree = _load_context(tmp_path)["context"]["repo_tree"]

    assert tree == [".gitignore", "pkg/ação.py"]


def test_repo_tree_without_git_skips_caches_and_dependencies(tmp_path: Path) -> None:
    for folder in (".mypy_cache", ".ruff_cache", ".venv", "node_modules"):
        _touch(tmp_path / folder / "junk.py")
    _touch(tmp_path / "pkg" / "mod.py")

    tree = _load_context(tmp_path)["context"]["repo_tree"]

    assert [path for path in tree if not path.startswith("outputs/")] == ["pkg/mod.py"]
