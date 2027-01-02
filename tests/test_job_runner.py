"""Phase 3, item 1 (change-request tela-3-execucao): ``web.jobs.JobRunner``, one job at a time."""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import featureflow.config as config
from featureflow.errors import CodedError
from jobs_support import TIMEOUT, Jobs, job_threads_fixture, require_jobs


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Jobs]:
    yield from job_threads_fixture(monkeypatch)


@pytest.fixture
def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base = tmp_path.resolve() / "projects"
    (base / "group" / "alpha").mkdir(parents=True)
    (base / "beta").mkdir()
    monkeypatch.setenv("FEATUREFLOW_PROJECTS_DIR", str(base))
    return base


def _runner() -> Any:
    return require_jobs().JobRunner()


def _hold(jobs: Jobs, runner: Any, root: Path, run_id: str) -> threading.Event:
    """Start a job that stays running until the returned event is set (or the test ends)."""
    started, release = threading.Event(), jobs.event()

    def _work(_on_node: Callable[[str], None]) -> None:
        started.set()
        release.wait(TIMEOUT)

    runner.start(root, run_id, lambda: None, _work)
    assert started.wait(TIMEOUT), "the work never started"
    return release


def _start_when_free(runner: Any, root: Path, run_id: str) -> None:
    """The slot is released right after ``work`` ends; retry for that instant only."""
    done = threading.Event()
    for _ in range(int(TIMEOUT / 0.05)):
        try:
            runner.start(root, run_id, lambda: None, lambda _on_node: done.set())
            break
        except CodedError:
            time.sleep(0.05)
    assert done.wait(TIMEOUT), "the slot was never released"


def test_prepare_runs_in_the_caller_and_work_in_a_daemon_thread(jobs: Jobs, projects: Path) -> None:
    runner = _runner()
    seen: dict[str, Any] = {}
    finished = threading.Event()

    def _prepare() -> str:
        seen["prepare"] = threading.current_thread()
        return "prepared"

    def _work(on_node: Callable[[str], None]) -> None:
        on_node("PLAN")  # the callback must be usable from the work
        seen["work"] = threading.current_thread()
        finished.set()

    result = runner.start(projects / "beta", "run_1", _prepare, _work)

    assert result == "prepared"
    assert finished.wait(TIMEOUT)
    assert seen["prepare"] is threading.current_thread()
    assert seen["work"] is not threading.current_thread()
    assert seen["work"].daemon is True


def test_a_busy_slot_refuses_without_running_prepare_or_work(jobs: Jobs, projects: Path) -> None:
    runner = _runner()
    _hold(jobs, runner, projects / "group" / "alpha", "run_alpha")
    calls: list[str] = []

    with pytest.raises(CodedError) as refusal:
        runner.start(
            projects / "beta",
            "run_beta",
            lambda: calls.append("prepare"),
            lambda _on_node: calls.append("work"),
        )

    assert refusal.value.code == "job_running"
    assert refusal.value.status == 409
    assert refusal.value.detail
    assert refusal.value.extras["project"] == "group/alpha"
    assert refusal.value.extras["run_id"] == "run_alpha"
    assert calls == []


def test_a_job_outside_the_projects_folder_has_no_project_id(jobs: Jobs, projects: Path) -> None:
    runner = _runner()
    outside = projects.parent / "elsewhere"
    outside.mkdir()
    _hold(jobs, runner, outside, "run_out")

    with pytest.raises(CodedError) as refusal:
        runner.start(projects / "beta", "run_beta", lambda: None, lambda _on_node: None)

    assert refusal.value.extras["project"] is None
    assert refusal.value.extras["run_id"] == "run_out"


def test_the_slot_is_free_again_after_the_work_ends(jobs: Jobs, projects: Path) -> None:
    runner = _runner()
    release = _hold(jobs, runner, projects / "beta", "run_1")

    release.set()

    _start_when_free(runner, projects / "beta", "run_2")


def test_a_failing_prepare_propagates_and_releases_the_slot(jobs: Jobs, projects: Path) -> None:
    runner = _runner()
    calls: list[str] = []

    def _prepare() -> None:
        raise ValueError("cannot prepare")

    with pytest.raises(ValueError, match="cannot prepare"):
        runner.start(projects / "beta", "run_1", _prepare, lambda _on_node: calls.append("work"))

    done = threading.Event()
    runner.start(projects / "beta", "run_2", lambda: None, lambda _on_node: done.set())
    assert done.wait(TIMEOUT)
    assert calls == []


def test_a_failing_work_releases_the_slot(jobs: Jobs, projects: Path) -> None:
    runner = _runner()
    raised = threading.Event()

    def _work(_on_node: Callable[[str], None]) -> None:
        raised.set()
        raise RuntimeError("boom")

    runner.start(projects / "beta", "run_1", lambda: None, _work)
    assert raised.wait(TIMEOUT)

    _start_when_free(runner, projects / "beta", "run_2")


def test_the_work_sees_the_project_of_the_request(jobs: Jobs, projects: Path) -> None:
    runner = _runner()
    seen: list[Path] = []
    finished = threading.Event()

    def _work(_on_node: Callable[[str], None]) -> None:
        seen.append(config.get_project_root())
        finished.set()

    def _request() -> None:
        config.select_project(projects / "group" / "alpha")
        runner.start(projects / "group" / "alpha", "run_1", lambda: None, _work)

    contextvars.copy_context().run(_request)  # the selection does not leak into this test

    assert finished.wait(TIMEOUT)
    assert seen == [projects / "group" / "alpha"]
