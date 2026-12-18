from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

import cli.main as cli_main
from featureflow.storage import read_run
from web.api import app


def _write_cfg(path: Path, outputs_dir: Path, allowed_root: Path) -> None:
    path.write_text(
        f"""
project:
  base_branch: "main"
runs:
  outputs_dir: "{outputs_dir.as_posix()}"
  max_iters: 2
  timeout_seconds: 60
security:
  allowed_commands: []
  allowed_write_roots:
    - "{allowed_root.as_posix()}"
""".lstrip(),
        encoding="utf-8",
    )


def _cli_env(tmp_path: Path, monkeypatch, run_id: str) -> Path:
    outputs_dir = tmp_path / "outputs" / "runs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "featureflow.yaml"
    _write_cfg(cfg_path, outputs_dir, tmp_path)
    monkeypatch.setenv("FEATUREFLOW_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(cli_main, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(cli_main, "generate_run_id", lambda: run_id)
    monkeypatch.setattr(cli_main, "advance_until_pause_or_end", lambda *_a, **_k: None)
    return outputs_dir


def test_cli_run_stores_mode(tmp_path: Path, monkeypatch) -> None:
    outputs_dir = _cli_env(tmp_path, monkeypatch, "run_mode_cli")
    result = CliRunner().invoke(cli_main.app, ["run", "Story", "--mode", "cheap"])
    assert result.exit_code == 0, result.output
    assert read_run("run_mode_cli", str(outputs_dir))["inputs"]["mode"] == "cheap"


def test_cli_run_without_mode_does_not_store_one(tmp_path: Path, monkeypatch) -> None:
    outputs_dir = _cli_env(tmp_path, monkeypatch, "run_mode_none")
    result = CliRunner().invoke(cli_main.app, ["run", "Story"])
    assert result.exit_code == 0, result.output
    assert "mode" not in read_run("run_mode_none", str(outputs_dir))["inputs"]


def test_cli_run_rejects_unknown_mode(tmp_path: Path, monkeypatch) -> None:
    _cli_env(tmp_path, monkeypatch, "run_mode_bad")
    result = CliRunner().invoke(cli_main.app, ["run", "Story", "--mode", "turbo"])
    assert result.exit_code != 0
    assert "cheap" in result.output


def _api_env(tmp_path: Path, monkeypatch, run_id: str) -> Path:
    runs_dir = tmp_path / "outputs" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr("web.api._runs_dir_from_config", lambda: (runs_dir, str(runs_dir), [str(tmp_path)]))
    monkeypatch.setattr("web.api.generate_run_id", lambda: run_id)
    monkeypatch.setattr("web.api.advance_until_pause_or_end", lambda *_a, **_k: None)
    monkeypatch.setattr("web.api._metrics_for_run", lambda *_a, **_k: {"summary": {}})
    return runs_dir


def test_api_create_run_with_mode(tmp_path: Path, monkeypatch) -> None:
    runs_dir = _api_env(tmp_path, monkeypatch, "run_mode_api")
    response = TestClient(app).post("/runs", json={"story": "S", "mode": "premium"})
    assert response.status_code == 200, response.text
    assert read_run("run_mode_api", str(runs_dir))["inputs"]["mode"] == "premium"


def test_api_create_run_rejects_unknown_mode(tmp_path: Path, monkeypatch) -> None:
    _api_env(tmp_path, monkeypatch, "run_mode_api_bad")
    response = TestClient(app).post("/runs", json={"story": "S", "mode": "turbo"})
    assert response.status_code == 422
