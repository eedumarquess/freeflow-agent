"""Phase 1, item 3 (docs/plano_interface_web.md): approving ``final`` through the API runs FINALIZE."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

import featureflow.workflow.nodes as wf_nodes
from featureflow.artifacts import PR_COMMENT_TEMPLATE, create_run_artifacts
from featureflow.storage import (
    STATUS_FAILED,
    STATUS_FINALIZED,
    STATUS_WAITING_APPROVAL_FINAL,
    init_run,
    read_run,
    write_run,
)
from web.api import app

from repo_option_support import make_target, target_config

RUN_ID = "run_api_final"
STORY = "Double the result of the calculator"
PR = {"url": "https://github.com/acme/repo/pull/7", "branch": f"agent/{RUN_ID}", "base": "main"}


def _run_waiting_final(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, github: dict | None = None) -> Path:
    """A real target repository with a run stopped at the FINAL gate; returns the run folder."""
    repo = make_target(tmp_path / "target")
    if github is not None:
        cfg = {**target_config(), "github": github}
        (repo / "featureflow.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(repo))
    monkeypatch.delenv("FEATUREFLOW_CONFIG_PATH", raising=False)

    outputs = repo / "outputs" / "runs"
    roots = [str(repo)]
    init_run(RUN_ID, {"story": STORY}, str(outputs), roots)
    create_run_artifacts(RUN_ID, str(outputs), roots)
    data = read_run(RUN_ID, str(outputs))
    data["status"] = STATUS_WAITING_APPROVAL_FINAL
    data["edits"] = {"applied_files": ["src/calc.py"], "branch_name": f"agent/{RUN_ID}"}
    data["applied_files"] = ["src/calc.py"]
    data["approvals_state"] = {"pending_gate": "final"}
    data["status_meta"] = {"last_node": "REVIEW"}
    write_run(RUN_ID, str(outputs), data, roots)
    return outputs / RUN_ID


def _decide(client: TestClient, approved: bool) -> Any:
    return client.post(f"/runs/{RUN_ID}/approve", json={"gate": "final", "approved": approved})


def _text(run_dir: Path, name: str) -> str:
    return (run_dir / name).read_text(encoding="utf-8")


def test_approving_final_writes_the_pr_comment_with_story_and_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _run_waiting_final(tmp_path, monkeypatch)

    response = _decide(TestClient(app), approved=True)

    assert response.status_code == 200, response.text
    comment = _text(run_dir, "pr-comment.md")
    assert STORY in comment
    assert "src/calc.py" in comment


def test_approving_final_adds_the_final_summary_to_the_run_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _run_waiting_final(tmp_path, monkeypatch)

    _decide(TestClient(app), approved=True)

    assert "## Final Summary" in _text(run_dir, "run-report.md")


def test_approving_final_answers_with_the_run_reread_after_finalize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_waiting_final(tmp_path, monkeypatch)

    body = _decide(TestClient(app), approved=True).json()

    assert body["decision"] == "approved"
    assert body["run"]["status"] == STATUS_FINALIZED
    assert body["run"]["status_meta"]["last_node"] == "FINALIZE"
    assert body["run"]["approvals"][-1]["gate"] == "final"
    assert body["run"]["approvals_state"]["pending_gate"] is None


def test_next_still_refuses_a_finalized_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run_waiting_final(tmp_path, monkeypatch)
    client = TestClient(app)
    _decide(client, approved=True)

    response = client.post(f"/runs/{RUN_ID}/next")

    assert response.status_code == 409


def test_rejecting_final_does_not_run_finalize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = _run_waiting_final(tmp_path, monkeypatch)

    response = _decide(TestClient(app), approved=False)

    assert response.status_code == 200, response.text
    assert response.json()["run"]["status"] == STATUS_FAILED
    assert _text(run_dir, "pr-comment.md") == PR_COMMENT_TEMPLATE
    assert "Final Summary" not in _text(run_dir, "run-report.md")


def test_auto_pr_publishes_exactly_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = _run_waiting_final(tmp_path, monkeypatch, github={"enabled": True, "auto_pr": True})
    published: list[str] = []

    def _publish(run_id: str, cfg: dict, repo_root: Path, outputs_dir: str, allowed_roots: list[str]) -> dict:
        published.append(read_run(run_id, outputs_dir)["status"])
        data = read_run(run_id, outputs_dir)
        data["pr"] = PR
        write_run(run_id, outputs_dir, data, allowed_roots)
        return PR

    monkeypatch.setattr(wf_nodes, "publish_pull_request", _publish)
    client = TestClient(app)

    response = _decide(client, approved=True)
    again = _decide(client, approved=True)
    advanced = client.post(f"/runs/{RUN_ID}/next")

    assert response.status_code == 200, response.text
    assert (again.status_code, advanced.status_code) == (409, 409)
    assert published == [STATUS_FINALIZED]
    assert response.json()["run"]["pr"]["url"] == PR["url"]
    assert read_run(RUN_ID, str(run_dir.parent))["pr"]["url"] == PR["url"]
