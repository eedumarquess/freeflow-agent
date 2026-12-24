"""Shared setup for the "LLM patch in the workflow" tests (change-request fase2, S1-S16).

Everything lives under ``tmp_path``: the target repository (a real git repo), the run
outputs and the config file. Nothing here reaches the network or the real repository.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

import cli.main as cli_main
import featureflow.fs_ops as fs_ops
import featureflow.llm.service as llm_service
from featureflow.artifacts import create_run_artifacts
from featureflow.storage import init_run, read_run, write_run

CHANGE_REQUEST = """# Change Request

## Objective
- Double the result

## Scope
- calc module

## Out-of-scope
- Everything else

## Likely Files
- `src/calc.py`

## Done Criteria
- Tests pass

## Risks
- Low
"""

TEST_PLAN = "# Test Plan\n\n## Manual Validation\n- none\n"

CALC_BEFORE = "def double(x):\n    return x\n"
CALC_AFTER = "def double(x):\n    return x * 2\n"

SAMPLE_PATCH = """--- a/src/calc.py
+++ b/src/calc.py
@@ -1,2 +1,2 @@
 def double(x):
-    return x
+    return x * 2
"""


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", check=True
    )
    return result.stdout


@dataclass
class Project:
    root: Path  # tmp_path
    repo: Path  # target git repository
    outputs: Path
    cfg_path: Path
    cfg: dict[str, Any]

    @property
    def roots(self) -> list[str]:
        return [str(self.root)]

    def run_dir(self, run_id: str) -> Path:
        return self.outputs / run_id

    def data(self, run_id: str) -> dict[str, Any]:
        return read_run(run_id, str(self.outputs))

    def report(self, run_id: str) -> str:
        return (self.run_dir(run_id) / "run-report.md").read_text(encoding="utf-8")

    def new_run(self, run_id: str, *, mode: str | None = None, **fields: Any) -> str:
        """Run with a valid plan; ``fields`` override run.json keys (status, edits, ...)."""
        inputs = {"story": "Double the result"}
        if mode:
            inputs["mode"] = mode
        init_run(run_id, inputs, str(self.outputs), self.roots)
        create_run_artifacts(run_id, str(self.outputs), self.roots)
        (self.run_dir(run_id) / "change-request.md").write_text(CHANGE_REQUEST, encoding="utf-8")
        data = self.data(run_id)
        data["plan"] = {"change_request_md": CHANGE_REQUEST, "test_plan_md": TEST_PLAN}
        data.update(fields)
        write_run(run_id, str(self.outputs), data, self.roots)
        return run_id


def make_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **llm: Any) -> Project:
    """``llm`` overrides the llm config section (enabled by default, generate_patch unset)."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "calc.py").write_bytes(CALC_BEFORE.encode("utf-8"))
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "initial")

    outputs = tmp_path / "outputs" / "runs"
    outputs.mkdir(parents=True)
    cfg: dict[str, Any] = {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": outputs.as_posix(), "max_iters": 2, "timeout_seconds": 60},
        "security": {
            "allowed_commands": [["python", "-m", "pytest", "-q"]],
            "allowed_write_roots": [tmp_path.as_posix()],
            "fs_ops": {"max_file_bytes": 524288, "max_diff_lines": 800, "max_files_changed": 20},
        },
        "llm": {"enabled": True, "provider": "openai", "model": "base-model", "api_key": "test-key", **llm},
    }
    cfg_path = tmp_path / "featureflow.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")

    monkeypatch.setenv("FEATUREFLOW_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(cli_main, "get_project_root", lambda: repo)
    monkeypatch.setattr(fs_ops, "get_project_root", lambda: repo)

    def _no_network(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a test reached the real LLM layer")

    monkeypatch.setattr(llm_service, "_invoke_llm", _no_network)
    return Project(root=tmp_path, repo=repo, outputs=outputs, cfg_path=cfg_path, cfg=cfg)
