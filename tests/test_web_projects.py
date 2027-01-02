"""Phase 2, item 5 (docs/plano_interface_web.md, sections 3, 4.5 and 4.6): project routes,
creation blockers and ``start_point``."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml
from fastapi.testclient import TestClient

import featureflow.storage as storage
from llm_patch_support import git
from project_api_support import Workspace, assert_error, head_commit, isolate, project_config
from repo_option_support import run_ids, write_files
from web.api import app

DEFAULT_COMMAND = ["python", "-m", "pytest", "-q"]
SECRET = "sk-test-DO-NOT-LEAK-67890"


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


def _status(project: str = "target") -> dict[str, Any]:
    response = TestClient(app).get("/projects/status", params={"project": project})
    assert response.status_code == 200, response.text
    return response.json()


def _codes(status: dict[str, Any]) -> list[str]:
    return [blocker["code"] for blocker in status["blockers"]]


def _create(project: str | None = "target", story: str = "Double the result") -> Any:
    params = {"project": project} if project else None
    return TestClient(app).post("/runs", params=params, json={"story": story})


def _init(provider: str = "ollama", model: str = "qwen2.5:7b", project: str = "target") -> Any:
    return TestClient(app).post(
        "/projects/init", params={"project": project}, json={"provider": provider, "model": model}
    )


# --- GET /projects/status -----------------------------------------------------


def test_status_of_a_project_ready_to_run(ws: Workspace) -> None:
    ws.add("group/target", config=project_config(), branch="trunk")

    status = _status("group/target")

    assert status["id"] == "group/target"
    assert status["branch"] == "trunk"
    assert status["write_roots"] == ["src", "tests"]
    assert status["test_command"] == DEFAULT_COMMAND
    assert status["llm"]["enabled"] is True
    assert status["llm"]["provider"] == "ollama"
    assert status["llm"]["model"] == "qwen2.5:7b"
    assert status["llm"]["has_api_key"] is False
    assert status["github_enabled"] is False
    assert status["blockers"] == []


def test_status_reports_github(ws: Workspace) -> None:
    ws.add("target", config=project_config(github={"enabled": True}))

    assert _status()["github_enabled"] is True


def test_status_of_a_project_that_was_not_prepared(ws: Workspace) -> None:
    ws.add("target")

    status = _status()

    assert status["branch"] == "main"
    assert status["llm"] is None
    assert status["test_command"] is None
    assert status["write_roots"] == []
    assert status["github_enabled"] is False
    assert _codes(status)[0] == "not_configured"
    assert status["blockers"][0]["message"]


def test_status_has_no_branch_when_head_is_detached(ws: Workspace) -> None:
    repo = ws.add("target", config=project_config())
    git(repo, "checkout", "-q", "--detach")

    assert _status()["branch"] is None


# --- POST /projects/init ------------------------------------------------------


def test_init_prepares_the_project_with_the_chosen_ai(ws: Workspace) -> None:
    repo = ws.add("target", branch="trunk")

    response = _init()

    assert response.status_code == 200, response.text
    cfg = yaml.safe_load((repo / "featureflow.yaml").read_text(encoding="utf-8"))
    assert cfg["project"]["base_branch"] == "trunk"
    assert cfg["llm"]["enabled"] is True
    assert cfg["llm"]["generate_patch"] is True
    assert cfg["llm"]["provider"] == "ollama"
    assert cfg["llm"]["model"] == "qwen2.5:7b"
    assert cfg["llm"]["timeout_seconds"] == 180
    status = response.json()
    assert status["id"] == "target"
    assert status["write_roots"] == ["src", "tests"]
    assert status["llm"]["model"] == "qwen2.5:7b"
    assert status["blockers"] == []
    assert git(repo, "status", "--porcelain", "--untracked-files=all") == ""


def test_a_prepared_project_can_create_a_run(ws: Workspace) -> None:
    repo = ws.add("target")
    assert _init().status_code == 200

    response = _create()

    assert response.status_code == 200, response.text
    assert run_ids(repo) == [response.json()["run"]["run_id"]]


def test_init_never_overwrites_a_config(ws: Workspace) -> None:
    repo = ws.add("target", config="# mine\nproject: {}\n")

    response = _init()

    assert_error(response, 409, "already_configured")
    assert (repo / "featureflow.yaml").read_bytes() == b"# mine\nproject: {}\n"


@pytest.mark.parametrize(
    ("provider", "model"), [("mystery", "m"), ("ollama", "  ")], ids=["unknown-provider", "blank-model"]
)
def test_init_validates_before_writing(ws: Workspace, provider: str, model: str) -> None:
    repo = ws.add("target")

    response = _init(provider, model)

    assert response.status_code == 422, response.text
    assert isinstance(response.json()["detail"], str)
    assert not (repo / "featureflow.yaml").exists()


def test_init_without_the_key_writes_nothing(ws: Workspace) -> None:
    repo = ws.add("target")

    response = _init("openai", "gpt-4.1-mini")

    body = assert_error(response, 409, "missing_api_key")
    assert "OPENAI_API_KEY" in body["detail"]
    assert not (repo / "featureflow.yaml").exists()


def test_init_with_the_key_in_the_environment_does_not_store_it(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = ws.add("target")
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)

    response = _init("anthropic", "claude-sonnet-5-5")

    assert response.status_code == 200, response.text
    assert response.json()["llm"]["has_api_key"] is True
    assert SECRET not in response.text
    assert SECRET not in (repo / "featureflow.yaml").read_text(encoding="utf-8")


# --- GET /ollama/models -------------------------------------------------------


class _Answer(io.BytesIO):
    status = 200


def _fake_ollama(
    monkeypatch: pytest.MonkeyPatch, *, body: bytes = b"", error: Exception | None = None
) -> list[tuple[str, float | None]]:
    calls: list[tuple[str, float | None]] = []

    def _urlopen(url: Any, data: Any = None, timeout: float | None = None, **_kwargs: Any) -> _Answer:
        calls.append((getattr(url, "full_url", url), timeout))
        if error is not None:
            raise error
        return _Answer(body)

    monkeypatch.setattr(urllib.request, "urlopen", _urlopen)
    return calls


def test_ollama_models_are_listed_from_the_fixed_local_address(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    tags = {"models": [{"name": "qwen2.5:7b"}, {"name": "llama3:8b"}]}
    calls = _fake_ollama(monkeypatch, body=json.dumps(tags).encode())

    response = TestClient(app).get("/ollama/models")

    assert response.status_code == 200, response.text
    assert response.json()["running"] is True
    assert sorted(response.json()["models"]) == ["llama3:8b", "qwen2.5:7b"]
    assert len(calls) == 1
    url, timeout = calls[0]
    assert url == "http://localhost:11434/api/tags"
    assert timeout is not None and 0 < timeout <= 2


@pytest.mark.parametrize(
    "answer",
    [
        {"error": urllib.error.URLError("connection refused")},
        {"error": TimeoutError("too slow")},
        {"body": b"<html>not ollama</html>"},
    ],
    ids=["refused", "timeout", "not-json"],
)
def test_ollama_that_does_not_answer_is_not_running(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    _fake_ollama(monkeypatch, **answer)

    response = TestClient(app).get("/ollama/models")

    assert response.status_code == 200, response.text
    assert response.json() == {"running": False, "models": []}


# --- blockers -----------------------------------------------------------------


def _not_configured(ws: Workspace) -> Path:
    return ws.add("target")


def _ai_off(ws: Workspace) -> Path:
    return ws.add("target", config=project_config({"enabled": False, "generate_patch": True, "provider": "ollama"}))


def _no_patch_generation(ws: Workspace) -> Path:
    return ws.add("target", config=project_config({"enabled": True, "provider": "ollama", "model": "m"}))


def _no_commits(ws: Workspace) -> Path:
    return ws.add("target", config=project_config(), commit=False)


def _detached(ws: Workspace) -> Path:
    repo = ws.add("target", config=project_config())
    git(repo, "checkout", "-q", "--detach")
    return repo


def _agent_branch(ws: Workspace) -> Path:
    repo = ws.add("target", config=project_config())
    git(repo, "checkout", "-q", "-b", "agent/run_old")
    return repo


def _dirty(ws: Workspace) -> Path:
    repo = ws.add("target", config=project_config())
    write_files(repo, {"loose.txt": "x\n"})
    return repo


@pytest.mark.parametrize(
    ("make", "code"),
    [
        pytest.param(_not_configured, "not_configured", id="not_configured"),
        pytest.param(_ai_off, "ai_disabled", id="ai_disabled-off"),
        pytest.param(_no_patch_generation, "ai_disabled", id="ai_disabled-no-patch"),
        pytest.param(_no_commits, "no_commits", id="no_commits"),
        pytest.param(_detached, "detached_head", id="detached_head"),
        pytest.param(_agent_branch, "on_agent_branch", id="on_agent_branch"),
        pytest.param(_dirty, "dirty", id="dirty"),
    ],
)
def test_a_blocker_is_shown_and_refuses_the_run_without_creating_it(
    ws: Workspace, make: Callable[[Workspace], Path], code: str
) -> None:
    repo = make(ws)

    status = _status()
    response = _create()

    assert _codes(status)[0] == code
    assert status["blockers"][0]["message"]
    assert_error(response, 409, code)
    assert run_ids(repo) == []
    assert run_ids(ws.decoy) == []


def test_dirty_lists_the_files(ws: Workspace) -> None:
    repo = ws.add(
        "target",
        config=project_config(),
        files={"src/calc.py": "x = 1\n", "gone.py": "", "old_name.py": "y = 2\n" * 5},
    )
    write_files(
        repo,
        {
            "src/calc.py": "x = 2\n",
            "newdir/deep/new.py": "",
            "with space.txt": "",
            "relatório.txt": "",
            "staged.py": "",
        },
    )
    git(repo, "add", "staged.py")
    (repo / "gone.py").unlink()
    git(repo, "mv", "old_name.py", "new_name.py")

    status = _status()
    response = _create()

    changed = {
        "src/calc.py",
        "newdir/deep/new.py",
        "with space.txt",
        "relatório.txt",
        "staged.py",
        "gone.py",
        "new_name.py",
    }
    assert _codes(status) == ["dirty"]
    assert changed <= set(status["blockers"][0]["files"])
    body = assert_error(response, 409, "dirty")
    assert changed <= set(body["files"])
    assert run_ids(repo) == []


def test_blockers_come_in_the_order_of_the_plan(ws: Workspace) -> None:
    repo = ws.add("target", config=project_config({"enabled": False}))
    git(repo, "checkout", "-q", "-b", "agent/run_old")
    write_files(repo, {"loose.txt": "x\n"})

    status = _status()
    response = _create()

    assert _codes(status) == ["ai_disabled", "on_agent_branch", "dirty"]
    assert_error(response, 409, "ai_disabled")
    assert run_ids(repo) == []


# --- creating with a project --------------------------------------------------


def test_a_run_of_a_project_records_where_it_started(ws: Workspace) -> None:
    repo = ws.add("target", config=project_config(), branch="trunk")
    start_point = {"branch": "trunk", "commit": head_commit(repo)}

    response = _create()

    assert response.status_code == 200, response.text
    run = response.json()["run"]
    assert run["start_point"] == start_point
    outputs = str(repo / "outputs" / "runs")
    assert storage.read_run(run["run_id"], outputs)["start_point"] == start_point
    assert run_ids(ws.decoy) == []

    approved = TestClient(app).post(
        f"/runs/{run['run_id']}/approve", params={"project": "target"}, json={"gate": "plan", "approved": True}
    )
    advanced = TestClient(app).post(f"/runs/{run['run_id']}/next", params={"project": "target"})

    assert approved.status_code == 200, approved.text
    assert advanced.status_code == 200, advanced.text
    assert storage.read_run(run["run_id"], outputs)["start_point"] == start_point


def test_without_project_nothing_changes(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = ws.add("target", config=project_config({"enabled": False}))
    git(repo, "checkout", "-q", "-b", "agent/run_old")
    write_files(repo, {"loose.txt": "x\n"})
    monkeypatch.setenv("FEATUREFLOW_REPO", str(repo))

    response = _create(None)

    assert response.status_code == 200, response.text
    run = response.json()["run"]
    assert run["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
    assert "start_point" not in run
    assert run_ids(repo) == [run["run_id"]]
