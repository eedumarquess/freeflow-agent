"""Phase 1, item 1 (docs/plano_interface_web.md): only the UI's origins may write through the API.

The API works on a disposable git repository (FEATUREFLOW_REPO) with the LLM disabled, so a
request that does get through really changes it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from featureflow.artifacts import create_run_artifacts
from featureflow.storage import (
    STATUS_APPROVED_PLAN,
    STATUS_WAITING_APPROVAL_PLAN,
    init_run,
    read_run,
    write_run,
)
from web.api import app

from repo_option_support import make_target, run_ids

UI_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")
FOREIGN_ORIGINS = (
    "https://evil.example",
    "null",
    "http://localhost:3000",
    "https://localhost:5173",
    "http://localhost:5173.evil.example",
)


@dataclass
class Api:
    repo: Path
    published: list[str] = field(default_factory=list)

    @property
    def outputs(self) -> Path:
        return self.repo / "outputs" / "runs"

    def seed(self, run_id: str, status: str) -> str:
        roots = [str(self.repo)]
        init_run(run_id, {"story": "Double the result"}, str(self.outputs), roots)
        create_run_artifacts(run_id, str(self.outputs), roots)
        data = read_run(run_id, str(self.outputs))
        data["status"] = status
        if status == STATUS_WAITING_APPROVAL_PLAN:
            data["approvals_state"] = {"pending_gate": "plan"}
        write_run(run_id, str(self.outputs), data, roots)
        return run_id

    def run_json(self, run_id: str) -> bytes:
        return (self.outputs / run_id / "run.json").read_bytes()


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Api:
    repo = make_target(tmp_path / "target")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(repo))
    monkeypatch.delenv("FEATUREFLOW_CONFIG_PATH", raising=False)
    env = Api(repo=repo)

    def _publish(run_id: str, *_args: object) -> dict:
        env.published.append(run_id)
        return {"url": "https://github.com/acme/repo/pull/1"}

    monkeypatch.setattr("web.api.publish_pull_request", _publish)
    return env


# (route, status the run needs for the request to have an effect, body)
WRITES = [
    pytest.param("approve", STATUS_WAITING_APPROVAL_PLAN, {"gate": "plan", "approved": True}, id="approve"),
    pytest.param("next", STATUS_APPROVED_PLAN, None, id="next"),
    pytest.param("pr", STATUS_APPROVED_PLAN, None, id="pr"),
    pytest.param("runs", None, {"story": "Injected by another site"}, id="runs"),
]


def _post(client: TestClient, route: str, run_id: str | None, body: dict | None, headers: dict) -> object:
    url = "/runs" if route == "runs" else f"/runs/{run_id}/{route}"
    return client.post(url, json=body, headers=headers)


@pytest.mark.parametrize("origin", FOREIGN_ORIGINS)
@pytest.mark.parametrize("route,status,body", WRITES)
def test_write_from_a_foreign_origin_is_forbidden_and_changes_nothing(
    api: Api, route: str, status: str | None, body: dict | None, origin: str
) -> None:
    run_id = api.seed("run_origin", status) if status else None
    before = api.run_json(run_id) if run_id else None
    runs_before = run_ids(api.repo)

    response = _post(TestClient(app), route, run_id, body, {"Origin": origin})

    assert response.status_code == 403, response.text
    assert response.json()["code"] == "forbidden_origin"
    assert isinstance(response.json()["detail"], str) and response.json()["detail"]
    assert run_ids(api.repo) == runs_before
    assert api.published == []
    if run_id:
        assert api.run_json(run_id) == before


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_every_unsafe_method_from_a_foreign_origin_is_forbidden(api: Api, method: str) -> None:
    response = TestClient(app).request(method, "/runs/any", headers={"Origin": "https://evil.example"})

    assert response.status_code == 403, response.text
    assert response.json()["code"] == "forbidden_origin"


@pytest.mark.parametrize("origin", [*UI_ORIGINS, None], ids=["localhost", "127.0.0.1", "no-origin"])
def test_write_from_the_ui_or_without_origin_passes(api: Api, origin: str | None) -> None:
    run_id = api.seed("run_origin_ok", STATUS_WAITING_APPROVAL_PLAN)
    headers = {"Origin": origin} if origin else {}

    response = _post(TestClient(app), "approve", run_id, {"gate": "plan", "approved": True}, headers)

    assert response.status_code == 200, response.text
    assert read_run(run_id, str(api.outputs))["status"] == STATUS_APPROVED_PLAN


def test_read_from_a_foreign_origin_is_served_without_cors_permission(api: Api) -> None:
    response = TestClient(app).get("/runs", headers={"Origin": "https://evil.example"})

    assert response.status_code == 200
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("origin", UI_ORIGINS)
def test_ui_preflight_is_accepted_without_credentials(api: Api, origin: str) -> None:
    response = TestClient(app).options(
        "/runs",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200, response.text
    assert response.headers["access-control-allow-origin"] == origin
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "content-type" in response.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in response.headers


def test_foreign_preflight_gets_no_cors_permission(api: Api) -> None:
    response = TestClient(app).options(
        "/runs",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8000", "localhost.evil.example"])
def test_unknown_host_is_refused_and_changes_nothing(api: Api, host: str) -> None:
    run_id = api.seed("run_host", STATUS_WAITING_APPROVAL_PLAN)
    before = api.run_json(run_id)
    client = TestClient(app)

    write = client.post(f"/runs/{run_id}/approve", json={"gate": "plan", "approved": True}, headers={"Host": host})
    read = client.get("/runs", headers={"Host": host})

    assert write.status_code == 400
    assert read.status_code == 400
    assert api.run_json(run_id) == before


@pytest.mark.parametrize("host", ["localhost:8000", "127.0.0.1:8000", "testserver"])
def test_local_hosts_are_served(api: Api, host: str) -> None:
    response = TestClient(app).get("/runs", headers={"Host": host})

    assert response.status_code == 200


def test_cors_wraps_the_other_checks_so_the_ui_can_read_their_answers(api: Api) -> None:
    response = TestClient(app).get("/runs", headers={"Host": "evil.example", "Origin": UI_ORIGINS[0]})

    assert response.status_code == 400
    assert response.headers.get("access-control-allow-origin") == UI_ORIGINS[0]
