"""Phase 3, items 1 and 2 (change-request tela-3-execucao): ``background=true`` and ``/activity``."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import featureflow.storage as storage
import featureflow.workflow.nodes as wf_nodes
from jobs_support import (
    PASSING_FILES,
    Jobs,
    accepted,
    activity,
    create_background,
    decide,
    job_threads_fixture,
    passing_project,
    read,
    run_next,
    seed_run,
    wait_idle,
)
from project_api_support import Workspace, assert_error, isolate, project_config
from repo_option_support import run_ids, write_files
from web.api import app

STORY = "Double the result"
IDLE = {"running": False, "node": None, "node_started_at": None, "started_at": None, "error": None}


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Jobs]:
    yield from job_threads_fixture(monkeypatch)


def _gates_approved(data: dict[str, Any]) -> list[str]:
    return [item["gate"] for item in data.get("approvals") or []]


def _created_and_waiting_plan(client: TestClient) -> str:
    run_id = accepted(create_background(client))["run"]["run_id"]
    wait_idle(client, run_id, "target")
    return run_id


# --- GET /runs/{id}/activity --------------------------------------------------


def test_activity_of_an_unknown_run_is_idle(ws: Workspace) -> None:
    passing_project(ws)

    assert activity(TestClient(app), "run_nobody", "target") == IDLE


def test_activity_shows_the_running_step_without_reading_run_json(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    gate = jobs.gate("load_context_node", repo)
    client = TestClient(app)
    run_id = accepted(create_background(client))["run"]["run_id"]
    gate.wait_entered()

    assert client.get(f"/runs/{run_id}", params={"project": "target"}).status_code == 200
    run_file = repo / "outputs" / "runs" / run_id / "run.json"
    saved = run_file.read_bytes()
    run_file.write_bytes(b"{ being written")
    try:
        current = activity(client, run_id, "target")
    finally:
        run_file.write_bytes(saved)

    assert current["running"] is True
    assert current["node"] == "LOAD_CONTEXT"
    assert current["error"] is None
    assert datetime.fromisoformat(current["started_at"].replace("Z", "+00:00"))
    assert datetime.fromisoformat(current["node_started_at"].replace("Z", "+00:00"))

    gate.release.set()
    done = wait_idle(client, run_id, "target")
    assert done["error"] is None


def test_activity_follows_the_step(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    gate = jobs.gate("plan_node", repo)
    client = TestClient(app)
    run_id = accepted(create_background(client))["run"]["run_id"]
    gate.wait_entered()

    assert activity(client, run_id, "target")["node"] == "PLAN"


def test_a_failing_work_shows_in_activity_and_in_the_server_log(
    ws: Workspace, jobs: Jobs, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repo = passing_project(ws)
    client = TestClient(app)
    original = wf_nodes.load_context_node

    def _explode(_data: dict[str, Any], _ctx: Any) -> dict[str, Any]:
        raise RuntimeError("boom")

    monkeypatch.setattr(wf_nodes, "load_context_node", _explode)
    with caplog.at_level(logging.ERROR):
        run_id = accepted(create_background(client))["run"]["run_id"]
        done = wait_idle(client, run_id, "target")

    assert done["error"] == "RuntimeError: boom"
    assert any(record.exc_info and record.exc_info[0] is RuntimeError for record in caplog.records)
    assert read(repo, run_id)["status"] == storage.STATUS_CREATED

    # The slot is free, and new work on the same run clears the old error.
    monkeypatch.setattr(wf_nodes, "load_context_node", original)
    accepted(run_next(client, run_id))
    assert wait_idle(client, run_id, "target")["error"] is None
    assert read(repo, run_id)["status"] == storage.STATUS_WAITING_APPROVAL_PLAN


def test_a_long_error_is_cut_at_500_characters(
    ws: Workspace, jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    passing_project(ws)
    client = TestClient(app)

    def _explode(_data: dict[str, Any], _ctx: Any) -> dict[str, Any]:
        raise ValueError("x" * 2000)

    monkeypatch.setattr(wf_nodes, "load_context_node", _explode)
    run_id = accepted(create_background(client))["run"]["run_id"]

    error = wait_idle(client, run_id, "target")["error"]
    assert error.startswith("ValueError: xxx")
    assert len(error) == 500


# --- POST /runs?background=true -----------------------------------------------


def test_background_create_answers_with_the_prepared_run(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    gate = jobs.gate("load_context_node", repo)
    client = TestClient(app)

    body = accepted(create_background(client))

    run = body["run"]
    run_id = run["run_id"]
    assert run["status"] == storage.STATUS_CREATED
    assert run["inputs"]["story"] == STORY
    assert run["start_point"]["branch"] == "main"
    assert run["approvals_state"]["pending_gate"] is None
    assert (repo / "outputs" / "runs" / run_id / "change-request.md").is_file()

    gate.wait_entered()
    gate.release.set()
    wait_idle(client, run_id, "target")
    data = read(repo, run_id)
    assert data["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
    assert _gates_approved(data) == []
    assert run_ids(ws.decoy) == []


def test_background_create_keeps_the_blockers_and_frees_the_slot(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    write_files(repo, {"loose.txt": "not committed"})
    client = TestClient(app)

    assert_error(create_background(client), 409, "dirty")
    assert run_ids(repo) == []

    (repo / "loose.txt").unlink()
    _created_and_waiting_plan(client)


def test_background_create_without_a_project(ws: Workspace, jobs: Jobs, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = passing_project(ws)
    monkeypatch.setenv("FEATUREFLOW_REPO", str(repo))
    client = TestClient(app)

    run_id = accepted(create_background(client, project=None))["run"]["run_id"]

    wait_idle(client, run_id)
    assert read(repo, run_id)["status"] == storage.STATUS_WAITING_APPROVAL_PLAN


# --- approve and next in the background ---------------------------------------


def test_each_gate_stops_at_the_next_one_and_final_runs_finalize(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    client = TestClient(app)
    run_id = _created_and_waiting_plan(client)
    run_dir = repo / "outputs" / "runs" / run_id

    body = accepted(decide(client, run_id, "plan"))
    assert body["decision"] == "approved"
    assert "note" in body
    assert body["run"]["status"] == storage.STATUS_APPROVED_PLAN
    wait_idle(client, run_id, "target")
    data = read(repo, run_id)
    assert data["status"] == storage.STATUS_WAITING_APPROVAL_PATCH
    assert _gates_approved(data) == ["plan"]

    body = accepted(decide(client, run_id, "patch"))
    assert body["run"]["status"] == storage.STATUS_APPROVED_PATCH
    wait_idle(client, run_id, "target")
    data = read(repo, run_id)
    assert data["status"] == storage.STATUS_WAITING_APPROVAL_FINAL, data.get("test_results")
    assert data["test_results"]["exit_code"] == 0
    assert _gates_approved(data) == ["plan", "patch"]

    body = accepted(decide(client, run_id, "final"))
    assert body["run"]["status"] == storage.STATUS_FINALIZED
    assert wait_idle(client, run_id, "target")["error"] is None
    assert STORY in (run_dir / "pr-comment.md").read_text(encoding="utf-8")
    assert "## Final Summary" in (run_dir / "run-report.md").read_text(encoding="utf-8")
    assert _gates_approved(read(repo, run_id)) == ["plan", "patch", "final"]


def test_rejecting_stays_synchronous(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    seed_run(repo, "run_plan", storage.STATUS_WAITING_APPROVAL_PLAN, "plan")
    client = TestClient(app)

    response = decide(client, "run_plan", "plan", approved=False)

    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "rejected"
    assert response.json()["run"]["status"] == storage.STATUS_FAILED
    assert activity(client, "run_plan", "target")["running"] is False


def test_an_invalid_config_fails_before_the_gate_is_approved(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    client = TestClient(app, raise_server_exceptions=False)
    run_id = _created_and_waiting_plan(client)
    config_file = repo / "featureflow.yaml"
    valid = config_file.read_bytes()
    config_file.write_bytes(b"project: [\n")

    response = decide(client, run_id, "plan")

    assert response.status_code >= 400, response.text
    data = read(repo, run_id)
    assert data["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
    assert _gates_approved(data) == []

    config_file.write_bytes(valid)
    accepted(decide(client, run_id, "plan"))
    wait_idle(client, run_id, "target")


@pytest.mark.parametrize(
    ("run_id", "gate", "expected"),
    [("run_plan", "patch", 409), ("run_missing", "plan", 404)],
)
def test_a_refused_background_approval_frees_the_slot(
    ws: Workspace, jobs: Jobs, run_id: str, gate: str, expected: int
) -> None:
    repo = passing_project(ws)
    seed_run(repo, "run_plan", storage.STATUS_WAITING_APPROVAL_PLAN, "plan")
    client = TestClient(app)

    response = decide(client, run_id, gate)

    assert response.status_code == expected, response.text
    assert _gates_approved(read(repo, "run_plan")) == []
    accepted(decide(client, "run_plan", "plan"))
    wait_idle(client, "run_plan", "target")


def test_background_next_resumes_an_interrupted_run_and_stops_at_the_gate(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    seed_run(repo, "run_stopped", storage.STATUS_APPROVED_PLAN)
    client = TestClient(app)

    body = accepted(run_next(client, "run_stopped"))

    assert body["run"]["run_id"] == "run_stopped"
    wait_idle(client, "run_stopped", "target")
    data = read(repo, "run_stopped")
    assert data["status"] == storage.STATUS_WAITING_APPROVAL_PATCH
    assert _gates_approved(data) == []


@pytest.mark.parametrize(
    ("status", "gate", "expected"),
    [
        (storage.STATUS_WAITING_APPROVAL_PLAN, "plan", 409),
        (storage.STATUS_WAITING_APPROVAL_PATCH, "patch", 409),
        (storage.STATUS_WAITING_APPROVAL_FINAL, "final", 409),
        (storage.STATUS_FAILED, None, 409),
        (storage.STATUS_FINALIZED, None, 409),
        (None, None, 404),
    ],
)
def test_background_next_keeps_todays_refusals(
    ws: Workspace, jobs: Jobs, status: str | None, gate: str | None, expected: int
) -> None:
    repo = ws.add("target", config=project_config(), files=PASSING_FILES)
    if status:
        seed_run(repo, "run_refused", status, gate)
    seed_run(repo, "run_ok", storage.STATUS_APPROVED_PLAN)
    client = TestClient(app)

    response = run_next(client, "run_refused")

    assert response.status_code == expected, response.text
    if status:
        data = read(repo, "run_refused")
        assert data["status"] == status
        assert _gates_approved(data) == []
    accepted(run_next(client, "run_ok"))
    wait_idle(client, "run_ok", "target")
