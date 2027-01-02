"""Shared setup for the phase 3 tests (docs/plano_interface_web.md): background work.

Background work is held with ``threading.Event``. Every wait has a timeout, so a test can fail
but never hang, and ``job_threads`` leaves no thread holding the server-wide job slot.
"""

from __future__ import annotations

import importlib
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import featureflow.storage as storage
import featureflow.workflow.nodes as wf_nodes
from featureflow.artifacts import create_run_artifacts
from project_api_support import project_config

TIMEOUT = 10.0
FIELDS = ("objective", "scope", "out_of_scope", "definition_of_done", "risks")
# A project whose test suite passes, so an approved patch gate reaches the final gate.
PASSING_FILES = {
    "src/calc.py": "def double(x):\n    return x\n",
    "tests/test_ok.py": "def test_ok():\n    assert True\n",
    ".gitignore": "__pycache__/\n.pytest_cache/\n",
}
VALID_FIELDS = {
    "objective": "Triple the result",
    "scope": "- calc module",
    "out_of_scope": "- everything else",
    "definition_of_done": "- tests pass",
    "risks": "- low",
}


def require_jobs() -> Any:
    """Import ``web.jobs``. Without it nothing runs in the background, so gating would only stall."""
    return importlib.import_module("web.jobs")


def outputs_of(repo: Path) -> str:
    return str(repo / "outputs" / "runs")


def read(repo: Path, run_id: str) -> dict[str, Any]:
    return storage.read_run(run_id, outputs_of(repo))


def seed_run(repo: Path, run_id: str, status: str, pending_gate: str | None = None) -> str:
    outputs, roots = outputs_of(repo), [str(repo)]
    storage.init_run(run_id, {"story": "Double the result"}, outputs, roots)
    create_run_artifacts(run_id, outputs, roots)
    data = storage.read_run(run_id, outputs)
    data["status"] = status
    data["approvals_state"] = {"pending_gate": pending_gate}
    storage.write_run(run_id, outputs, data, roots)
    return run_id


class NodeGate:
    """Holds a workflow node of one repository until ``release`` is set."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, node_function: str, repo: Path) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        original = getattr(wf_nodes, node_function)

        def _gated(data: dict[str, Any], ctx: Any) -> dict[str, Any]:
            if Path(ctx.repo_root).resolve() == repo:
                self.entered.set()
                self.release.wait(TIMEOUT)
            return original(data, ctx)

        monkeypatch.setattr(wf_nodes, node_function, _gated)

    def wait_entered(self) -> None:
        assert self.entered.wait(TIMEOUT), "the background work never reached the node"


class Jobs:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.gates: list[NodeGate] = []
        self.events: list[threading.Event] = []

    def gate(self, node_function: str, repo: Path) -> NodeGate:
        require_jobs()
        gate = NodeGate(self.monkeypatch, node_function, repo)
        self.gates.append(gate)
        return gate

    def event(self) -> threading.Event:
        """An event released at teardown, whatever happens to the test."""
        event = threading.Event()
        self.events.append(event)
        return event


def job_threads_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[Jobs]:
    before = set(threading.enumerate())
    jobs = Jobs(monkeypatch)
    try:
        yield jobs
    finally:
        for gate in jobs.gates:
            gate.release.set()
        for event in jobs.events:
            event.set()
        # The job is a plain daemon Thread; the test client's threads are not daemons.
        started = [t for t in threading.enumerate() if t not in before and type(t) is threading.Thread and t.daemon]
        for thread in started:
            thread.join(TIMEOUT)
        assert not [t.name for t in started if t.is_alive()], "a background thread was left running"


def activity(client: Any, run_id: str, project: str | None = None) -> dict[str, Any]:
    response = client.get(f"/runs/{run_id}/activity", params={"project": project} if project else None)
    assert response.status_code == 200, response.text
    return response.json()


def wait_idle(client: Any, run_id: str, project: str | None = None, timeout: float = 60.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        current = activity(client, run_id, project)
        if current["running"] is False:
            return current
        assert time.monotonic() < deadline, f"still running after {timeout}s: {current}"
        time.sleep(0.05)


def accepted(response: Any) -> dict[str, Any]:
    assert response.status_code == 202, f"{response.status_code}: {response.text}"
    return response.json()


def create_background(client: Any, project: str | None = "target", story: str = "Double the result") -> Any:
    params: dict[str, str] = {"background": "true"}
    if project:
        params["project"] = project
    return client.post("/runs", params=params, json={"story": story})


def decide(
    client: Any,
    run_id: str,
    gate: str,
    approved: bool = True,
    *,
    project: str | None = "target",
    background: bool = True,
) -> Any:
    params: dict[str, str] = {}
    if project:
        params["project"] = project
    if background:
        params["background"] = "true"
    return client.post(f"/runs/{run_id}/approve", params=params, json={"gate": gate, "approved": approved})


def run_next(client: Any, run_id: str, *, project: str = "target", background: bool = True) -> Any:
    params = {"project": project}
    if background:
        params["background"] = "true"
    return client.post(f"/runs/{run_id}/next", params=params)


def passing_project(ws: Any, project_id: str = "target") -> Path:
    return ws.add(project_id, config=project_config(), files=PASSING_FILES)
