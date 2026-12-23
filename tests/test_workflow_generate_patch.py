"""S3-S11: how PROPOSE_CHANGES, AWAIT_APPROVAL and APPLY_CHANGES handle the generated patch."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

import featureflow.workflow.nodes as wf_nodes
from featureflow.errors import PatchBuildError
from featureflow.llm.models import ProposedStepOutput, ProposerOutput
from featureflow.llm.modes import cfg_for_mode
from featureflow.patch_builder import GeneratedPatch
from featureflow.storage import (
    STATUS_APPROVED_PATCH,
    STATUS_APPROVED_PLAN,
    STATUS_PATCH_PROPOSED,
    STATUS_TESTS_RUNNING,
    STATUS_WAITING_APPROVAL_PATCH,
)
from featureflow.workflow.nodes import NodeContext, apply_changes_node, await_approval_node, propose_changes_node

from llm_patch_support import CALC_AFTER, SAMPLE_PATCH, Project, make_project

# CRLF inside the patch and non-ASCII text: a text-mode write on Windows would alter the bytes.
EXACT_PATCH = "--- a/src/calc.py\n+++ b/src/calc.py\n@@ -1 +1 @@\n-value = 'a'\r\n+value = 'ação →'\r\n"

ALREADY_APPLIED_NOTE = (
    "The generated patch is already applied and no new one was generated. Fix with "
    "`python -m cli.main apply`, or approve to run the tests again."
)

NO_PATCH_PREFIX = "No patch was generated: "


class FakeGenerator:
    """Stands in for featureflow.patch_builder.generate_patch inside the nodes module."""

    def __init__(self, result: GeneratedPatch | None = None, error: Exception | None = None) -> None:
        self.result = result or GeneratedPatch(patch_text=SAMPLE_PATCH, files=["src/calc.py"], attempts=1)
        self.error = error
        self.calls: list[tuple[tuple, dict]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> GeneratedPatch:
        self.calls.append((args, kwargs))
        if self.error is not None:
            raise self.error
        return self.result


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeGenerator) -> FakeGenerator:
    monkeypatch.setattr(wf_nodes, "generate_patch", fake, raising=False)
    return fake


def _llm_proposes(monkeypatch: pytest.MonkeyPatch, *files: str) -> None:
    steps = [ProposedStepOutput(id=f"s{i}", file=f, intent="change", reason="needed") for i, f in enumerate(files, 1)]
    monkeypatch.setattr(wf_nodes, "generate_proposed_steps", lambda **_kwargs: ProposerOutput(steps=steps))


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **llm: Any) -> Project:
    llm.setdefault("generate_patch", True)
    llm.setdefault("cheap_model", "cheap-model")
    llm.setdefault("premium_model", "premium-model")
    _llm_proposes(monkeypatch, "src/calc.py")
    return make_project(tmp_path, monkeypatch, **llm)


def _ctx(project: Project) -> NodeContext:
    return NodeContext(
        cfg=project.cfg, repo_root=project.repo, outputs_dir=str(project.outputs), allowed_roots=project.roots
    )


def _propose(project: Project, run_id: str) -> dict[str, Any]:
    propose_changes_node(project.data(run_id), _ctx(project))
    return project.data(run_id)


def _approved_plan(project: Project, run_id: str = "run_propose", **kwargs: Any) -> str:
    return project.new_run(run_id, status=STATUS_APPROVED_PLAN, **kwargs)


def _patch_calls(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in data.get("llm_usage", {}).get("calls", []) if c["node"] == "GENERATE_PATCH"]


# --- S3: when code is generated ---------------------------------------------


@pytest.mark.parametrize(
    ("mode", "model"), [("cheap", "cheap-model"), ("standard", "base-model"), ("premium", "premium-model")]
)
def test_every_mode_generates_code_with_the_mode_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, model: str
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())

    _propose(project, _approved_plan(project, mode=mode))

    assert len(fake.calls) == 1
    cfg = fake.calls[0][1]["cfg"]
    assert cfg["llm"]["model"] == model
    assert cfg == cfg_for_mode(project.cfg, mode)


def test_no_code_is_generated_when_the_llm_is_disabled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch, enabled=False)
    fake = _install(monkeypatch, FakeGenerator())

    data = _propose(project, _approved_plan(project))

    assert fake.calls == []
    assert data["edits"]["patch_text"] == ""


# --- S4: the call -----------------------------------------------------------


def test_generate_patch_receives_the_proposal_as_keyword_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    run_id = _approved_plan(project)

    data = _propose(project, run_id)

    assert len(fake.calls) == 1
    args, kwargs = fake.calls[0]
    assert args == ()
    assert set(kwargs) == {"story", "change_request_md", "test_plan_md", "steps", "repo_root", "allowed_roots", "cfg"}
    assert kwargs["story"] == "Double the result"
    assert kwargs["change_request_md"] == data["plan"]["change_request_md"]
    assert kwargs["test_plan_md"] == data["plan"]["test_plan_md"]
    assert kwargs["steps"] == data["edits"]["proposed_steps"]
    assert all(isinstance(step, dict) for step in kwargs["steps"])
    assert [step["file"] for step in kwargs["steps"]] == ["src/calc.py"]
    assert Path(kwargs["repo_root"]) == project.repo
    assert kwargs["allowed_roots"] == project.roots


def test_steps_from_likely_files_are_sent_to_code_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())

    _propose(project, _approved_plan(project, mode="cheap"))

    assert len(fake.calls) == 1
    assert [step["file"] for step in fake.calls[0][1]["steps"]] == ["src/calc.py"]


@pytest.mark.parametrize("case", ["llm-error", "no-valid-steps", "cheap-without-likely-files"])
def test_fallback_steps_never_reach_code_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    fields: dict[str, Any] = {}
    if case == "llm-error":
        def _boom(**_kwargs: Any) -> None:
            raise RuntimeError("proposer down")

        monkeypatch.setattr(wf_nodes, "generate_proposed_steps", _boom)
    elif case == "no-valid-steps":
        _llm_proposes(monkeypatch, "../outside.py")
    else:
        fields = {"mode": "cheap"}
    run_id = _approved_plan(project, **fields)
    if case == "cheap-without-likely-files":
        data = project.data(run_id)
        data["plan"]["change_request_md"] = "# Change Request\n\n## Objective\n- x\n"
        wf_nodes.write_run(run_id, str(project.outputs), data, project.roots)

    data = _propose(project, run_id)

    assert fake.calls == []
    assert data["status"] == STATUS_PATCH_PROPOSED
    assert data["edits"]["patch_text"] == ""
    assert "target file" in data["edits"]["patch_note"].lower()
    assert _patch_calls(data) == []
    assert not (project.run_dir(run_id) / "patch.diff").exists()


# --- S5: success ------------------------------------------------------------


def test_generated_patch_is_stored_in_state_and_written_byte_for_byte(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    _install(monkeypatch, FakeGenerator(GeneratedPatch(patch_text=EXACT_PATCH, files=["src/calc.py"], attempts=1)))
    run_id = _approved_plan(project)

    data = _propose(project, run_id)

    assert data["status"] == STATUS_PATCH_PROPOSED
    assert data["edits"]["patch_text"] == EXACT_PATCH
    assert data["edits"]["patch_note"] == ""
    assert (project.run_dir(run_id) / "patch.diff").read_bytes() == EXACT_PATCH.encode("utf-8")


def test_run_report_and_usage_record_files_and_every_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    result = GeneratedPatch(patch_text=SAMPLE_PATCH, files=["src/calc.py", "src/only_in_patch.py"], attempts=2)
    _install(monkeypatch, FakeGenerator(result))
    run_id = _approved_plan(project)

    data = _propose(project, run_id)

    report = project.report(run_id)
    assert "src/only_in_patch.py" in report
    assert re.search(r"attempts?\W{0,6}2\b|\b2\W{0,3}attempts?", report, flags=re.IGNORECASE)
    assert [call["ok"] for call in _patch_calls(data)] == [False, True]
    assert data["llm_usage"]["total_calls"] == len(data["llm_usage"]["calls"])


# --- S6: failure ------------------------------------------------------------


def _build_error(attempts: int, message: str = "old_text was not found") -> PatchBuildError:
    error = PatchBuildError(message)
    error.attempts = attempts
    return error


@pytest.mark.parametrize(
    ("error", "expected_calls"),
    [
        (_build_error(2), 2),
        (_build_error(0, "Files to change exceed max_codegen_input_chars"), 0),
        (RuntimeError("socket closed"), 1),
        (OSError("disk said no"), 1),
    ],
    ids=["two-attempts", "no-llm-call", "runtime-error", "os-error"],
)
def test_failed_generation_keeps_the_run_alive_and_explains_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, expected_calls: int
) -> None:
    project = _project(tmp_path, monkeypatch)
    _install(monkeypatch, FakeGenerator(error=error))
    run_id = _approved_plan(project)

    data = _propose(project, run_id)

    assert data["status"] == STATUS_PATCH_PROPOSED
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"].startswith(NO_PATCH_PREFIX)
    assert str(error) in data["edits"]["patch_note"]
    assert not (project.run_dir(run_id) / "patch.diff").exists()
    assert "No patch was generated" in project.report(run_id)
    assert [call["ok"] for call in _patch_calls(data)] == [False] * expected_calls


def test_failure_note_is_short(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    _install(monkeypatch, FakeGenerator(error=RuntimeError("x" * 5000 + "\nsecond line")))

    data = _propose(project, _approved_plan(project))

    note = data["edits"]["patch_note"]
    assert note.startswith(NO_PATCH_PREFIX)
    assert len(note) < 400
    assert "\n" not in note


# --- S7: flag off -----------------------------------------------------------


@pytest.mark.parametrize("flag", [None, False, "true"], ids=["absent", "false", "string-true"])
def test_flag_off_keeps_the_previous_behaviour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: Any
) -> None:
    project = _project(tmp_path, monkeypatch, generate_patch=flag)
    if flag is None:
        del project.cfg["llm"]["generate_patch"]
    fake = _install(monkeypatch, FakeGenerator())
    run_id = _approved_plan(project)

    data = _propose(project, run_id)

    assert fake.calls == []
    assert data["status"] == STATUS_PATCH_PROPOSED
    assert data["edits"]["patch_text"] == ""
    assert data["edits"].get("patch_note", "") == ""
    assert _patch_calls(data) == []
    assert not (project.run_dir(run_id) / "patch.diff").exists()


# --- S8: a new proposal starts clean ----------------------------------------


def test_new_proposal_drops_the_previous_patch_even_with_the_flag_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch, generate_patch=False)
    run_id = _approved_plan(project, edits={"patch_text": SAMPLE_PATCH, "patch_note": "stale note"})

    data = _propose(project, run_id)

    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"] == ""


@pytest.mark.parametrize("fails", [False, True], ids=["success", "failure"])
def test_new_proposal_replaces_stale_patch_and_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    project = _project(tmp_path, monkeypatch)
    _install(monkeypatch, FakeGenerator(error=RuntimeError("down") if fails else None))
    run_id = _approved_plan(project, edits={"patch_text": "stale patch", "patch_note": "stale note"})

    data = _propose(project, run_id)

    if fails:
        assert data["edits"]["patch_text"] == ""
        assert data["edits"]["patch_note"].startswith(NO_PATCH_PREFIX)
    else:
        assert data["edits"]["patch_text"] == SAMPLE_PATCH
        assert data["edits"]["patch_note"] == ""


@pytest.mark.parametrize("flag", [True, False], ids=["generation-fails", "flag-off"])
def test_new_proposal_without_a_patch_leaves_no_patch_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: bool
) -> None:
    # Left on disk by a proposal interrupted before run.json was saved.
    project = _project(tmp_path, monkeypatch, generate_patch=flag)
    _install(monkeypatch, FakeGenerator(error=RuntimeError("down")))
    run_id = _approved_plan(project)
    (project.run_dir(run_id) / "patch.diff").write_bytes(SAMPLE_PATCH.encode("utf-8"))

    _propose(project, run_id)

    assert not (project.run_dir(run_id) / "patch.diff").exists()


# --- S9: files already applied ----------------------------------------------


@pytest.mark.parametrize("flag", [True, False], ids=["flag-on", "flag-off"])
def test_applied_patch_is_cleared_so_it_cannot_be_applied_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: bool
) -> None:
    project = _project(tmp_path, monkeypatch, generate_patch=flag)
    fake = _install(monkeypatch, FakeGenerator())
    run_id = _approved_plan(project, edits={"patch_text": SAMPLE_PATCH, "applied_files": ["src/calc.py"]})
    patch_file = project.run_dir(run_id) / "patch.diff"
    patch_file.write_bytes(SAMPLE_PATCH.encode("utf-8"))

    data = _propose(project, run_id)

    assert fake.calls == []
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"] == ALREADY_APPLIED_NOTE
    assert data["edits"]["applied_files"] == ["src/calc.py"]
    assert patch_file.read_bytes() == SAMPLE_PATCH.encode("utf-8")
    reasons = [step["reason"] for step in data["edits"]["proposed_steps"]]
    assert reasons
    claims_manual = re.compile(r"applied manually|manually applied|manual patch|cli\.main apply", re.IGNORECASE)
    assert not [reason for reason in reasons if claims_manual.search(reason)]


def test_manually_applied_files_get_no_already_applied_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    run_id = _approved_plan(project, edits={"patch_text": "", "applied_files": ["src/calc.py"]})

    data = _propose(project, run_id)

    assert fake.calls == []
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"] == ""


# --- S10: PATCH gate message ------------------------------------------------


def _gate_message(project: Project, run_id: str, edits: dict[str, Any]) -> str:
    project.new_run(run_id, status=STATUS_PATCH_PROPOSED, edits=edits)
    await_approval_node(project.data(run_id), _ctx(project))
    data = project.data(run_id)
    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    return data["status_meta"]["message"]


def test_gate_message_points_to_patch_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)

    message = _gate_message(project, "run_gate_patch", {"patch_text": SAMPLE_PATCH})

    assert "patch.diff" in message


def test_gate_message_includes_the_patch_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)

    message = _gate_message(project, "run_gate_note", {"patch_note": "No patch was generated: provider down"})

    assert "No patch was generated: provider down" in message


def test_gate_message_is_unchanged_without_patch_or_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)

    assert _gate_message(project, "run_gate_plain", {}) == "Waiting for PATCH approval."


# --- S11: applied_files accumulates -----------------------------------------


def test_applied_files_accumulate_across_applications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    patch = SAMPLE_PATCH + "--- /dev/null\n+++ b/src/new.py\n@@ -0,0 +1 @@\n+x = 1\n"
    run_id = project.new_run(
        "run_accumulate",
        status=STATUS_APPROVED_PATCH,
        edits={"patch_text": patch, "applied_files": ["src/zeta.py", "src/calc.py"]},
    )

    apply_changes_node(project.data(run_id), _ctx(project))

    data = project.data(run_id)
    assert data["status"] == STATUS_TESTS_RUNNING
    assert (project.repo / "src" / "calc.py").read_text(encoding="utf-8") == CALC_AFTER
    assert data["edits"]["applied_files"] == ["src/zeta.py", "src/calc.py", "src/new.py"]
    assert data["applied_files"] == ["src/zeta.py", "src/calc.py", "src/new.py"]
