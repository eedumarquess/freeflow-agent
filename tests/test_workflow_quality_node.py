from __future__ import annotations

from pathlib import Path
from typing import Any

import featureflow.workflow.nodes as wf_nodes
from featureflow.artifacts import create_run_artifacts
from featureflow.quality import run_quality_checks
from featureflow.storage import STATUS_TESTS_FAILED, STATUS_TESTS_PASSED, init_run, read_run, write_run
from featureflow.workflow.nodes import NodeContext, diagnose_node, quality_checks_node

RUFF = ["ruff", "check", "--output-format=concise"]


def _setup(tmp_path: Path, quality: dict[str, Any]) -> tuple[NodeContext, str, str]:
    outputs_dir = tmp_path / "outputs" / "runs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": outputs_dir.as_posix(), "max_iters": 2, "timeout_seconds": 60},
        "quality": quality,
        "security": {
            "allowed_commands": [],
            "allowed_command_prefixes": [RUFF],
            "allowed_write_roots": [tmp_path.as_posix()],
        },
    }
    run_id = "run_quality"
    init_run(run_id, {"story": "x"}, str(outputs_dir), [str(tmp_path)])
    create_run_artifacts(run_id, str(outputs_dir), [str(tmp_path)])
    data = read_run(run_id, str(outputs_dir))
    data["status"] = STATUS_TESTS_PASSED
    data["edits"] = {"applied_files": ["app/a.py"]}
    write_run(run_id, str(outputs_dir), data, [str(tmp_path)])
    ctx = NodeContext(cfg=cfg, repo_root=tmp_path, outputs_dir=str(outputs_dir), allowed_roots=[str(tmp_path)])
    return ctx, run_id, str(outputs_dir)


def _fake_quality(monkeypatch, exit_code: int, stdout: str = "") -> list[list[str]]:
    calls: list[list[str]] = []

    def runner(cmd: list[str], **_kwargs: Any) -> dict[str, Any]:
        calls.append(cmd)
        return {"exit_code": exit_code, "stdout": stdout, "stderr": ""}

    monkeypatch.setattr(
        wf_nodes,
        "run_quality_checks",
        lambda repo_root, changed, cfg, **kw: run_quality_checks(repo_root, changed, cfg, runner=runner),
    )
    return calls


def test_quality_disabled_is_a_pass_through(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, {})
    calls = _fake_quality(monkeypatch, 0)
    out = quality_checks_node(read_run(run_id, outputs_dir), ctx)
    assert out["status"] == STATUS_TESTS_PASSED
    assert calls == []
    assert out["quality"]["results"] == []


def test_non_blocking_findings_become_risk_notes(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, {"plugins": ["ruff"], "blocking": False})
    calls = _fake_quality(monkeypatch, 1, "app/a.py:1:1: F401 unused\n")
    out = quality_checks_node(read_run(run_id, outputs_dir), ctx)

    assert calls == [[*RUFF, "app/a.py"]]
    assert out["status"] == STATUS_TESTS_PASSED
    assert out["quality"]["ok"] is False
    assert any("ruff" in note for note in out["risk"]["notes"])
    report = (Path(outputs_dir) / run_id / "run-report.md").read_text(encoding="utf-8")
    assert "Node QUALITY_CHECKS" in report and "F401" in report


def test_blocking_findings_send_run_to_diagnose(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, {"plugins": ["ruff"], "blocking": True})
    _fake_quality(monkeypatch, 1, "app/a.py:1:1: F401 unused\n")
    out = quality_checks_node(read_run(run_id, outputs_dir), ctx)
    assert out["status"] == STATUS_TESTS_FAILED
    assert out["quality"]["blocking_failed"] is True

    out = diagnose_node(out, ctx)
    assert out["tests"]["failures"] == ["[ruff] app/a.py:1:1: F401 unused"]


def test_blocking_but_clean_passes(tmp_path: Path, monkeypatch) -> None:
    ctx, run_id, outputs_dir = _setup(tmp_path, {"plugins": ["ruff"], "blocking": True})
    _fake_quality(monkeypatch, 0)
    out = quality_checks_node(read_run(run_id, outputs_dir), ctx)
    assert out["status"] == STATUS_TESTS_PASSED
    assert out["quality"]["ok"] is True


def test_quality_warning_survives_regression_risk(tmp_path: Path, monkeypatch) -> None:
    from featureflow.workflow.nodes import regression_risk_node

    ctx, run_id, outputs_dir = _setup(tmp_path, {"plugins": ["ruff"], "blocking": False})
    _fake_quality(monkeypatch, 1, "app/a.py:1:1: F401 unused\n")
    out = quality_checks_node(read_run(run_id, outputs_dir), ctx)
    out = regression_risk_node(out, ctx)
    assert any("Quality warnings" in note for note in out["risk"]["notes"])
    risk_report = (Path(outputs_dir) / run_id / "risk-report.md").read_text(encoding="utf-8")
    assert "Quality" in risk_report
