"""S12-S14: showing the patch at the PATCH gate and replacing it with `apply`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import cli.main as cli_main
import featureflow.workflow.nodes as wf_nodes
from featureflow.patch_builder import GeneratedPatch
from featureflow.run_state import RunStatus, is_valid_transition
from featureflow.storage import write_run

from llm_patch_support import CALC_AFTER, CALC_BEFORE, SAMPLE_PATCH, Project, make_project

MANUAL_PATCH = """--- a/src/calc.py
+++ b/src/calc.py
@@ -1,2 +1,2 @@
 def double(x):
-    return x
+    return x + x
"""
CALC_MANUAL = "def double(x):\n    return x + x\n"


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    return make_project(tmp_path, monkeypatch, generate_patch=True)


def _run_at(
    project: Project,
    run_id: str,
    status: str,
    edits: dict[str, Any] | None = None,
    patch_diff: str | None = None,
    **fields: Any,
) -> str:
    pending = "patch" if status == "WAITING_APPROVAL_PATCH" else None
    project.new_run(
        run_id,
        status=status,
        edits=edits or {},
        approvals_state={"pending_gate": pending, "approved": False},
        **fields,
    )
    if patch_diff is not None:
        (project.run_dir(run_id) / "patch.diff").write_bytes(patch_diff.encode("utf-8"))
    return run_id


def _next(run_id: str, *, charset: str = "utf-8") -> Any:
    # color=True: otherwise click itself strips ANSI sequences and hides what the code printed.
    return CliRunner(charset=charset).invoke(cli_main.app, ["next", "--run-id", run_id], color=True)


def _apply(project: Project, run_id: str, patch: str = MANUAL_PATCH) -> Any:
    patch_file = project.root / "manual.diff"
    patch_file.write_bytes(patch.encode("utf-8"))
    return CliRunner().invoke(cli_main.app, ["apply", run_id, str(patch_file)])


def _calc(project: Project) -> str:
    return (project.repo / "src" / "calc.py").read_text(encoding="utf-8")


def _assert_shows_patch(output: str, run_id: str) -> None:
    assert f"{run_id}/patch.diff" in output.replace("\\", "/")
    assert "+    return x * 2" in output
    assert "-    return x" in output
    assert "--gate patch" in output
    assert output.index("+    return x * 2") < output.index("--gate patch")


# --- S12: `next` shows what is being approved --------------------------------


def test_next_at_the_gate_prints_the_patch_path_diff_and_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(
        project, "run_show", "WAITING_APPROVAL_PATCH", {"patch_text": SAMPLE_PATCH}, patch_diff=SAMPLE_PATCH
    )

    result = _next(run_id)

    assert result.exit_code == 0
    _assert_shows_patch(result.output, run_id)


def test_next_that_stops_at_the_gate_prints_the_new_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    monkeypatch.setattr(
        wf_nodes,
        "generate_patch",
        lambda **_kwargs: GeneratedPatch(patch_text=SAMPLE_PATCH, files=["src/calc.py"], attempts=1),
        raising=False,
    )
    # cheap mode: steps come from "Likely Files", so code generation is the only LLM call.
    run_id = project.new_run("run_stop", mode="cheap", status="APPROVED_PLAN")

    result = _next(run_id)

    assert result.exit_code == 0, result.output
    _assert_shows_patch(result.output, run_id)
    assert _calc(project) == CALC_BEFORE


def test_next_prints_the_patch_note_before_the_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    note = "No patch was generated: provider down"
    run_id = _run_at(project, "run_note", "WAITING_APPROVAL_PATCH", {"patch_note": note})

    result = _next(run_id)

    assert result.exit_code == 0
    assert note in result.output
    assert result.output.index(note) < result.output.index("--gate patch")


def test_next_without_patch_or_note_only_prints_the_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(project, "run_plain", "WAITING_APPROVAL_PATCH")

    result = _next(run_id)

    assert result.exit_code == 0
    assert result.output.strip() == f"Next: run python -m cli.main approve --run-id {run_id} --gate patch"


def test_next_escapes_non_printable_characters_of_the_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    hostile = (
        "--- a/src/calc.py\n+++ b/src/calc.py\n@@ -1 +1,6 @@\n"
        "+red\x1b[31mEVIL\n"
        "+bidi\u202eTXT\n"
        "+safe\rHIDDEN\n"
        "+csi\x9bJ\n"
        "+crlf\r\n"
        "+\tindented\n"
    )
    run_id = _run_at(project, "run_escape", "WAITING_APPROVAL_PATCH", {"patch_text": hostile}, patch_diff=hostile)

    result = _next(run_id)

    assert result.exit_code == 0
    raw = result.stdout_bytes
    for forbidden in (b"\x1b", "\u202e".encode("utf-8"), "\x9b".encode("utf-8"), b"safe\r"):
        assert forbidden not in raw
    output = result.output
    assert re.search(r"red\\(x1b|u001b|033|e)\[31mEVIL", output, re.IGNORECASE)
    assert re.search(r"bidi\\(u|U0000)202eTXT", output, re.IGNORECASE)
    assert re.search(r"safe\\(r|x0d|u000d)HIDDEN", output, re.IGNORECASE)
    assert re.search(r"csi\\(x9b|u009b)J", output, re.IGNORECASE)
    assert re.search(r"crlf\\(r|x0d|u000d)", output, re.IGNORECASE)
    assert "+\tindented" in output


def test_next_escapes_non_printable_characters_of_the_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    note = "No patch was generated: bad\x1b[2Jpath \u202eexe"
    run_id = _run_at(project, "run_escape_note", "WAITING_APPROVAL_PATCH", {"patch_note": note})

    result = _next(run_id)

    assert result.exit_code == 0
    assert b"\x1b" not in result.stdout_bytes
    assert "\u202e".encode("utf-8") not in result.stdout_bytes
    assert "No patch was generated" in result.output
    assert re.search(r"bad\\(x1b|u001b|033|e)\[2Jpath", result.output, re.IGNORECASE)


def test_next_does_not_crash_on_characters_the_console_cannot_encode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    patch = "--- a/src/calc.py\n+++ b/src/calc.py\n@@ -1 +1 @@\n-label = 'a'\n+label = '→ 中 🎉'\n"
    run_id = _run_at(project, "run_cp1252", "WAITING_APPROVAL_PATCH", {"patch_text": patch}, patch_diff=patch)

    result = _next(run_id, charset="cp1252")

    assert result.exit_code == 0, repr(result.exception)
    assert b"+label = " in result.stdout_bytes
    assert b"--gate patch" in result.stdout_bytes


# --- S13: `apply` checks the status first ------------------------------------

_DISALLOWED = [
    "CREATED",
    "PLANNED",
    "WAITING_APPROVAL_PLAN",
    "PATCH_PROPOSED",
    "APPROVED_PATCH",
    "TESTS_RUNNING",
    "TESTS_PASSED",
    "WAITING_APPROVAL_FINAL",
    "FINALIZED",
    "FAILED",
]


@pytest.mark.parametrize("status", _DISALLOWED)
def test_apply_from_a_disallowed_status_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(project, "run_refuse", status, {"patch_text": SAMPLE_PATCH}, patch_diff=SAMPLE_PATCH)
    run_dir = project.run_dir(run_id)
    before = {p.name: p.read_bytes() for p in run_dir.iterdir() if p.is_file()}

    result = _apply(project, run_id)

    assert result.exit_code == 1
    assert status in result.output
    assert _calc(project) == CALC_BEFORE
    assert {p.name: p.read_bytes() for p in run_dir.iterdir() if p.is_file()} == before


def test_apply_checks_the_status_before_the_change_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(project, "run_done", "FINALIZED")
    (project.run_dir(run_id) / "change-request.md").write_text("# Change Request\n", encoding="utf-8")

    result = _apply(project, run_id)

    assert result.exit_code == 1
    assert "FINALIZED" in result.output
    data = project.data(run_id)
    assert data["status"] == "FINALIZED"
    assert "failure_reason" not in data


def test_waiting_patch_approval_may_go_back_to_patch_proposed() -> None:
    assert is_valid_transition(RunStatus.WAITING_APPROVAL_PATCH, RunStatus.PATCH_PROPOSED)


@pytest.mark.parametrize("status", ["APPROVED_PLAN", "TESTS_FAILED", "WAITING_APPROVAL_PATCH"])
def test_apply_is_allowed_from(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(project, "run_allowed", status)

    result = _apply(project, run_id)

    assert result.exit_code == 0, result.output
    assert _calc(project) == CALC_MANUAL
    data = project.data(run_id)
    assert data["status"] == "PATCH_PROPOSED"
    assert data["approvals_state"]["pending_gate"] is None
    assert data["edits"]["applied_files"] == ["src/calc.py"]


# --- S14: state after a manual apply -----------------------------------------


def test_manual_apply_discards_the_pending_proposal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(
        project, "run_replace", "WAITING_APPROVAL_PATCH", {"patch_text": SAMPLE_PATCH}, patch_diff=SAMPLE_PATCH
    )

    result = _apply(project, run_id)

    assert result.exit_code == 0, result.output
    data = project.data(run_id)
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"] == ""
    run_dir = project.run_dir(run_id)
    assert not (run_dir / "patch.diff").exists()
    assert (run_dir / "patch.discarded.diff").read_bytes() == SAMPLE_PATCH.encode("utf-8")
    assert "patch.discarded.diff" in project.report(run_id)


def test_manual_apply_clears_the_patch_note(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(
        project, "run_clear_note", "WAITING_APPROVAL_PATCH", {"patch_note": "No patch was generated: down"}
    )

    result = _apply(project, run_id)

    assert result.exit_code == 0, result.output
    assert project.data(run_id)["edits"]["patch_note"] == ""


@pytest.mark.parametrize(
    ("status", "patch_text"),
    [
        # After APPLY_CHANGES and before the next proposal, patch_text is the applied one.
        ("TESTS_FAILED", "applied"),
        # Back at the gate after failing tests: patch_text already cleared, patch.diff applied.
        ("WAITING_APPROVAL_PATCH", ""),
    ],
)
def test_manual_apply_keeps_an_applied_patch_diff_and_accumulates_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, patch_text: str
) -> None:
    project = _project(tmp_path, monkeypatch)
    applied = "--- /dev/null\n+++ b/src/other.py\n@@ -0,0 +1 @@\n+x = 1\n"
    edits = {"patch_text": applied if patch_text else "", "applied_files": ["src/other.py", "src/calc.py"]}
    run_id = _run_at(project, "run_keep", status, edits, patch_diff=applied)

    result = _apply(project, run_id)

    assert result.exit_code == 0, result.output
    data = project.data(run_id)
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"] == ""
    assert data["edits"]["applied_files"] == ["src/other.py", "src/calc.py"]
    assert data["applied_files"] == ["src/other.py", "src/calc.py"]
    run_dir = project.run_dir(run_id)
    assert (run_dir / "patch.diff").read_bytes() == applied.encode("utf-8")
    assert not (run_dir / "patch.discarded.diff").exists()


def test_manual_patch_replaces_the_proposal_and_the_llm_patch_is_never_applied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    monkeypatch.setattr(
        wf_nodes,
        "run_command",
        lambda command, *_a, **_k: {"command": command, "exit_code": 0, "stdout": "ok", "stderr": ""},
    )
    run_id = _run_at(
        project, "run_manual_flow", "WAITING_APPROVAL_PATCH", {"patch_text": SAMPLE_PATCH}, patch_diff=SAMPLE_PATCH
    )
    assert _apply(project, run_id).exit_code == 0

    assert _next(run_id).exit_code == 0
    assert project.data(run_id)["status"] == "WAITING_APPROVAL_PATCH"
    runner = CliRunner()
    assert runner.invoke(cli_main.app, ["approve", "--run-id", run_id, "--gate", "patch"]).exit_code == 0
    result = _next(run_id)

    assert result.exit_code == 0, result.output
    assert project.data(run_id)["status"] == "WAITING_APPROVAL_FINAL"
    assert _calc(project) == CALC_MANUAL
    assert _calc(project) != CALC_AFTER


def test_manual_apply_stays_consistent_when_patch_diff_cannot_be_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows refuses to rename a file that another process holds open.
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(
        project, "run_locked", "WAITING_APPROVAL_PATCH", {"patch_text": SAMPLE_PATCH}, patch_diff=SAMPLE_PATCH
    )
    real_replace = Path.replace

    def _locked(self: Path, target: Any) -> Path:
        if self.name == "patch.diff":
            raise PermissionError("file is in use")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", _locked)

    result = _apply(project, run_id)

    assert result.exit_code == 0, repr(result.exception)
    assert "patch.diff" in result.output
    data = project.data(run_id)
    assert data["status"] == "PATCH_PROPOSED"
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["applied_files"] == ["src/calc.py"]


@pytest.mark.parametrize("patch", ["", "\n\n"], ids=["empty", "blank-lines"])
def test_apply_with_an_empty_patch_file_keeps_the_pending_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, patch: str
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(
        project, "run_empty", "WAITING_APPROVAL_PATCH", {"patch_text": SAMPLE_PATCH}, patch_diff=SAMPLE_PATCH
    )
    run_dir = project.run_dir(run_id)
    before = {p.name: p.read_bytes() for p in run_dir.iterdir() if p.is_file()}

    result = _apply(project, run_id, patch)

    assert result.exit_code == 1
    assert "empty" in result.output.lower()
    assert {p.name: p.read_bytes() for p in run_dir.iterdir() if p.is_file()} == before


# --- the approved patch cannot be skipped ------------------------------------


def test_test_command_refuses_to_skip_an_approved_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(project, "run_skip", "APPROVED_PATCH", {"patch_text": SAMPLE_PATCH})

    def _must_not_run(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("tests ran without the approved patch")

    monkeypatch.setattr(cli_main, "run_command", _must_not_run)

    result = CliRunner().invoke(cli_main.app, ["test", run_id])

    assert result.exit_code == 1
    assert "next" in result.output
    assert project.data(run_id)["status"] == "APPROVED_PATCH"


def test_apply_at_the_gate_updates_the_status_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _run_at(
        project,
        "run_message",
        "WAITING_APPROVAL_PATCH",
        {"patch_text": SAMPLE_PATCH},
        status_meta={"message": "Waiting for PATCH approval. Review patch.diff before approving."},
    )

    assert _apply(project, run_id).exit_code == 0

    message = project.data(run_id)["status_meta"]["message"]
    assert "patch.diff" not in message
    assert "Manual patch applied" in message
