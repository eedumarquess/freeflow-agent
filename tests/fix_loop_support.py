"""Shared setup for the "fix loop" tests (change-request fase3, S1-S14).

The workflow, patch_builder and LLM service are real; only ``llm.service._invoke_llm`` is
faked, so tests see exactly the payload that would leave the machine.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import featureflow.llm.service as llm_service
import featureflow.workflow.nodes as wf_nodes
from featureflow.storage import STATUS_WAITING_APPROVAL_PATCH, STATUS_WAITING_APPROVAL_PLAN, approve_gate, init_run
from featureflow.workflow.engine import advance_until_pause_or_end

from llm_patch_support import CHANGE_REQUEST, TEST_PLAN, Project


def modify(path: str, old: str, new: str) -> dict[str, Any]:
    return {"path": path, "action": "modify", "edits": [{"old_text": old, "new_text": new}]}


def create(path: str, content: str) -> dict[str, Any]:
    return {"path": path, "action": "create", "content": content}


class Flow:
    """A run driven through the real graph, gate by gate.

    ``answers`` is consumed one per code generation call: a list of file changes, or an
    exception to raise. ``exit_codes`` is consumed one per test run (the last one repeats);
    leave it None to run the real command.
    """

    def __init__(
        self,
        project: Project,
        monkeypatch: pytest.MonkeyPatch,
        *,
        answers: list[Any],
        exit_codes: list[int] | None = None,
        step_files: tuple[str, ...] = ("src/calc.py",),
        change_request: str = CHANGE_REQUEST,
        run_id: str = "run_fix_loop",
    ) -> None:
        self.project = project
        self.run_id = run_id
        self.answers = list(answers)
        self.code_payloads: list[dict[str, Any]] = []
        self.exit_codes = list(exit_codes) if exit_codes is not None else None
        self.test_runs = 0
        self.step_files = step_files
        self.change_request = change_request
        monkeypatch.setattr(llm_service, "_invoke_llm", self._llm)
        if exit_codes is not None:
            monkeypatch.setattr(wf_nodes, "run_command", self._run_command)
        init_run(run_id, {"story": "Double the result"}, str(project.outputs), project.roots)

    def _llm(self, prompt_name: str, payload: dict[str, Any], _cfg: dict[str, Any], **_kwargs: Any) -> Any:
        if prompt_name == "planner.md":
            return {"change_request_md": self.change_request, "test_plan_md": TEST_PLAN}
        if prompt_name == "proposer.md":
            return {
                "steps": [
                    {"id": f"s{i}", "file": path, "intent": "change", "reason": "needed"}
                    for i, path in enumerate(self.step_files, 1)
                ]
            }
        assert prompt_name == "coder.md", f"unexpected LLM call: {prompt_name}"
        self.code_payloads.append(payload)
        assert self.answers, f"unexpected code generation call number {len(self.code_payloads)}"
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return {"files": answer}

    def _run_command(self, command: list[str], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        self.test_runs += 1
        assert self.exit_codes
        exit_code = self.exit_codes.pop(0) if len(self.exit_codes) > 1 else self.exit_codes[0]
        stdout = "1 passed" if exit_code == 0 else "FAILED tests/test_calc.py::test_double - assert 3 == 6"
        return {"command": command, "exit_code": exit_code, "stdout": stdout, "stderr": ""}

    def advance(self) -> dict[str, Any]:
        advance_until_pause_or_end(self.run_id, cfg=self.project.cfg, root=self.project.repo)
        return self.project.data(self.run_id)

    def approve(self, gate: str) -> None:
        approve_gate(self.run_id, str(self.project.outputs), gate, allowed_roots=self.project.roots)

    def approve_and_advance(self, gate: str = "patch") -> dict[str, Any]:
        self.approve(gate)
        return self.advance()

    def reach_patch_gate(self) -> dict[str, Any]:
        assert self.advance()["status"] == STATUS_WAITING_APPROVAL_PLAN
        data = self.approve_and_advance("plan")
        assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
        return data

    def read(self, rel: str) -> str:
        return (self.project.repo / rel).read_bytes().decode("utf-8")

    def patch_diff(self) -> Path:
        return self.project.run_dir(self.run_id) / "patch.diff"
