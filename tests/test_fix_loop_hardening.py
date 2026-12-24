"""Phase 3 refactor: what is sent to the provider, interrupted fix rounds and `cli test`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import cli.main as cli_main
import featureflow.llm.service as llm_service
from featureflow.storage import STATUS_APPROVED_PATCH, STATUS_PATCH_PROPOSED, STATUS_WAITING_APPROVAL_PATCH

from fix_loop_support import Flow, modify
from llm_patch_support import CALC_AFTER, git, make_project
from test_workflow_fix_loop import (
    FakeGenerator,
    _after_fix_loop,
    _failed_tests,
    _install,
    _project,
    _sent,
    _write,
)


def _review_diff(monkeypatch: pytest.MonkeyPatch, diff: str, max_chars: int) -> str:
    payloads: list[dict[str, Any]] = []

    def _invoke(_prompt: str, payload: dict[str, Any], _cfg: dict, **_kwargs: Any) -> dict:
        payloads.append(payload)
        return {"verdict": "approve", "issues": []}

    monkeypatch.setattr(llm_service, "_invoke_llm", _invoke)
    llm_service.generate_review("s", "c", diff, "ok", {"llm": {"enabled": True, "max_diff_chars": max_chars}})
    return payloads[0]["diff"]


def test_a_long_review_diff_keeps_its_beginning_and_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    diff = "FIRST_PATCH\n" + "x" * 1000 + "\nLATEST_FIX\n"

    sent = _review_diff(monkeypatch, diff, 200)

    assert len(sent) <= 200
    assert sent.startswith("FIRST_PATCH\n")
    assert sent.endswith("\nLATEST_FIX\n")
    assert "truncated" in sent


def test_a_review_diff_within_the_limit_is_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _review_diff(monkeypatch, "short diff\n", 200) == "short diff\n"


def test_a_tiny_review_limit_is_still_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    assert len(_review_diff(monkeypatch, "x" * 100, 5)) <= 5


def test_git_ignored_files_named_in_the_output_are_not_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    (project.repo / ".gitignore").write_text(".venv/\nlocal_settings.py\n", encoding="utf-8")
    ignored = [".venv/Lib/site-packages/dep.py", "local_settings.py"]
    for rel in [*ignored, "src/untracked.py"]:
        _write(project.repo, rel)
    tests = _failed_tests(last_stdout="\n".join(f"{name}:1: error" for name in [*ignored, "src/untracked.py"]))
    run_id = _after_fix_loop(project, tests=tests)

    kwargs = _sent(project, fake, run_id, [str(project.repo), str(project.outputs)])

    assert list(kwargs["context_files"]) == ["src/untracked.py"]


def test_a_file_far_down_the_repository_listing_is_still_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    for index in range(300):
        _write(project.repo, f"src/a_{index:03}.py")
    _write(project.repo, "src/zzz.py")
    tests = _failed_tests(last_stdout="src/zzz.py:1: error")

    kwargs = _sent(project, fake, _after_fix_loop(project, tests=tests))

    assert list(kwargs["context_files"]) == ["src/zzz.py"]


def test_outside_git_dependency_folders_are_not_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    (project.repo / ".git").rename(tmp_path / "git-moved-away")
    skipped = [".venv/Lib/dep.py", "env/Lib/site-packages/dep.py", "node_modules/pkg/dep.py"]
    for rel in [*skipped, "src/helper.py"]:
        _write(project.repo, rel)
    tests = _failed_tests(last_stdout="\n".join(f"{name}:1: error" for name in [*skipped, "src/helper.py"]))

    kwargs = _sent(project, fake, _after_fix_loop(project, tests=tests), [str(project.repo), str(project.outputs)])

    assert list(kwargs["context_files"]) == ["src/helper.py"]


def test_each_failure_line_sent_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = _project(tmp_path, monkeypatch)
    fake = _install(monkeypatch, FakeGenerator())
    line = "FAILED tests/test_calc.py::test_double - " + "x" * 5000
    tests = _failed_tests(failures=[line, "ERROR short"])

    failures = _sent(project, fake, _after_fix_loop(project, tests=tests))["failure"]["failures"]

    assert failures == [line[:1000], "ERROR short"]


def test_a_fix_round_interrupted_during_generation_still_proposes_the_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    flow = Flow(
        project,
        monkeypatch,
        answers=[
            [modify("src/calc.py", "return x", "return x + 1")],
            KeyboardInterrupt(),
            [modify("src/calc.py", "return x + 1", "return x * 2")],
        ],
        exit_codes=[1, 0],
    )
    flow.reach_patch_gate()
    flow.approve("patch")
    with pytest.raises(KeyboardInterrupt):
        flow.advance()
    assert project.data(flow.run_id)["status"] == STATUS_PATCH_PROPOSED

    data = flow.advance()

    assert data["status"] == STATUS_WAITING_APPROVAL_PATCH
    assert data["edits"]["patch_text"]
    assert data["loop_iters"] == 1
    assert "fix attempt 1 of 2" in data["status_meta"]["message"]
    flow.approve_and_advance("patch")
    assert flow.read("src/calc.py") == CALC_AFTER


def test_cli_test_does_not_keep_an_earlier_rounds_quality_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(tmp_path, monkeypatch, generate_patch=True)
    run_id = project.new_run(
        "run_stale_quality",
        status=STATUS_APPROVED_PATCH,
        quality={"blocking_failed": True, "failure_lines": ["[ruff] stale finding"]},
    )

    def _fail(command: list[str], *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"command": command, "exit_code": 1, "stdout": "FAILED fresh", "stderr": ""}

    monkeypatch.setattr(cli_main, "run_command", _fail)

    result = CliRunner().invoke(cli_main.app, ["test", run_id])

    assert result.exit_code == 0, result.output
    assert not project.data(run_id).get("quality")
    assert git(project.repo, "status", "--porcelain") == ""
