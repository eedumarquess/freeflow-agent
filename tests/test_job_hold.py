"""Phase 3: a synchronous request that writes keeps background work off its repository until it ends."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import featureflow.storage as storage
from jobs_support import (
    TIMEOUT,
    Jobs,
    accepted,
    create_background,
    job_threads_fixture,
    passing_project,
    run_next,
    seed_run,
    wait_idle,
)
from project_api_support import Workspace, assert_error, isolate
from repo_option_support import run_ids
from web.api import app


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Jobs]:
    yield from job_threads_fixture(monkeypatch)


def test_no_background_work_starts_while_a_synchronous_request_writes(ws: Workspace, jobs: Jobs) -> None:
    alpha = passing_project(ws, "alpha")
    beta = passing_project(ws, "beta")
    seed_run(alpha, "run_stopped", storage.STATUS_APPROVED_PLAN)
    gate = jobs.gate("propose_changes_node", alpha)
    client = TestClient(app)

    with ThreadPoolExecutor(max_workers=1) as pool:
        synchronous = pool.submit(run_next, TestClient(app), "run_stopped", project="alpha", background=False)
        try:
            gate.wait_entered()

            body = assert_error(create_background(client, "alpha"), 409, "job_running")
            assert (body["project"], body["run_id"]) == ("alpha", "run_stopped")
            assert run_ids(alpha) == ["run_stopped"]

            # Only the repository being written is held.
            other = accepted(create_background(client, "beta"))["run"]["run_id"]
            wait_idle(client, other, "beta")
            assert run_ids(beta) == [other]
        finally:
            gate.release.set()
        assert synchronous.result(TIMEOUT).status_code == 200

    run_id = accepted(create_background(client, "alpha"))["run"]["run_id"]
    wait_idle(client, run_id, "alpha")


def test_a_refused_synchronous_request_does_not_keep_the_hold(ws: Workspace, jobs: Jobs) -> None:
    repo = passing_project(ws)
    seed_run(repo, "run_plan", storage.STATUS_WAITING_APPROVAL_PLAN, "plan")
    client = TestClient(app)

    assert run_next(client, "run_plan", background=False).status_code == 409

    run_id = accepted(create_background(client))["run"]["run_id"]
    wait_idle(client, run_id, "target")
