"""Phase 3, item 3 (docs/plano_interface_web.md, 4.7): ``GET`` and ``PUT /runs/{id}/change-request``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import featureflow.storage as storage
import featureflow.workflow.nodes as wf_nodes
from featureflow.errors import PatchBuildError
from featureflow.llm.models import ProposedStepOutput, ProposerOutput
from jobs_support import (
    FIELDS,
    VALID_FIELDS,
    Jobs,
    accepted,
    decide,
    job_threads_fixture,
    passing_project,
    read,
    seed_run,
    wait_idle,
)
from project_api_support import Workspace, assert_error, isolate
from web.api import app

RUN_ID = "run_plan"
PARAMS = {"project": "target"}
PLAN_TEXT = """# Change Request

## Objective
- Double the result

## Scope
- calc module

## Out of scope
- everything else

## Likely Files
- `src/calc.py`

## Definition of done
- tests pass

## Risks
- low
"""


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    return isolate(monkeypatch, tmp_path)


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Jobs]:
    yield from job_threads_fixture(monkeypatch)


def _seeded(ws: Workspace, status: str = storage.STATUS_WAITING_APPROVAL_PLAN) -> Path:
    repo = passing_project(ws)
    seed_run(repo, RUN_ID, status, "plan")
    (_plan_file(repo)).write_text(PLAN_TEXT, encoding="utf-8")
    data = read(repo, RUN_ID)
    data["plan"] = {"change_request_md": PLAN_TEXT, "test_plan_md": "# Test Plan\n"}
    storage.write_run(RUN_ID, str(repo / "outputs" / "runs"), data, [str(repo)])
    return repo


def _plan_file(repo: Path, run_id: str = RUN_ID) -> Path:
    return repo / "outputs" / "runs" / run_id / "change-request.md"


def _on_disk(repo: Path) -> tuple[bytes, bytes]:
    return _plan_file(repo).read_bytes(), (repo / "outputs" / "runs" / RUN_ID / "run.json").read_bytes()


def _get(run_id: str = RUN_ID) -> Any:
    return TestClient(app).get(f"/runs/{run_id}/change-request", params=PARAMS)


def _put(fields: dict[str, str], run_id: str = RUN_ID) -> Any:
    return TestClient(app).put(f"/runs/{run_id}/change-request", params=PARAMS, json=fields)


def _fields_of(response: Any) -> dict[str, str]:
    assert response.status_code == 200, response.text
    return {name: response.json()[name] for name in FIELDS}


def test_get_returns_the_five_fields_of_the_file(ws: Workspace) -> None:
    repo = _seeded(ws)
    _plan_file(repo).write_text(PLAN_TEXT.replace("Double the result", "Edited on disk"), encoding="utf-8")

    assert _fields_of(_get()) == {
        "objective": "- Edited on disk",
        "scope": "- calc module",
        "out_of_scope": "- everything else",
        "definition_of_done": "- tests pass",
        "risks": "- low",
    }


def test_get_of_an_unknown_run_is_404(ws: Workspace) -> None:
    _seeded(ws)
    assert _get().status_code == 200

    assert _get("run_missing").status_code == 404


def test_get_without_the_file_is_404(ws: Workspace) -> None:
    repo = _seeded(ws)
    assert _get().status_code == 200
    _plan_file(repo).unlink()

    assert _get().status_code == 404


def test_put_saves_the_file_and_the_run(ws: Workspace) -> None:
    repo = _seeded(ws)

    response = _put(VALID_FIELDS)

    assert _fields_of(response) == VALID_FIELDS
    text = _plan_file(repo).read_text(encoding="utf-8")
    assert "Triple the result" in text
    assert "## Likely Files\n- `src/calc.py`" in text
    data = read(repo, RUN_ID)
    assert data["plan"]["change_request_md"] == text
    assert data["plan"]["test_plan_md"] == "# Test Plan\n"
    assert data["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
    assert data["approvals"] == []
    assert _fields_of(_get()) == VALID_FIELDS


def test_put_normalises_newlines_and_blank_edges(ws: Workspace) -> None:
    _seeded(ws)

    response = _put({**VALID_FIELDS, "scope": "\r\n\r\n- one\r\n- two\r\n\r\n"})

    assert _fields_of(response)["scope"] == "- one\n- two"


@pytest.mark.parametrize(
    "status",
    [
        storage.STATUS_CREATED,
        storage.STATUS_APPROVED_PLAN,
        storage.STATUS_WAITING_APPROVAL_PATCH,
        storage.STATUS_WAITING_APPROVAL_FINAL,
        storage.STATUS_FINALIZED,
        storage.STATUS_FAILED,
    ],
)
def test_put_only_at_the_plan_gate(ws: Workspace, status: str) -> None:
    repo = _seeded(ws, status)
    before = _on_disk(repo)

    assert_error(_put(VALID_FIELDS), 409, "wrong_status")

    assert _on_disk(repo) == before


def test_put_of_an_unknown_run_is_404(ws: Workspace) -> None:
    _seeded(ws)
    assert _put(VALID_FIELDS).status_code == 200

    assert _put(VALID_FIELDS, "run_missing").status_code == 404


@pytest.mark.parametrize(
    "change",
    [
        {"objective": ""},
        {"risks": "- "},
        {"definition_of_done": "TODO"},
        {"scope": "- a\n## Risks\n- hidden"},
        {"objective": "Scope: something else"},
        {"objective": "- a\n### Details\n- b"},
    ],
    ids=["empty", "placeholder", "todo", "section-title", "section-label", "any-heading"],
)
def test_an_invalid_plan_is_422_and_nothing_is_written(ws: Workspace, change: dict[str, str]) -> None:
    repo = _seeded(ws)
    before = _on_disk(repo)

    body = assert_error(_put({**VALID_FIELDS, **change}), 422, "invalid_change_request")

    assert body["problems"] and all(isinstance(item, str) and item for item in body["problems"])
    assert _on_disk(repo) == before


def test_the_edited_plan_is_what_generate_patch_receives(
    ws: Workspace, jobs: Jobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seeded(ws)
    received: list[str] = []

    def _steps(**_kwargs: Any) -> ProposerOutput:
        step = ProposedStepOutput(id="step-1", file="src/calc.py", intent="change", reason="test")
        return ProposerOutput(steps=[step])

    def _capture(**kwargs: Any) -> Any:
        received.append(kwargs["change_request_md"])
        raise PatchBuildError("no model in tests")

    monkeypatch.setattr(wf_nodes, "generate_proposed_steps", _steps)
    monkeypatch.setattr(wf_nodes, "generate_patch", _capture)
    assert _put(VALID_FIELDS).status_code == 200
    client = TestClient(app)

    accepted(decide(client, RUN_ID, "plan"))
    wait_idle(client, RUN_ID, "target")

    assert received == [_plan_file(repo).read_text(encoding="utf-8")]
    assert "Triple the result" in received[0]
