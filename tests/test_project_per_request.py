"""Phase 2, item 1 (docs/plano_interface_web.md, 4.1): the project is chosen per request."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import featureflow.config as config
import featureflow.storage as storage
import web.api as web_api
from featureflow.artifacts import create_run_artifacts
from project_api_support import Workspace, assert_error, isolate, make_repo, project_config
from repo_option_support import run_ids
from web.api import app


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def _seed(repo: Path, run_id: str, status: str = storage.STATUS_WAITING_APPROVAL_PLAN) -> str:
    outputs = str(repo / "outputs" / "runs")
    roots = [str(repo)]
    storage.init_run(run_id, {"story": f"story of {repo.name}"}, outputs, roots)
    create_run_artifacts(run_id, outputs, roots)
    data = storage.read_run(run_id, outputs)
    data["status"] = status
    data["approvals_state"] = {"pending_gate": "plan"}
    storage.write_run(run_id, outputs, data, roots)
    return run_id


def _listed(client: TestClient, project: str | None = None) -> list[str]:
    response = client.get("/runs", params={"project": project} if project else None)
    assert response.status_code == 200, response.text
    return [item["run_id"] for item in response.json()]


def test_each_project_lists_only_its_own_runs(ws: Workspace) -> None:
    alpha = ws.add("group/alpha", config=project_config())
    beta = ws.add("group/beta", config=project_config())
    _seed(alpha, "run_alpha")
    _seed(beta, "run_beta")
    client = TestClient(app)

    assert _listed(client, "group/alpha") == ["run_alpha"]
    assert _listed(client, "group/beta") == ["run_beta"]


def test_every_run_route_works_on_the_selected_project(ws: Workspace) -> None:
    alpha = ws.add("group/alpha", config=project_config())
    _seed(alpha, "run_alpha")
    client = TestClient(app)
    params = {"project": "group/alpha"}

    for route in ("", "/graph", "/metrics", "/artifacts/change-request.md"):
        response = client.get(f"/runs/run_alpha{route}", params=params)
        assert response.status_code == 200, f"{route}: {response.text}"

    approved = client.post("/runs/run_alpha/approve", params=params, json={"gate": "plan", "approved": True})

    assert approved.status_code == 200, approved.text
    data = storage.read_run("run_alpha", str(alpha / "outputs" / "runs"))
    assert data["status"] == storage.STATUS_APPROVED_PLAN
    assert run_ids(ws.decoy) == []


def test_project_wins_over_the_env_var_and_does_not_leak(ws: Workspace) -> None:
    alpha = ws.add("alpha", config=project_config())
    _seed(alpha, "run_alpha")
    _seed(ws.decoy, "run_of_the_env_var")
    client = TestClient(app)

    assert _listed(client, "alpha") == ["run_alpha"]
    assert _listed(client) == ["run_of_the_env_var"]
    assert config.get_project_root() == ws.decoy


def test_simultaneous_requests_for_different_projects_do_not_mix(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = {name: ws.add(name, config=project_config()) for name in ("alpha", "beta")}
    both_in_flight = threading.Barrier(2, timeout=20)
    advance = web_api.advance_until_pause_or_end

    def _advance_together(*args: Any, **kwargs: Any) -> Any:
        both_in_flight.wait()
        return advance(*args, **kwargs)

    monkeypatch.setattr("web.api.advance_until_pause_or_end", _advance_together)

    def _create(name: str) -> Any:
        return TestClient(app).post("/runs", params={"project": name}, json={"story": f"story of {name}"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = dict(zip(repos, pool.map(_create, repos)))

    for name, repo in repos.items():
        assert responses[name].status_code == 200, responses[name].text
        run_id = responses[name].json()["run"]["run_id"]
        assert run_ids(repo) == [run_id]
        data = storage.read_run(run_id, str(repo / "outputs" / "runs"))
        assert data["inputs"]["story"] == f"story of {name}"
        assert data["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
    assert run_ids(ws.decoy) == []


@pytest.mark.parametrize(
    "kind",
    ["unknown", "dot-dot", "outside", "normalizes-to-a-project", "absolute", "backslash", "parent-folder", "subfolder"],
)
def test_an_id_that_is_not_in_the_list_is_404(ws: Workspace, kind: str) -> None:
    alpha = ws.add("group/alpha", config=project_config())
    make_repo(ws.base / "outside", config=project_config())
    project_id = {
        "unknown": "nope",
        "dot-dot": "..",
        "outside": "../outside",
        "normalizes-to-a-project": "group/../group/alpha",
        "absolute": str(alpha),
        "backslash": "group\\alpha",
        "parent-folder": "group",
        "subfolder": "group/alpha/src",
    }[kind]

    response = TestClient(app).get("/projects/status", params={"project": project_id})

    assert_error(response, 404, "unknown_project")


@pytest.mark.parametrize(
    ("method", "route", "body"),
    [
        pytest.param("GET", "/runs", None, id="list"),
        pytest.param("GET", "/runs/run_x", None, id="get"),
        pytest.param("POST", "/runs", {"story": "s"}, id="create"),
        pytest.param("POST", "/runs/run_x/approve", {"gate": "plan", "approved": True}, id="approve"),
        pytest.param("POST", "/runs/run_x/next", None, id="next"),
        pytest.param("POST", "/projects/init", {"provider": "ollama", "model": "m"}, id="init"),
        pytest.param("PUT", "/projects/llm", {"enabled": True, "provider": "ollama", "model": "m"}, id="llm"),
    ],
)
def test_no_route_reaches_a_repository_outside_the_list(
    ws: Workspace, method: str, route: str, body: dict[str, Any] | None
) -> None:
    ws.add("group/alpha", config=project_config())
    outside = make_repo(ws.base / "outside")
    _seed(outside, "run_x")
    before = (outside / "outputs" / "runs" / "run_x" / "run.json").read_bytes()

    response = TestClient(app).request(method, route, params={"project": "../outside"}, json=body)

    assert_error(response, 404, "unknown_project")
    assert run_ids(outside) == ["run_x"]
    assert (outside / "outputs" / "runs" / "run_x" / "run.json").read_bytes() == before
    assert not (outside / "featureflow.yaml").exists()
    assert run_ids(ws.decoy) == []


# --- the override itself ------------------------------------------------------


def test_an_override_set_in_one_thread_is_invisible_to_another(ws: Workspace) -> None:
    target = ws.add("alpha")
    seen: list[Path | None] = []

    def _choose() -> None:
        config.set_repo_override(str(target))
        seen.append(config.get_target_repo())

    try:
        thread = threading.Thread(target=_choose)
        thread.start()
        thread.join()

        assert seen == [target]
        assert config.get_target_repo() == ws.decoy
    finally:
        config.set_repo_override(None)


def test_set_repo_override_still_returns_the_previous_value(ws: Workspace) -> None:
    target = ws.add("alpha")

    previous = config.set_repo_override(str(target))
    try:
        assert previous is None
        assert config.get_target_repo() == target
    finally:
        assert config.set_repo_override(previous) == str(target)
    assert config.get_target_repo() == ws.decoy


# --- REFACTOR: leaks and paths that left the project --------------------------


def test_a_request_without_project_does_not_inherit_the_previous_one(ws: Workspace) -> None:
    """uvicorn starts a pipelined request from a copy of the context of the one before it."""
    _seed(ws.add("target", config=project_config()), "run_target")

    async def _two_requests_in_one_context() -> list[Any]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            first = await client.get("/runs", params={"project": "target"})
            second = await client.get("/runs")
        return [[item["run_id"] for item in response.json()] for response in (first, second)]

    assert asyncio.run(_two_requests_in_one_context()) == [["run_target"], []]


def test_a_run_id_cannot_point_outside_the_project(ws: Workspace) -> None:
    """On Windows a backslash is a separator too, and it does not split the URL path."""
    ws.add("target", config=project_config())
    _seed(ws.add("other", config=project_config()), "run_other")
    run_id = "%5C".join([".."] * 3 + ["other", "outputs", "runs", "run_other"])

    response = TestClient(app).get(f"/runs/{run_id}?project=target")

    assert response.status_code == 404, response.text


def test_an_outputs_dir_outside_the_project_is_refused(ws: Workspace) -> None:
    runs = {"outputs_dir": "../other/outputs/runs", "max_iters": 2, "timeout_seconds": 120}
    ws.add("target", config=project_config(runs=runs))
    other = ws.add("other", config=project_config())
    _seed(other, "run_other")
    run_folder = other / "outputs" / "runs" / "run_other"
    before = {path.name: path.read_bytes() for path in run_folder.iterdir()}
    client = TestClient(app)

    assert _listed(client, "target") == []
    assert_error(client.get("/projects/status", params={"project": "target"}), 409, "invalid_config")
    assert_error(client.post("/runs", params={"project": "target"}, json={"story": "s"}), 409, "invalid_config")
    assert {path.name: path.read_bytes() for path in run_folder.iterdir()} == before
    assert run_ids(other) == ["run_other"]


def test_a_broken_config_does_not_reach_the_server_log(ws: Workspace) -> None:
    """The YAML parser quotes the broken line, which may be the one with the API key."""
    repo = ws.add("target", config=project_config())
    _seed(repo, "run_x", storage.STATUS_APPROVED_PLAN)
    (repo / "featureflow.yaml").write_text('llm:\n  api_key: "sk-SECRET-KEY\n', encoding="utf-8")

    # An unhandled error would be raised here, as it would be logged by the server.
    response = TestClient(app).post("/runs/run_x/next", params={"project": "target"})

    assert_error(response, 409, "invalid_config")
    assert "sk-SECRET-KEY" not in response.text
