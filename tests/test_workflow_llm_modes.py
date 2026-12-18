from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import featureflow.workflow.nodes as wf_nodes
from featureflow.artifacts import create_run_artifacts
from featureflow.llm.models import DiagnosisOutput, PlannerOutput, ProposedStepOutput, ProposerOutput, ReviewOutput
from featureflow.storage import STATUS_TESTS_FAILED, STATUS_TESTS_PASSED, init_run, read_run, write_run
from featureflow.workflow.nodes import (
    NodeContext,
    diagnose_node,
    load_context_node,
    plan_node,
    propose_changes_node,
    review_node,
)

CHANGE_REQUEST = """# Change Request

## Objective
- Add discount

## Scope
- cart totals

## Out of scope
- payments

## Likely Files
- `featureflow/cart.py`
- tests/test_cart.py
- ../../etc/passwd
- docs/readme.md

## Done criteria
- tests pass

## Risks
- rounding
"""


def _setup(tmp_path: Path, mode: str | None = None, run_mode: str | None = None) -> tuple[NodeContext, str, str]:
    outputs_dir = tmp_path / "outputs" / "runs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    llm: dict[str, Any] = {
        "enabled": True,
        "provider": "openai",
        "model": "base-model",
        "cheap_model": "cheap-model",
        "premium_model": "premium-model",
        "api_key": "k",
    }
    if mode:
        llm["mode"] = mode
    cfg = {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": outputs_dir.as_posix(), "max_iters": 2, "timeout_seconds": 60},
        "security": {
            "allowed_commands": [],
            "allowed_write_roots": [(tmp_path / "featureflow").as_posix(), (tmp_path / "tests").as_posix()],
        },
        "llm": llm,
    }
    run_id = "run_modes"
    inputs: dict[str, Any] = {"story": "Add discount"}
    if run_mode:
        inputs["mode"] = run_mode
    init_run(run_id, inputs, str(outputs_dir), [str(tmp_path)])
    create_run_artifacts(run_id, str(outputs_dir), [str(tmp_path)])
    roots = [str(tmp_path / "featureflow"), str(tmp_path / "tests"), str(tmp_path / "outputs")]
    ctx = NodeContext(cfg=cfg, repo_root=tmp_path, outputs_dir=str(outputs_dir), allowed_roots=roots)
    return ctx, run_id, str(outputs_dir)


def _fake_plan(monkeypatch: pytest.MonkeyPatch, models_seen: list[str]) -> None:
    def _plan(story: str, context_dict: dict, cfg: dict) -> PlannerOutput:
        models_seen.append(cfg["llm"]["model"])
        return PlannerOutput(change_request_md=CHANGE_REQUEST, test_plan_md="# Test Plan\n")

    monkeypatch.setattr(wf_nodes, "generate_plan", _plan)


