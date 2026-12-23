"""S1, S3, S4, S6, S9-S12 at node level (change-request fase3)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

import featureflow.workflow.nodes as wf_nodes
from featureflow.llm.models import ProposedStepOutput, ProposerOutput, ReviewOutput
from featureflow.llm.modes import cfg_for_mode
from featureflow.patch_builder import GeneratedPatch
from featureflow.storage import (
    STATUS_APPROVED_PATCH,
    STATUS_APPROVED_PLAN,
    STATUS_FAILED,
    STATUS_PATCH_PROPOSED,
    STATUS_TESTS_PASSED,
    STATUS_WAITING_APPROVAL_PATCH,
)
from featureflow.workflow.nodes import (
    NodeContext,
    apply_changes_node,
    await_approval_node,
    propose_changes_node,
    review_node,
)

from llm_patch_support import CALC_AFTER, CHANGE_REQUEST, SAMPLE_PATCH, TEST_PLAN, Project, git, make_project

SECOND_PATCH = """--- /dev/null
+++ b/src/new.py
@@ -0,0 +1 @@
+x = 1
"""
NO_PATCH_PREFIX = "No patch was generated: "


class FakeGenerator:
    """Stands in for featureflow.patch_builder.generate_patch inside the nodes module."""

    def __init__(self, error: Exception | None = None, patch_diff: Path | None = None) -> None:
        self.error = error
        self.patch_diff = patch_diff
        self.patch_diff_existed: bool | None = None
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> GeneratedPatch:
        self.calls.append(kwargs)
        if self.patch_diff is not None:
            self.patch_diff_existed = self.patch_diff.exists()
        if self.error is not None:
            raise self.error
        return GeneratedPatch(patch_text=SECOND_PATCH, files=["src/new.py"], attempts=1)


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **llm: Any) -> Project:
    llm.setdefault("generate_patch", True)
    llm.setdefault("cheap_model", "cheap-model")
    llm.setdefault("premium_model", "premium-model")
    steps = [ProposedStepOutput(id="s1", file="src/calc.py", intent="change", reason="needed")]
    monkeypatch.setattr(wf_nodes, "generate_proposed_steps", lambda **_kwargs: ProposerOutput(steps=steps))
    return make_project(tmp_path, monkeypatch, **llm)


def _install(monkeypatch: pytest.MonkeyPatch, fake: FakeGenerator) -> FakeGenerator:
    monkeypatch.setattr(wf_nodes, "generate_patch", fake)
    return fake


def _ctx(project: Project, allowed_roots: list[str] | None = None) -> NodeContext:
    return NodeContext(
        cfg=project.cfg,
        repo_root=project.repo,
        outputs_dir=str(project.outputs),
        allowed_roots=allowed_roots or project.roots,
    )


def _write(root: Path, rel: str, text: str = "x = 1\n") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _failed_tests(**fields: Any) -> dict[str, Any]:
    tests = {
        "failures": ["FAILED tests/test_calc.py::test_double - assert 3 == 6"],
        "last_stdout": "1 failed",
        "last_stderr": "",
        "diagnosis": {},
    }
    tests.update(fields)
    return tests


def _after_fix_loop(
    project: Project,
    run_id: str = "run_fix",
    *,
    tests: dict[str, Any] | None = None,
    applied_files: list[str] | None = None,
    change_request: str = CHANGE_REQUEST,
    mode: str | None = None,
) -> str:
    """A run as FIX_LOOP leaves it: failing tests, the first patch already applied."""
    applied = ["src/calc.py"] if applied_files is None else applied_files
    return project.new_run(
        run_id,
        mode=mode,
        status=STATUS_PATCH_PROPOSED,
        loop_iters=1,
        plan={"change_request_md": change_request, "test_plan_md": TEST_PLAN},
        edits={"applied_files": applied, "applied_diff": SAMPLE_PATCH if applied else "", "patch_text": ""},
        tests=_failed_tests() if tests is None else tests,
    )


def _propose(project: Project, run_id: str, allowed_roots: list[str] | None = None) -> dict[str, Any]:
    propose_changes_node(project.data(run_id), _ctx(project, allowed_roots))
    return project.data(run_id)


# --- S1: applied patches ----------------------------------------------------


def _apply(project: Project, run_id: str) -> dict[str, Any]:
    apply_changes_node(project.data(run_id), _ctx(project))
    return project.data(run_id)


def test_apply_moves_the_pending_patch_to_applied_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = project.new_run(
        "run_move", status=STATUS_APPROVED_PATCH, edits={"patch_text": SAMPLE_PATCH, "patch_note": "old note"}
    )
    (project.run_dir(run_id) / "patch.diff").write_bytes(SAMPLE_PATCH.encode("utf-8"))

    data = _apply(project, run_id)

    assert (project.repo / "src" / "calc.py").read_text(encoding="utf-8") == CALC_AFTER
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"] == ""
    assert data["edits"].get("applied_diff") == SAMPLE_PATCH
    assert (project.run_dir(run_id) / "patch.diff").read_bytes() == SAMPLE_PATCH.encode("utf-8")


def test_every_applied_patch_is_appended_and_ends_with_a_newline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = project.new_run(
        "run_append", status=STATUS_APPROVED_PATCH, edits={"patch_text": SAMPLE_PATCH.rstrip("\n")}
    )
    data = _apply(project, run_id)
    assert data["edits"].get("applied_diff") == SAMPLE_PATCH

    data["status"] = STATUS_APPROVED_PATCH
    data["edits"]["patch_text"] = SECOND_PATCH
    wf_nodes.write_run(run_id, str(project.outputs), data, project.roots)
    data = _apply(project, run_id)

    assert data["edits"].get("applied_diff") == SAMPLE_PATCH + SECOND_PATCH
    assert data["edits"]["patch_text"] == ""


def test_a_failed_apply_appends_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    stale = SAMPLE_PATCH.replace("-    return x\n", "-    return nothing like this\n")
    run_id = project.new_run(
        "run_bad_apply", status=STATUS_APPROVED_PATCH, edits={"patch_text": stale, "applied_diff": SECOND_PATCH}
    )

    data = _apply(project, run_id)

    assert data["status"] == STATUS_FAILED
    assert data["edits"].get("applied_diff") == SECOND_PATCH


# --- S3: fix proposal -------------------------------------------------------


@pytest.mark.parametrize("mode", ["cheap", "standard", "premium"])
def test_failing_tests_get_a_new_patch_in_every_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    run_id = _after_fix_loop(project, mode=mode)
    calc_before = (project.repo / "src" / "calc.py").read_bytes()

    data = _propose(project, run_id)

    assert len(fake.calls) == 1
    assert fake.calls[0]["cfg"] == cfg_for_mode(project.cfg, mode)
    assert data["edits"]["patch_text"] == SECOND_PATCH
    assert data["edits"]["patch_note"] == ""
    assert (project.run_dir(run_id) / "patch.diff").read_bytes() == SECOND_PATCH.encode("utf-8")
    assert "test-failure-fix" in project.report(run_id)
    assert data["edits"]["applied_files"] == ["src/calc.py"]
    assert data["edits"].get("applied_diff") == SAMPLE_PATCH
    # Nothing changes before approval.
    assert (project.repo / "src" / "calc.py").read_bytes() == calc_before
    assert not (project.repo / "src" / "new.py").exists()
    assert git(project.repo, "status", "--porcelain") == ""

    await_approval_node(project.data(run_id), _ctx(project))
    assert project.data(run_id)["status"] == STATUS_WAITING_APPROVAL_PATCH


def test_the_stale_patch_diff_is_removed_before_generating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    run_id = _after_fix_loop(project)
    patch_diff = project.run_dir(run_id) / "patch.diff"
    patch_diff.write_bytes(SAMPLE_PATCH.encode("utf-8"))
    fake = _install(monkeypatch, FakeGenerator(patch_diff=patch_diff))

    _propose(project, run_id)

    assert fake.patch_diff_existed is False
    assert patch_diff.read_bytes() == SECOND_PATCH.encode("utf-8")


def test_applied_files_without_test_failures_get_no_new_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())

    data = _propose(project, _after_fix_loop(project, tests=_failed_tests(failures=[])))

    assert fake.calls == []
    assert data["edits"]["patch_text"] == ""


# --- S4: what is sent -------------------------------------------------------


def _sent(project: Project, fake: FakeGenerator, run_id: str, allowed_roots: list[str] | None = None) -> dict:
    _propose(project, run_id, allowed_roots)
    assert len(fake.calls) == 1
    return fake.calls[0]


def test_steps_are_the_applied_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    _write(project.repo, "src/extra.py")
    run_id = _after_fix_loop(project, applied_files=["src/calc.py", "src/extra.py"])

    kwargs = _sent(project, fake, run_id)

    assert [(step["file"], step["intent"]) for step in kwargs["steps"]] == [
        ("src/calc.py", "fix-test-failure"),
        ("src/extra.py", "fix-test-failure"),
    ]


def test_failure_carries_at_most_50_failures_the_output_tail_and_the_diagnosis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch, max_diff_chars=100)
    fake = _install(monkeypatch, FakeGenerator())
    failures = [f"FAILED tests/test_many.py::test_{i}" for i in range(80)]
    diagnosis = {"summary": "s", "likely_cause": "c", "suggested_fix": "f", "fix_target": "code"}
    tests = _failed_tests(
        failures=failures,
        last_stdout="STDOUT_HEAD" + "o" * 500 + "STDOUT_END",
        last_stderr="STDERR_END",
        diagnosis=diagnosis,
    )

    failure = _sent(project, fake, _after_fix_loop(project, tests=tests))["failure"]

    assert set(failure) == {"failures", "test_output", "diagnosis"}
    assert len(failure["failures"]) == 50
    assert set(failure["failures"]) <= set(failures)
    assert len(failure["test_output"]) <= 100
    assert failure["test_output"].endswith("STDERR_END")
    assert "STDOUT_END" in failure["test_output"]
    assert "STDOUT_HEAD" not in failure["test_output"]
    assert failure["diagnosis"] == diagnosis


def test_failure_diagnosis_is_an_empty_object_without_a_diagnosis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())

    assert _sent(project, fake, _after_fix_loop(project))["failure"]["diagnosis"] == {}


def test_context_files_come_from_failures_output_and_likely_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    for rel in (
        "src/from_failures.py",
        "src/from_stdout.py",
        "src/from_stderr.py",
        "tests/test_calc.py",
        "src/likely.py",
        "src/unrelated.py",
        "src/data.txt",
    ):
        _write(project.repo, rel)
    change_request = CHANGE_REQUEST.replace(
        "- `src/calc.py`", "- `src/calc.py`\n- `src/likely.py`\n- `src/from_stdout.py`"
    )
    tests = _failed_tests(
        failures=[
            "FAILED tests/test_calc.py::test_double - assert 3 == 6",
            "[ruff] src/from_failures.py:1:1: F401 unused",
        ],
        last_stdout=(
            "src\\from_stdout.py:3: AssertionError\n"
            "tests\\test_calc.py:5: AssertionError\n"
            "src/calc.py:2: in double\n"
            "src/from_stdout.py:9: in other\n"
            "src/data.txt src/missing.py:1\n"
        ),
        last_stderr='  File "src/from_stderr.py", line 1',
    )

    kwargs = _sent(project, fake, _after_fix_loop(project, tests=tests, change_request=change_request))

    assert sorted(kwargs["context_files"]) == [
        "src/from_failures.py",
        "src/from_stderr.py",
        "src/from_stdout.py",
        "src/likely.py",
        "tests/test_calc.py",
    ]


def test_output_cannot_pull_in_secrets_run_outputs_or_files_outside_the_allowed_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    hidden = [
        ".env",
        "featureflow.yaml",
        "src/.env.py",  # a .py name that is still a credentials file
        "outputs/runs/old/leak.py",
        "private/outside_roots.py",
    ]
    for rel in [*hidden, "src/helper.py"]:
        _write(project.repo, rel)
    _write(project.root, "outside_repo.py")
    named = [*hidden, "../outside_repo.py", (project.root / "outside_repo.py").as_posix()]
    named += [name.replace("/", "\\") for name in named]
    tests = _failed_tests(last_stdout="\n".join(f"{name}:1: error" for name in [*named, "src/helper.py"]))
    run_id = _after_fix_loop(project, tests=tests)
    # "private" is not writable; "outputs" is inside a writable root on purpose.
    roots = [str(project.repo / "src"), str(project.repo / "outputs"), str(project.outputs)]

    kwargs = _sent(project, fake, run_id, roots)

    assert list(kwargs["context_files"]) == ["src/helper.py"]


# --- S6: no patch -----------------------------------------------------------


def test_a_failed_fix_generation_keeps_the_run_at_the_gate_with_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    _install(monkeypatch, FakeGenerator(error=RuntimeError("provider down")))
    run_id = _after_fix_loop(project)
    (project.run_dir(run_id) / "patch.diff").write_bytes(SAMPLE_PATCH.encode("utf-8"))

    _propose(project, run_id)
    await_approval_node(project.data(run_id), _ctx(project))
    data = project.data(run_id)

    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"].startswith(NO_PATCH_PREFIX)
    assert "provider down" in data["edits"]["patch_note"]
    assert data["edits"]["patch_note"] in data["status_meta"]["message"]
    assert not (project.run_dir(run_id) / "patch.diff").exists()


# --- S9: nothing applied yet ------------------------------------------------


def test_failures_with_nothing_applied_go_with_the_normal_proposal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())

    kwargs = _sent(project, fake, _after_fix_loop(project, applied_files=[]))

    assert [(step["file"], step["intent"]) for step in kwargs["steps"]] == [("src/calc.py", "change")]
    assert kwargs["failure"]["failures"] == _failed_tests()["failures"]
    assert "1 failed" in kwargs["failure"]["test_output"]


# --- S10: off ---------------------------------------------------------------


@pytest.mark.parametrize("llm", [{"generate_patch": False}, {"enabled": False}], ids=["flag-off", "llm-off"])
def test_no_fix_is_generated_when_the_feature_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, llm: dict[str, Any]
) -> None:
    project = _project(tmp_path, monkeypatch, **llm)
    fake = _install(monkeypatch, FakeGenerator())
    run_id = _after_fix_loop(project)

    data = _propose(project, run_id)

    assert fake.calls == []
    assert data["edits"]["patch_text"] == ""
    assert data["edits"]["patch_note"] == ""
    assert not (project.run_dir(run_id) / "patch.diff").exists()


def test_the_first_proposal_sends_no_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())

    _propose(project, project.new_run("run_first", status=STATUS_APPROVED_PLAN))

    assert len(fake.calls) == 1
    assert fake.calls[0].get("failure") is None


# --- S11: review ------------------------------------------------------------


@pytest.mark.parametrize("applied", [SAMPLE_PATCH + SECOND_PATCH, ""], ids=["applied-diff", "git-diff-fallback"])
def test_premium_review_receives_all_applied_patches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, applied: str
) -> None:
    project = _project(tmp_path, monkeypatch)
    reviewed: list[str] = []

    def _review(**kwargs: Any) -> ReviewOutput:
        reviewed.append(kwargs["diff"])
        return ReviewOutput(verdict="approve", issues=[])

    monkeypatch.setattr(wf_nodes, "generate_review", _review)
    monkeypatch.setattr(wf_nodes, "get_current_diff", lambda _root: "diff from git")
    run_id = project.new_run(
        "run_review",
        mode="premium",
        status=STATUS_TESTS_PASSED,
        edits={"applied_files": ["src/calc.py"], "applied_diff": applied},
    )

    review_node(project.data(run_id), _ctx(project))

    assert reviewed == [applied or "diff from git"]


# --- S12: gate message ------------------------------------------------------


def _gate_message(project: Project, run_id: str, loop_iters: int, edits: dict[str, Any]) -> str:
    project.new_run(run_id, status=STATUS_PATCH_PROPOSED, loop_iters=loop_iters, edits=edits)
    await_approval_node(project.data(run_id), _ctx(project))
    return project.data(run_id)["status_meta"]["message"]


def test_gate_message_numbers_the_fix_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)

    message = _gate_message(project, "run_gate_fix", 1, {"patch_text": SAMPLE_PATCH})

    assert "fix" in message.lower()
    assert re.search(r"\b1 of 2\b", message), message
    assert "patch.diff" in message


@pytest.mark.parametrize(
    ("loop_iters", "edits"),
    [(0, {"patch_text": SAMPLE_PATCH}), (1, {"patch_note": "No patch was generated: down"})],
    ids=["first-patch", "no-pending-patch"],
)
def test_gate_message_has_no_attempt_number_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loop_iters: int, edits: dict[str, Any]
) -> None:
    project = _project(tmp_path, monkeypatch)

    message = _gate_message(project, "run_gate_other", loop_iters, edits)

    assert not re.search(r"\b\d+ of \d+\b", message), message
