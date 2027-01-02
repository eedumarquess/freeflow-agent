"""Phase 3, item 1 (change-request tela-3-execucao): ``on_node`` tells which step is running."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import featureflow.storage as storage
import featureflow.workflow.graph as wf_graph
from featureflow.config import load_config
from featureflow.workflow.engine import advance_until_pause_or_end
from jobs_support import read, seed_run
from repo_option_support import make_target

RUN_ID = "run_on_node"
PLAN_NODES = ["LOAD_CONTEXT", "PLAN", "AWAIT_APPROVAL"]
PATCH_NODES = ["PROPOSE_CHANGES", "AWAIT_APPROVAL"]


@pytest.fixture(params=["langgraph", "fallback"])
def graph_kind(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "fallback":
        monkeypatch.setattr(wf_graph, "LANGGRAPH_AVAILABLE", False)
    else:
        assert wf_graph.LANGGRAPH_AVAILABLE
    return request.param


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> Path:
    repo = make_target(tmp_path.resolve() / "target")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(repo))
    monkeypatch.delenv("FEATUREFLOW_CONFIG_PATH", raising=False)
    seed_run(repo, RUN_ID, status)
    return repo


def _advance(repo: Path, on_node: Any) -> None:
    advance_until_pause_or_end(RUN_ID, load_config(), repo, on_node=on_node)


def test_on_node_receives_the_steps_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graph_kind: str
) -> None:
    repo = _repo(tmp_path, monkeypatch, storage.STATUS_CREATED)
    names: list[str] = []

    _advance(repo, names.append)

    assert names == PLAN_NODES
    assert read(repo, RUN_ID)["status"] == storage.STATUS_WAITING_APPROVAL_PLAN


def test_on_node_starts_from_the_step_the_run_is_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graph_kind: str
) -> None:
    repo = _repo(tmp_path, monkeypatch, storage.STATUS_APPROVED_PLAN)
    names: list[str] = []

    _advance(repo, names.append)

    assert names == PATCH_NODES


def test_on_node_is_called_before_the_step_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graph_kind: str
) -> None:
    repo = _repo(tmp_path, monkeypatch, storage.STATUS_CREATED)
    done_when_called: dict[str, Any] = {}

    def _on_node(name: str) -> None:
        done_when_called[name] = (read(repo, RUN_ID).get("status_meta") or {}).get("last_node")

    _advance(repo, _on_node)

    assert done_when_called == {"LOAD_CONTEXT": None, "PLAN": "LOAD_CONTEXT", "AWAIT_APPROVAL": "PLAN"}


def test_an_error_in_on_node_does_not_stop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, graph_kind: str
) -> None:
    repo = _repo(tmp_path, monkeypatch, storage.STATUS_CREATED)
    names: list[str] = []

    def _broken(name: str) -> None:
        names.append(name)
        raise RuntimeError("the screen is gone")

    _advance(repo, _broken)

    assert names == PLAN_NODES
    assert read(repo, RUN_ID)["status"] == storage.STATUS_WAITING_APPROVAL_PLAN


def test_node_context_takes_an_optional_on_node() -> None:
    from featureflow.workflow.nodes import NodeContext

    ctx = NodeContext(cfg={}, repo_root=Path("."), outputs_dir="outputs/runs", allowed_roots=[])

    assert ctx.on_node is None
