"""S2: `cli apply` with applied_diff and the pending fix patch (change-request fase3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import cli.main as cli_main

from llm_patch_support import SAMPLE_PATCH, Project, make_project

MANUAL_PATCH = """--- /dev/null
+++ b/src/manual.py
@@ -0,0 +1 @@
+x = 1
"""
PENDING_PATCH = """--- /dev/null
+++ b/src/pending.py
@@ -0,0 +1 @@
+y = 1
"""


def _run(project: Project, status: str, edits: dict[str, Any], patch_diff: str | None) -> str:
    run_id = project.new_run("run_apply", status=status, edits=edits)
    if patch_diff is not None:
        (project.run_dir(run_id) / "patch.diff").write_bytes(patch_diff.encode("utf-8"))
    return run_id


def _apply(project: Project, run_id: str, patch: str = MANUAL_PATCH) -> dict[str, Any]:
    patch_file = project.root / "manual.diff"
    patch_file.write_bytes(patch.encode("utf-8"))
    result = CliRunner().invoke(cli_main.app, ["apply", run_id, str(patch_file)])
    assert result.exit_code == 0, result.output
    return project.data(run_id)


@pytest.mark.parametrize("patch", [MANUAL_PATCH, MANUAL_PATCH.rstrip("\n")], ids=["newline", "no-newline"])
def test_manual_apply_appends_to_applied_diff_and_applied_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, patch: str
) -> None:
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    edits = {"applied_files": ["src/calc.py"], "applied_diff": SAMPLE_PATCH}
    run_id = _run(project, "TESTS_FAILED", edits, None)

    data = _apply(project, run_id, patch)

    assert data["edits"].get("applied_diff") == SAMPLE_PATCH + MANUAL_PATCH
    assert data["edits"]["applied_files"] == ["src/calc.py", "src/manual.py"]
    assert data["applied_files"] == ["src/calc.py", "src/manual.py"]


def test_manual_apply_discards_a_pending_fix_patch_after_earlier_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    edits = {"applied_files": ["src/calc.py"], "applied_diff": SAMPLE_PATCH, "patch_text": PENDING_PATCH}
    run_id = _run(project, "WAITING_APPROVAL_PATCH", edits, PENDING_PATCH)

    data = _apply(project, run_id)

    run_dir = project.run_dir(run_id)
    assert not (run_dir / "patch.diff").exists()
    assert (run_dir / "patch.discarded.diff").read_bytes() == PENDING_PATCH.encode("utf-8")
    assert "patch.discarded.diff" in project.report(run_id)
    assert data["edits"]["patch_text"] == ""
    assert data["edits"].get("applied_diff") == SAMPLE_PATCH + MANUAL_PATCH


@pytest.mark.parametrize("status", ["APPROVED_PLAN", "TESTS_FAILED"])
def test_manual_apply_from_other_statuses_leaves_patch_diff_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    run_id = _run(project, status, {"patch_text": PENDING_PATCH}, PENDING_PATCH)

    _apply(project, run_id)

    run_dir = project.run_dir(run_id)
    assert (run_dir / "patch.diff").read_bytes() == PENDING_PATCH.encode("utf-8")
    assert not (run_dir / "patch.discarded.diff").exists()


SECRET_PATCH = """--- /dev/null
+++ b/src/.env
@@ -0,0 +1 @@
+TOKEN=super-secret-value
"""


def test_manual_patch_touching_a_credential_file_stays_out_of_applied_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # applied_diff is stored in run.json and sent to the provider by the premium review.
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    run_id = _run(project, "TESTS_FAILED", {"applied_files": ["src/calc.py"], "applied_diff": SAMPLE_PATCH}, None)

    data = _apply(project, run_id, MANUAL_PATCH + SECRET_PATCH)

    applied_diff = data["edits"]["applied_diff"]
    assert "super-secret-value" not in applied_diff
    assert applied_diff.startswith(SAMPLE_PATCH)
    assert "src/.env" in applied_diff
    assert data["edits"]["applied_files"] == ["src/calc.py", "src/manual.py", "src/.env"]
    assert "super-secret-value" not in (project.run_dir(run_id) / "run.json").read_text(encoding="utf-8")


def test_next_says_which_fix_attempt_the_pending_patch_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    run_id = project.new_run(
        "run_attempt",
        status="WAITING_APPROVAL_PATCH",
        edits={"patch_text": PENDING_PATCH},
        loop_iters=1,
        limits={"max_iters": 2},
    )

    result = CliRunner().invoke(cli_main.app, ["next", "--run-id", run_id])

    assert result.exit_code == 0, result.output
    assert "fix attempt 1 of 2" in result.output
