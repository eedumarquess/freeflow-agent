from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from typer.testing import CliRunner

import cli.main as cli_main
import featureflow.workflow.nodes as wf_nodes
from featureflow.artifacts import create_run_artifacts
from featureflow.github_pr import PullRequestError
from featureflow.storage import STATUS_FINALIZED, STATUS_WAITING_APPROVAL_FINAL, init_run, read_run, write_run
from featureflow.workflow.nodes import NodeContext, finalize_node
from web.api import app

PR = {"url": "https://github.com/acme/repo/pull/7", "branch": "agent/r", "base": "main"}


def _cfg_file(tmp_path: Path, outputs_dir: Path) -> Path:
    path = tmp_path / "featureflow.yaml"
    path.write_text(
        f"""
project:
  base_branch: "main"
runs:
  outputs_dir: "{outputs_dir.as_posix()}"
security:
  allowed_commands: []
  allowed_write_roots:
    - "{tmp_path.as_posix()}"
github:
  enabled: true
""".lstrip(),
        encoding="utf-8",
    )
    return path


def _cli_env(tmp_path: Path, monkeypatch) -> Path:
    outputs_dir = tmp_path / "outputs" / "runs"
    outputs_dir.mkdir(parents=True)
    monkeypatch.setenv("FEATUREFLOW_CONFIG_PATH", str(_cfg_file(tmp_path, outputs_dir)))
    monkeypatch.setattr(cli_main, "get_project_root", lambda: tmp_path)
    return outputs_dir


def test_cli_pr_prints_url(tmp_path: Path, monkeypatch) -> None:
    _cli_env(tmp_path, monkeypatch)
    seen: dict[str, Any] = {}

    def _publish(run_id: str, cfg: dict, repo_root: Path, outputs_dir: str, allowed_roots: list[str]) -> dict:
        seen["run_id"] = run_id
        return PR

    monkeypatch.setattr(cli_main, "publish_pull_request", _publish)
    result = CliRunner().invoke(cli_main.app, ["pr", "--run-id", "r1"])
    assert result.exit_code == 0, result.output
    assert PR["url"] in result.output
    assert seen["run_id"] == "r1"


def test_cli_pr_reports_errors(tmp_path: Path, monkeypatch) -> None:
    _cli_env(tmp_path, monkeypatch)

    def _publish(*_a: Any, **_k: Any) -> dict:
        raise PullRequestError("Run must be FINALIZED")

    monkeypatch.setattr(cli_main, "publish_pull_request", _publish)
    result = CliRunner().invoke(cli_main.app, ["pr", "--run-id", "r1"])
    assert result.exit_code == 1
    assert "FINALIZED" in result.output


def _api_env(tmp_path: Path, monkeypatch) -> Path:
    runs_dir = tmp_path / "outputs" / "runs"
    runs_dir.mkdir(parents=True)
    monkeypatch.setattr("web.api._runs_dir", lambda: runs_dir)
    monkeypatch.setattr("web.api._runs_dir_from_config", lambda: (runs_dir, str(runs_dir), [str(tmp_path)]))
    monkeypatch.setattr("web.api.load_config", lambda: {"github": {"enabled": True}})
    init_run("r1", {"story": "s"}, str(runs_dir), [str(tmp_path)])
    return runs_dir


def test_api_pr_success(tmp_path: Path, monkeypatch) -> None:
    _api_env(tmp_path, monkeypatch)
    monkeypatch.setattr("web.api.publish_pull_request", lambda *_a, **_k: PR)
    response = TestClient(app).post("/runs/r1/pr")
    assert response.status_code == 200, response.text
    assert response.json()["pr"]["url"] == PR["url"]


def test_api_pr_conflict(tmp_path: Path, monkeypatch) -> None:
    _api_env(tmp_path, monkeypatch)

    def _publish(*_a: Any, **_k: Any) -> dict:
        raise PullRequestError("Run must be FINALIZED")

    monkeypatch.setattr("web.api.publish_pull_request", _publish)
    response = TestClient(app).post("/runs/r1/pr")
    assert response.status_code == 409
    assert "FINALIZED" in response.json()["detail"]


def test_api_pr_missing_run(tmp_path: Path, monkeypatch) -> None:
    _api_env(tmp_path, monkeypatch)
    response = TestClient(app).post("/runs/nope/pr")
    assert response.status_code == 404


def _finalize_env(tmp_path: Path, auto_pr: bool) -> tuple[NodeContext, str]:
    outputs_dir = tmp_path / "outputs" / "runs"
    outputs_dir.mkdir(parents=True)
    cfg = {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": str(outputs_dir)},
        "security": {"allowed_commands": [], "allowed_write_roots": [str(tmp_path)]},
        "github": {"enabled": True, "auto_pr": auto_pr},
    }
    init_run("r1", {"story": "s"}, str(outputs_dir), [str(tmp_path)])
    create_run_artifacts("r1", str(outputs_dir), [str(tmp_path)])
    data = read_run("r1", str(outputs_dir))
    data["status"] = STATUS_WAITING_APPROVAL_FINAL
    write_run("r1", str(outputs_dir), data, [str(tmp_path)])
    ctx = NodeContext(cfg=cfg, repo_root=tmp_path, outputs_dir=str(outputs_dir), allowed_roots=[str(tmp_path)])
    return ctx, str(outputs_dir)


def test_finalize_auto_pr_publishes_after_finalized(tmp_path: Path, monkeypatch) -> None:
    ctx, outputs_dir = _finalize_env(tmp_path, auto_pr=True)
    statuses: list[str] = []

    def _publish(run_id: str, cfg: dict, repo_root: Path, outputs_dir_: str, allowed_roots: list[str]) -> dict:
        statuses.append(read_run(run_id, outputs_dir_)["status"])
        data = read_run(run_id, outputs_dir_)
        data["pr"] = PR
        write_run(run_id, outputs_dir_, data, allowed_roots)
        return PR

    monkeypatch.setattr(wf_nodes, "publish_pull_request", _publish)
    out = finalize_node(read_run("r1", outputs_dir), ctx)
    assert statuses == [STATUS_FINALIZED]
    assert out["status"] == STATUS_FINALIZED
    assert read_run("r1", outputs_dir)["pr"]["url"] == PR["url"]


def test_finalize_auto_pr_failure_does_not_fail_run(tmp_path: Path, monkeypatch) -> None:
    ctx, outputs_dir = _finalize_env(tmp_path, auto_pr=True)

    def _publish(*_a: Any, **_k: Any) -> dict:
        raise PullRequestError("git push failed: denied")

    monkeypatch.setattr(wf_nodes, "publish_pull_request", _publish)
    out = finalize_node(read_run("r1", outputs_dir), ctx)
    assert out["status"] == STATUS_FINALIZED
    data = read_run("r1", outputs_dir)
    assert "git push failed" in data["pr_error"]
    report = (Path(outputs_dir) / "r1" / "run-report.md").read_text(encoding="utf-8")
    assert "git push failed" in report


def test_finalize_without_auto_pr_does_not_publish(tmp_path: Path, monkeypatch) -> None:
    ctx, outputs_dir = _finalize_env(tmp_path, auto_pr=False)

    def _publish(*_a: Any, **_k: Any) -> dict:
        raise AssertionError("must not publish")

    monkeypatch.setattr(wf_nodes, "publish_pull_request", _publish)
    assert finalize_node(read_run("r1", outputs_dir), ctx)["status"] == STATUS_FINALIZED
