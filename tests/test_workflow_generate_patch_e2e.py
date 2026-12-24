"""End to end over the real graph and the real patch_builder; only the LLM layer is faked."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import featureflow.patch_builder as patch_builder
import featureflow.workflow.graph as wf_graph
import featureflow.workflow.nodes as wf_nodes
from featureflow.llm.models import (
    CodeChangesOutput,
    PlannerOutput,
    ProposedStepOutput,
    ProposerOutput,
    ReviewOutput,
)
from featureflow.llm.service import LLMServiceError
from featureflow.storage import (
    STATUS_FAILED,
    STATUS_WAITING_APPROVAL_FINAL,
    STATUS_WAITING_APPROVAL_PATCH,
    STATUS_WAITING_APPROVAL_PLAN,
    approve_gate,
    init_run,
)
from featureflow.workflow.engine import advance_until_pause_or_end

from llm_patch_support import CALC_AFTER, CALC_BEFORE, CHANGE_REQUEST, TEST_PLAN, Project, git, make_project

RUN_ID = "run_e2e_patch"
NEW_FILE = "def triple(x):\n    return x * 3\n"
CHANGES = {
    "files": [
        {
            "path": "src/calc.py",
            "action": "modify",
            "edits": [{"old_text": "    return x\n", "new_text": "    return x * 2\n"}],
        },
        {"path": "src/extra.py", "action": "create", "content": NEW_FILE},
    ]
}


class Scenario:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.project: Project = make_project(tmp_path, monkeypatch, generate_patch=True)
        self.code_calls = 0
        self.code_error: Exception | None = None
        self.test_exit_code = 0
        self.test_runs = 0
        monkeypatch.setattr(
            wf_nodes,
            "generate_plan",
            lambda **_kwargs: PlannerOutput(change_request_md=CHANGE_REQUEST, test_plan_md=TEST_PLAN),
        )
        steps = [
            ProposedStepOutput(id=f"s{i}", file=f, intent="change", reason="needed")
            for i, f in enumerate(["src/calc.py", "src/extra.py"], 1)
        ]
        monkeypatch.setattr(wf_nodes, "generate_proposed_steps", lambda **_kwargs: ProposerOutput(steps=steps))
        monkeypatch.setattr(patch_builder, "generate_code_changes", self._code_changes)
        monkeypatch.setattr(wf_nodes, "run_command", self._run_command)
        init_run(RUN_ID, {"story": "Double the result"}, str(self.project.outputs), self.project.roots)

    def _code_changes(self, *_args: Any, **_kwargs: Any) -> CodeChangesOutput:
        self.code_calls += 1
        if self.code_error is not None:
            raise self.code_error
        return CodeChangesOutput.model_validate(CHANGES)

    def _run_command(self, command: list[str], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        self.test_runs += 1
        stdout = "ok" if self.test_exit_code == 0 else "FAILED tests/test_calc.py::test_double"
        return {"command": command, "exit_code": self.test_exit_code, "stdout": stdout, "stderr": ""}

    def advance(self) -> dict[str, Any]:
        advance_until_pause_or_end(RUN_ID, cfg=self.project.cfg, root=self.project.repo)
        return self.project.data(RUN_ID)

    def approve(self, gate: str) -> None:
        approve_gate(RUN_ID, str(self.project.outputs), gate, allowed_roots=self.project.roots)

    def reach_patch_gate(self) -> dict[str, Any]:
        assert self.advance()["status"] == STATUS_WAITING_APPROVAL_PLAN
        self.approve("plan")
        data = self.advance()
        assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
        return data

    def read(self, rel: str) -> str:
        return (self.project.repo / rel).read_bytes().decode("utf-8")

    def assert_repo_untouched(self) -> None:
        assert self.read("src/calc.py") == CALC_BEFORE
        assert not (self.project.repo / "src" / "extra.py").exists()
        assert git(self.project.repo, "status", "--porcelain") == ""
        assert not git(self.project.repo, "branch", "--list", "agent/*").strip()


def test_patch_is_shown_at_the_gate_and_applied_only_after_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = Scenario(tmp_path, monkeypatch)

    data = scenario.reach_patch_gate()

    patch = data["edits"]["patch_text"]
    assert "+    return x * 2" in patch
    assert "+def triple(x):" in patch
    assert "patch.diff" in data["status_meta"]["message"]
    patch_file = scenario.project.run_dir(RUN_ID) / "patch.diff"
    assert patch_file.read_bytes() == patch.encode("utf-8")
    scenario.assert_repo_untouched()

    # Looking again without approving changes nothing.
    assert scenario.advance()["status"] == STATUS_WAITING_APPROVAL_PATCH
    scenario.assert_repo_untouched()

    scenario.approve("patch")
    data = scenario.advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_FINAL
    assert scenario.read("src/calc.py") == CALC_AFTER
    assert scenario.read("src/extra.py") == NEW_FILE
    assert data["edits"]["applied_files"] == ["src/calc.py", "src/extra.py"]
    # fase3 S1: an applied patch is no longer pending.
    assert data["edits"]["patch_text"] == ""
    assert data["edits"].get("applied_diff") == patch
    assert scenario.code_calls == 1


def test_failing_tests_return_to_the_patch_gate_without_reapplying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = Scenario(tmp_path, monkeypatch)
    scenario.reach_patch_gate()
    scenario.test_exit_code = 1
    fix = {"path": "src/extra.py", "action": "modify", "edits": [{"old_text": "x * 3", "new_text": "3 * x"}]}

    def _fix_changes(*_args: Any, **_kwargs: Any) -> CodeChangesOutput:
        scenario.code_calls += 1
        return CodeChangesOutput.model_validate({"files": [fix]})

    scenario.approve("patch")
    monkeypatch.setattr(patch_builder, "generate_code_changes", _fix_changes)

    data = scenario.advance()

    # fase3 S3: the failure gets a new patch, pending approval.
    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    assert data["loop_iters"] == 1
    assert "+    return 3 * x" in data["edits"]["patch_text"], data["edits"]["patch_note"]
    assert data["edits"]["patch_note"] == ""
    assert scenario.read("src/extra.py") == NEW_FILE
    assert scenario.code_calls == 2

    scenario.test_exit_code = 0
    scenario.approve("patch")
    data = scenario.advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_FINAL, data["status_meta"]["message"]
    assert scenario.test_runs == 2
    assert scenario.read("src/calc.py") == CALC_AFTER
    assert scenario.read("src/extra.py") == NEW_FILE.replace("x * 3", "3 * x")
    assert data["edits"]["applied_files"] == ["src/calc.py", "src/extra.py"]


def test_llm_failure_still_reaches_the_patch_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scenario = Scenario(tmp_path, monkeypatch)
    scenario.code_error = LLMServiceError("provider down")

    data = scenario.reach_patch_gate()

    assert scenario.code_calls == 2
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"].startswith("No patch was generated: ")
    assert "provider down" in data["edits"]["patch_note"]
    calls = [c for c in data["llm_usage"]["calls"] if c["node"] == "GENERATE_PATCH"]
    assert [c["ok"] for c in calls] == [False, False]
    scenario.assert_repo_untouched()


@pytest.mark.parametrize("langgraph", [True, False])
def test_patch_that_no_longer_applies_fails_the_run_without_running_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, langgraph: bool
) -> None:
    if not langgraph:
        monkeypatch.setattr(wf_graph, "LANGGRAPH_AVAILABLE", False)
    scenario = Scenario(tmp_path, monkeypatch)
    scenario.reach_patch_gate()
    edited = "def double(x):\n    return x + 0\n"
    (scenario.project.repo / "src" / "calc.py").write_bytes(edited.encode("utf-8"))
    scenario.approve("patch")

    data = scenario.advance()

    assert data["status"] == STATUS_FAILED
    assert data["failure_reason"].startswith("Patch application failed: ")
    assert scenario.test_runs == 0
    assert scenario.read("src/calc.py") == edited


def test_premium_review_receives_the_whole_generated_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = Scenario(tmp_path, monkeypatch)
    scenario.project.cfg["llm"]["mode"] = "premium"
    reviewed: list[str] = []

    def _review(**kwargs: Any) -> ReviewOutput:
        reviewed.append(kwargs["diff"])
        return ReviewOutput(verdict="approve", issues=[])

    monkeypatch.setattr(wf_nodes, "generate_review", _review)
    scenario.reach_patch_gate()
    scenario.approve("patch")

    data = scenario.advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_FINAL
    # git diff leaves out untracked files, so the new one must come from the patch.
    assert "+def triple(x):" in reviewed[0]
    assert "+    return x * 2" in reviewed[0]


def test_branch_failure_with_a_pending_patch_fails_the_run_without_running_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario = Scenario(tmp_path, monkeypatch)
    scenario.reach_patch_gate()
    scenario.approve("patch")

    def _no_branch(*_args: Any) -> str:
        raise RuntimeError("cannot create branch")

    monkeypatch.setattr(wf_nodes, "ensure_agent_branch", _no_branch)

    data = scenario.advance()

    assert data["status"] == STATUS_FAILED
    assert "cannot create branch" in data["failure_reason"]
    assert scenario.test_runs == 0
    assert scenario.read("src/calc.py") == CALC_BEFORE