def _forbid(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    def _boom(**_kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not be called in this mode")

    monkeypatch.setattr(wf_nodes, name, _boom)


def test_cheap_mode_plans_with_cheap_model_and_proposes_from_likely_files(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, mode="cheap")
    models: list[str] = []
    _fake_plan(monkeypatch, models)
    _forbid(monkeypatch, "generate_proposed_steps")

    data = load_context_node(read_run(run_id, outputs_dir), ctx)
    data = plan_node(data, ctx)
    data = propose_changes_node(data, ctx)

    assert models == ["cheap-model"]
    files = [step["file"] for step in data["edits"]["proposed_steps"]]
    assert files == ["featureflow/cart.py", "tests/test_cart.py"]
    assert data["llm_usage"]["mode"] == "cheap"
    assert [c["node"] for c in data["llm_usage"]["calls"]] == ["PLAN"]
    report = (Path(outputs_dir) / run_id / "run-report.md").read_text(encoding="utf-8")
    assert "Mode: `cheap`" in report


def test_run_level_mode_overrides_config(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, mode="cheap", run_mode="premium")
    models: list[str] = []
    _fake_plan(monkeypatch, models)
    data = plan_node(load_context_node(read_run(run_id, outputs_dir), ctx), ctx)
    assert models == ["premium-model"]
    assert data["llm_usage"]["mode"] == "premium"


def test_standard_mode_uses_llm_for_proposals_but_not_diagnosis(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path)
    models: list[str] = []
    _fake_plan(monkeypatch, models)
    monkeypatch.setattr(
        wf_nodes,
        "generate_proposed_steps",
        lambda **_kw: ProposerOutput(
            steps=[ProposedStepOutput(id="s1", file="featureflow/x.py", intent="i", reason="r")]
        ),
    )
    _forbid(monkeypatch, "generate_diagnosis")

    data = plan_node(load_context_node(read_run(run_id, outputs_dir), ctx), ctx)
    data = propose_changes_node(data, ctx)
    assert models == ["base-model"]
    assert [c["node"] for c in data["llm_usage"]["calls"]] == ["PLAN", "PROPOSE_CHANGES"]

    data["status"] = STATUS_TESTS_FAILED
    data["tests"]["last_stdout"] = "FAILED tests/test_x.py::test_a"
    data = diagnose_node(data, ctx)
    assert data["tests"]["failures"] == ["FAILED tests/test_x.py::test_a"]
    assert data["tests"].get("diagnosis") in (None, {})


def test_premium_mode_diagnoses_failures_with_llm(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, mode="premium")
    seen: dict[str, Any] = {}

    def _diag(**kwargs: Any) -> DiagnosisOutput:
        seen.update(kwargs)
        return DiagnosisOutput(summary="total wrong", likely_cause="rounding", suggested_fix="Decimal", fix_target="code")

    monkeypatch.setattr(wf_nodes, "generate_diagnosis", _diag)
    data = read_run(run_id, outputs_dir)
    data["status"] = STATUS_TESTS_FAILED
    data["tests"] = {"last_stdout": "FAILED tests/test_cart.py::test_total - assert 9 == 10"}
    write_run(run_id, outputs_dir, data, [str(tmp_path / "outputs")])

    out = diagnose_node(read_run(run_id, outputs_dir), ctx)
    assert seen["cfg"]["llm"]["model"] == "premium-model"
    assert out["tests"]["diagnosis"]["likely_cause"] == "rounding"
    assert out["tests"]["failures"] == ["FAILED tests/test_cart.py::test_total - assert 9 == 10"]
    assert [c["node"] for c in out["llm_usage"]["calls"]] == ["DIAGNOSE"]
    report = (Path(outputs_dir) / run_id / "run-report.md").read_text(encoding="utf-8")
    assert "Suggested fix" in report


def test_premium_diagnosis_failure_is_tolerated(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, mode="premium")

    def _boom(**_kwargs: Any) -> Any:
        raise RuntimeError("provider down")

    monkeypatch.setattr(wf_nodes, "generate_diagnosis", _boom)
    data = read_run(run_id, outputs_dir)
    data["status"] = STATUS_TESTS_FAILED
    data["tests"] = {"last_stdout": "FAILED tests/test_a.py::t"}
    out = diagnose_node(data, ctx)
    assert out["tests"]["failures"] == ["FAILED tests/test_a.py::t"]
    call = out["llm_usage"]["calls"][-1]
    assert call["node"] == "DIAGNOSE" and call["ok"] is False


def test_premium_review_adds_issues_to_risk_notes(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, mode="premium")
    monkeypatch.setattr(
        wf_nodes,
        "generate_review",
        lambda **_kw: ReviewOutput(verdict="concerns", issues=["no test for negative discount"]),
    )
    data = read_run(run_id, outputs_dir)
    data["status"] = STATUS_TESTS_PASSED
    out = review_node(data, ctx)
    assert out["status"] == STATUS_TESTS_PASSED
    assert "LLM review: no test for negative discount" in out["risk"]["notes"]
    assert out["llm_usage"]["calls"][-1]["node"] == "REVIEW"


def test_standard_mode_skips_llm_review(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path)
    _forbid(monkeypatch, "generate_review")
    data = read_run(run_id, outputs_dir)
    data["status"] = STATUS_TESTS_PASSED
    out = review_node(data, ctx)
    assert out["status"] == STATUS_TESTS_PASSED
