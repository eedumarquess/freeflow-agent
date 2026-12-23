"""S6-S9 and S14 over the real graph, patch_builder and LLM service (change-request fase3)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import featureflow.workflow.nodes as wf_nodes
from featureflow.llm.service import LLMServiceError
from featureflow.quality import PluginResult, QualityReport
from featureflow.storage import (
    STATUS_FAILED,
    STATUS_WAITING_APPROVAL_FINAL,
    STATUS_WAITING_APPROVAL_PATCH,
)

from fix_loop_support import Flow, create, modify
from llm_patch_support import CALC_BEFORE, CHANGE_REQUEST, Project, git, make_project

FACTOR_WRONG = "FACTOR = 3\n"
FACTOR_RIGHT = "FACTOR = 2\n"
CALC_WITH_FACTOR = "from src.factor import FACTOR\n\n\ndef double(x):\n    return x * FACTOR\n"
TEST_CALC = "from src.calc import double\n\n\ndef test_double():\n    assert double(3) == 6\n"

FIRST_ANSWER = [
    modify("src/calc.py", CALC_BEFORE, CALC_WITH_FACTOR),
    create("src/factor.py", FACTOR_WRONG),
]
FIX_ANSWER = [
    modify("src/factor.py", FACTOR_WRONG, FACTOR_RIGHT),
    create("src/note.py", "NOTE = 'fixed'\n"),
]


def _times(old: int, new: int) -> list[dict]:
    old_line = "    return x\n" if old == 1 else f"    return x * {old}\n"
    return [modify("src/calc.py", old_line, f"    return x * {new}\n")]


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str] | None = None) -> Project:
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    for rel, text in (files or {}).items():
        path = project.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
    if files:
        git(project.repo, "add", "-A")
        git(project.repo, "commit", "-q", "-m", "fixtures")
    return project


# --- S14: end to end with real pytest ---------------------------------------


def _real_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    # A stale .pyc would hide the fix when two versions have the same size and mtime.
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    return _project(
        tmp_path,
        monkeypatch,
        {
            "pytest.ini": "[pytest]\npythonpath = .\n",
            ".gitignore": "__pycache__/\n.pytest_cache/\n",
            "tests/test_calc.py": TEST_CALC,
        },
    )


def test_fail_fix_approve_and_pass_reaches_the_final_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _real_project(tmp_path, monkeypatch)
    flow = Flow(project, monkeypatch, answers=[FIRST_ANSWER, FIX_ANSWER], step_files=("src/calc.py", "src/factor.py"))
    first_patch = flow.reach_patch_gate()["edits"]["patch_text"]

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH, data["status_meta"]["message"]
    assert data["test_results"]["exit_code"] == 1
    assert data["loop_iters"] == 1
    fix_patch = data["edits"]["patch_text"]
    assert f"+{FACTOR_RIGHT}" in fix_patch, data["edits"]["patch_note"]
    assert flow.patch_diff().read_bytes() == fix_patch.encode("utf-8")
    assert "1 of 2" in data["status_meta"]["message"]
    assert flow.read("src/factor.py") == FACTOR_WRONG
    assert not (project.repo / "src" / "note.py").exists()
    assert len(flow.code_payloads) == 2
    payload = flow.code_payloads[1]
    assert payload["files"]["src/calc.py"] == CALC_WITH_FACTOR
    assert payload["files"]["src/factor.py"] == FACTOR_WRONG
    assert payload["files"]["tests/test_calc.py"] == TEST_CALC
    assert any("test_double" in line for line in payload["failure"]["failures"])
    assert "assert" in payload["failure"]["test_output"]

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_FINAL, data["status_meta"]["message"]
    assert data["test_results"]["exit_code"] == 0
    assert flow.read("src/factor.py") == FACTOR_RIGHT
    assert data["edits"]["applied_files"] == ["src/calc.py", "src/factor.py", "src/note.py"]
    assert data["applied_files"] == data["edits"]["applied_files"]
    assert data["edits"].get("applied_diff") == first_patch + fix_patch
    assert data["edits"]["patch_text"] == ""


def test_the_fix_request_never_contains_secrets_outputs_or_unwritable_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    hidden = [".env", "featureflow.yaml", "src/.env.py", "outputs/leak.py", "private/outside.py"]
    for rel in hidden:
        path = project.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"TOKEN = 'TOP-SECRET {rel}'\n", encoding="utf-8")
    (project.root / "outside_repo.py").write_text("TOKEN = 'TOP-SECRET outside repo'\n", encoding="utf-8")
    project.cfg["security"]["allowed_write_roots"] = [
        (project.repo / "src").as_posix(),
        (project.repo / "outputs").as_posix(),
        project.outputs.as_posix(),
    ]
    named = [*hidden, "../outside_repo.py"]
    change_request = CHANGE_REQUEST.replace(
        "- `src/calc.py`", "\n".join(f"- `{name}`" for name in ["src/calc.py", *named])
    )

    def _failing(command: list[str], *_args: object, **_kwargs: object) -> dict:
        stdout = "\n".join(f"{name}:1: error" for name in named) + "\nFAILED tests/test_calc.py::test_double"
        return {"command": command, "exit_code": 1, "stdout": stdout, "stderr": ""}

    flow = Flow(
        project, monkeypatch, answers=[_times(1, 3), _times(3, 2)], change_request=change_request
    )
    monkeypatch.setattr(wf_nodes, "run_command", _failing)
    flow.reach_patch_gate()

    flow.approve_and_advance()

    assert len(flow.code_payloads) == 2
    payload = flow.code_payloads[1]
    assert payload.get("failure")
    assert list(payload["files"]) == ["src/calc.py"]
    assert "TOP-SECRET" not in json.dumps(payload)


# --- S6: a fix round without a patch ----------------------------------------


def test_approving_an_empty_fix_gate_reruns_the_tests_and_counts_an_iteration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    down = LLMServiceError("provider down")
    flow = Flow(project, monkeypatch, answers=[_times(1, 3), down, down, _times(3, 2)], exit_codes=[1, 1, 0])
    flow.reach_patch_gate()

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    assert data["loop_iters"] == 1
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"].startswith("No patch was generated: ")
    assert "provider down" in data["edits"]["patch_note"]
    assert not flow.patch_diff().exists()

    data = flow.approve_and_advance()

    assert flow.test_runs == 2
    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    assert data["loop_iters"] == 2
    assert "+    return x * 2" in data["edits"]["patch_text"]

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_FINAL, data["status_meta"]["message"]
    assert flow.test_runs == 3


# --- S7: bounded ------------------------------------------------------------


def test_the_fix_loop_stops_at_max_iters_without_generating_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    flow = Flow(project, monkeypatch, answers=[_times(1, 3), _times(3, 4), _times(4, 5)], exit_codes=[1])
    flow.reach_patch_gate()

    for iteration in (1, 2):
        data = flow.approve_and_advance()
        assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
        assert data["loop_iters"] == iteration
        assert data["edits"]["patch_text"], data["edits"]["patch_note"]

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_FAILED
    assert data["failure_reason"] == "Max iterations exceeded"
    assert len(flow.code_payloads) == 3
    assert flow.advance()["status"] == STATUS_FAILED
    assert len(flow.code_payloads) == 3


# --- S8: blocking quality checks --------------------------------------------


def test_a_blocking_quality_failure_gets_a_fix_patch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch, {"src/util.py": "import os\n"})
    finding = "src/util.py:1:8: F401 'os' imported but unused"
    reports = [
        QualityReport(
            results=[PluginResult(plugin="ruff", status="failed", findings=[finding], total_findings=1)],
            blocking=True,
        ),
        QualityReport(),
    ]
    monkeypatch.setattr(wf_nodes, "run_quality_checks", lambda *_a, **_k: reports.pop(0))
    flow = Flow(project, monkeypatch, answers=[_times(1, 2), _times(2, 3)], exit_codes=[0])
    flow.reach_patch_gate()

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    assert data["loop_iters"] == 1
    assert "+    return x * 3" in data["edits"]["patch_text"], data["edits"]["patch_note"]
    payload = flow.code_payloads[1]
    assert payload["failure"]["failures"] == [f"[ruff] {finding}"]
    assert payload["files"]["src/util.py"] == "import os\n"

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_FINAL, data["status_meta"]["message"]


# --- S9: nothing applied yet ------------------------------------------------


def test_tests_failing_after_an_empty_first_gate_retry_generation_with_the_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    down = LLMServiceError("provider down")
    flow = Flow(project, monkeypatch, answers=[down, down, _times(1, 2)], exit_codes=[1, 0])
    data = flow.reach_patch_gate()
    assert data["edits"]["patch_text"] == ""

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    assert "+    return x * 2" in data["edits"]["patch_text"], data["edits"]["patch_note"]
    assert flow.code_payloads[0].get("failure") is None
    failure = flow.code_payloads[2].get("failure")
    assert failure
    assert any("test_double" in line for line in failure["failures"])

    data = flow.approve_and_advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_FINAL, data["status_meta"]["message"]
    assert data["edits"]["applied_files"] == ["src/calc.py"]
