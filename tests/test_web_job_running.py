"""Phase 3, items 1 and 2 (change-request tela-3-execucao): 409 ``job_running`` while a job runs."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import featureflow.storage as storage
from jobs_support import (
    VALID_FIELDS,
    Jobs,
    NodeGate,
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
from project_api_support import Workspace, assert_error, isolate
from repo_option_support import run_ids
from web.api import app

BUSY = "group/alpha"
OTHER = "beta"


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Jobs]:
    yield from job_threads_fixture(monkeypatch)


@dataclass
class Busy:
    client: TestClient
    alpha: Path
    beta: Path
    run_id: str  # the run being worked on, in alpha
    gate: NodeGate
    seeded: list[str]  # every run folder of alpha

    def assert_refused(self, response: Any) -> None:
        body = assert_error(response, 409, "job_running")
        assert body["project"] == BUSY
        assert body["run_id"] == self.run_id

    def assert_alpha_untouched(self) -> None:
        assert run_ids(self.alpha) == self.seeded
        assert read(self.alpha, "run_plan")["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
        assert read(self.alpha, "run_plan")["approvals"] == []
        assert read(self.alpha, "run_stopped")["status"] == storage.STATUS_APPROVED_PLAN


@pytest.fixture
def busy(ws: Workspace, jobs: Jobs) -> Busy:
    alpha = passing_project(ws, BUSY)
    beta = passing_project(ws, OTHER)
    for repo in (alpha, beta):
        seed_run(repo, "run_plan", storage.STATUS_WAITING_APPROVAL_PLAN, "plan")
        seed_run(repo, "run_stopped", storage.STATUS_APPROVED_PLAN)
    gate = jobs.gate("load_context_node", alpha)
    client = TestClient(app)
    run_id = accepted(create_background(client, BUSY))["run"]["run_id"]
    gate.wait_entered()
    return Busy(client, alpha, beta, run_id, gate, run_ids(alpha))


def _params(project: str = BUSY) -> dict[str, str]:
    return {"project": project}


def _mutations(busy: Busy) -> dict[str, Any]:
    client = busy.client
    return {
        "init": lambda: client.post(
            "/projects/init", params=_params(), json={"provider": "ollama", "model": "qwen2.5:7b"}
        ),
        "llm": lambda: client.put(
            "/projects/llm", params=_params(), json={"enabled": False, "provider": "ollama", "model": "qwen2.5:7b"}
        ),
        "change-request": lambda: client.put("/runs/run_plan/change-request", params=_params(), json=VALID_FIELDS),
        "pr": lambda: client.post("/runs/run_plan/pr", params=_params()),
        "reject": lambda: decide(client, "run_plan", "plan", False, project=BUSY, background=False),
        "reject-background": lambda: decide(client, "run_plan", "plan", False, project=BUSY),
        "create": lambda: client.post("/runs", params=_params(), json={"story": "Another one"}),
        "create-background": lambda: create_background(client, BUSY),
        "approve": lambda: decide(client, "run_plan", "plan", project=BUSY, background=False),
        "approve-background": lambda: decide(client, "run_plan", "plan", project=BUSY),
        "next": lambda: run_next(client, "run_stopped", project=BUSY, background=False),
        "next-background": lambda: run_next(client, "run_stopped", project=BUSY),
    }


@pytest.mark.parametrize(
    "route",
    [
        "init",
        "llm",
        "change-request",
        "pr",
        "reject",
        "reject-background",
        "create",
        "create-background",
        "approve",
        "approve-background",
        "next",
        "next-background",
    ],
)
def test_the_busy_project_refuses_writes(busy: Busy, route: str) -> None:
    config_before = (busy.alpha / "featureflow.yaml").read_bytes()

    busy.assert_refused(_mutations(busy)[route]())

    busy.assert_alpha_untouched()
    assert (busy.alpha / "featureflow.yaml").read_bytes() == config_before


def test_reads_are_never_refused(busy: Busy) -> None:
    for path in (
        "/runs",
        "/runs/run_plan",
        "/runs/run_plan/graph",
        "/runs/run_plan/metrics",
        "/runs/run_plan/artifacts/change-request.md",
        "/runs/run_plan/change-request",
        "/runs/run_plan/activity",
        "/projects/status",
        "/projects",
    ):
        response = busy.client.get(path, params=_params())
        assert response.status_code == 200, f"{path}: {response.text}"


def test_activity_is_keyed_by_project_and_run(busy: Busy) -> None:
    assert activity(busy.client, busy.run_id, BUSY)["running"] is True
    assert activity(busy.client, busy.run_id, OTHER)["running"] is False
    assert activity(busy.client, "run_plan", BUSY)["running"] is False


def test_another_project_keeps_its_synchronous_routes(busy: Busy) -> None:
    client = busy.client
    llm = client.put(
        "/projects/llm", params=_params(OTHER), json={"enabled": True, "provider": "ollama", "model": "qwen3:8b"}
    )
    assert llm.status_code == 200, llm.text

    edited = client.put("/runs/run_plan/change-request", params=_params(OTHER), json=VALID_FIELDS)
    assert edited.status_code == 200, edited.text

    approved = decide(client, "run_plan", "plan", project=OTHER, background=False)
    assert approved.status_code == 200, approved.text

    advanced = run_next(client, "run_stopped", project=OTHER, background=False)
    assert advanced.status_code == 200, advanced.text

    created = client.post("/runs", params=_params(OTHER), json={"story": "Double the result"})
    assert created.status_code == 200, created.text

    published = client.post("/runs/run_plan/pr", params=_params(OTHER))
    assert published.json().get("code") != "job_running", published.text


def test_another_project_cannot_start_background_work(busy: Busy) -> None:
    client = busy.client

    busy.assert_refused(create_background(client, OTHER))
    busy.assert_refused(decide(client, "run_plan", "plan", project=OTHER))
    busy.assert_refused(run_next(client, "run_stopped", project=OTHER))

    assert run_ids(busy.beta) == ["run_plan", "run_stopped"]
    assert read(busy.beta, "run_plan")["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
    assert read(busy.beta, "run_plan")["approvals"] == []


def test_the_routes_work_again_once_the_job_ends(busy: Busy) -> None:
    busy.gate.release.set()
    wait_idle(busy.client, busy.run_id, BUSY)

    accepted(decide(busy.client, "run_plan", "plan", project=BUSY))
    wait_idle(busy.client, "run_plan", BUSY)
