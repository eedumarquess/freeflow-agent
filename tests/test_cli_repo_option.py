"""``--repo`` / ``FEATUREFLOW_REPO``: the target repository (R1-R4, R6)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import cli.main as cli_main
import featureflow.config as config
import featureflow.llm.service as llm_service
import featureflow.storage as storage
import featureflow.workflow.nodes as nodes
from featureflow.shell import run_command
from repo_option_support import (
    TOOL_ROOT,
    drive_flow,
    flat,
    make_target,
    make_tool_copy,
    run_ids,
    snapshot,
    target_config,
)
from llm_patch_support import git
from web.api import app


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FEATUREFLOW_REPO", raising=False)
    monkeypatch.delenv("FEATUREFLOW_CONFIG_PATH", raising=False)

    def _no_llm(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a test reached the real LLM layer")

    monkeypatch.setattr(llm_service, "_invoke_llm", _no_llm)


def _invoke(*args: str) -> Any:
    return CliRunner().invoke(cli_main.app, list(args))


def _ok(*args: str) -> str:
    result = _invoke(*args)
    assert result.exit_code == 0, f"{args}: {result.output}\n{result.exception!r}"
    return result.output


# --- R1: --repo is the target of every command --------------------------------


def test_repo_option_drives_a_whole_flow_in_the_target(tmp_path: Path) -> None:
    target = make_target(tmp_path / "target")
    tool_runs = run_ids(TOOL_ROOT)

    run_id = drive_flow(lambda args: _ok("--repo", str(target), *args), target, tmp_path)

    data = storage.read_run(run_id, str(target / "outputs" / "runs"))
    assert data["status"] == storage.STATUS_FINALIZED
    assert data["test_results"]["exit_code"] == 0
    assert git(target, "rev-parse", "--abbrev-ref", "HEAD").strip() == f"agent/{run_id}"
    assert run_ids(TOOL_ROOT) == tool_runs


def test_relative_repo_path_resolves_against_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = make_target(tmp_path / "target")
    monkeypatch.chdir(tmp_path)

    _ok("--repo", "target", "run", "Double the result")

    assert len(run_ids(target)) == 1
    assert not (tmp_path / "outputs").exists()


@pytest.mark.parametrize("command", [["init"], ["run", "story"], ["next", "--run-id", "x"]])
@pytest.mark.parametrize("kind", ["missing", "file"])
def test_repo_that_is_not_a_directory_is_an_error_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, command: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    if kind == "file":
        (tmp_path / "nodir").write_text("x", encoding="utf-8")
    before = snapshot(tmp_path)

    result = _invoke("--repo", "nodir", *command)

    assert result.exit_code != 0
    assert "nodir" in flat(result.output)
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert snapshot(tmp_path) == before


def test_repo_option_does_not_leak_into_the_next_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = make_target(tmp_path / "first")
    second = make_target(tmp_path / "second")
    default_root = config.get_project_root()

    _ok("--repo", str(first), "run", "first")
    assert config.get_project_root() == default_root

    monkeypatch.setenv("FEATUREFLOW_REPO", str(second))
    _ok("run", "second")

    assert len(run_ids(first)) == 1
    assert len(run_ids(second)) == 1


def test_a_failing_command_does_not_leak_its_repo(tmp_path: Path) -> None:
    target = make_target(tmp_path / "target", config=False)
    default_root = config.get_project_root()

    result = _invoke("--repo", str(target), "run", "story")

    assert result.exit_code != 0
    assert "init" in flat(result.output)
    assert config.get_project_root() == default_root


# --- R2: FEATUREFLOW_REPO -----------------------------------------------------


def test_env_var_selects_the_target_without_the_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = make_target(tmp_path / "target")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(target))
    # Guard: never run the command against the real repository.
    assert config.get_project_root() == target

    _ok("run", "Double the result")

    assert len(run_ids(target)) == 1


def test_relative_env_var_resolves_against_the_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = make_target(tmp_path / "target")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FEATUREFLOW_REPO", "target")

    assert config.get_project_root() == target


def test_repo_option_wins_over_the_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from_env = make_target(tmp_path / "from_env")
    from_option = make_target(tmp_path / "from_option")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(from_env))

    _ok("--repo", str(from_option), "run", "story")

    assert len(run_ids(from_option)) == 1
    assert run_ids(from_env) == []


def test_env_var_that_is_not_a_directory_is_an_error_and_writes_nothing(tmp_path: Path) -> None:
    tool = make_tool_copy(tmp_path / "tool")
    before = snapshot(tmp_path)

    result = tool.run("init", env={"FEATUREFLOW_REPO": str(tmp_path / "nodir")})

    assert result.returncode != 0
    assert "nodir" in flat(result.stdout + result.stderr)
    assert "Traceback" not in result.stderr
    assert snapshot(tmp_path) == before


def test_web_api_works_on_the_repo_of_the_env_var_read_at_call_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = make_target(tmp_path / "first")
    second = make_target(tmp_path / "second")
    monkeypatch.chdir(tmp_path)  # the web API must not depend on the current directory
    client = TestClient(app)

    monkeypatch.setenv("FEATUREFLOW_REPO", str(first))
    # Guard: never create a run in the real repository.
    assert config.get_project_root() == first
    created = client.post("/runs", json={"story": "Double the result"})
    assert created.status_code == 200, created.text
    run_id = created.json()["run"]["run_id"]
    assert run_ids(first) == [run_id]

    assert [item["run_id"] for item in client.get("/runs").json()] == [run_id]
    assert client.get(f"/runs/{run_id}").json()["status"] == storage.STATUS_WAITING_APPROVAL_PLAN
    assert client.get(f"/runs/{run_id}/graph").status_code == 200
    assert client.get(f"/runs/{run_id}/metrics").status_code == 200
    assert client.get(f"/runs/{run_id}/artifacts/change-request.md").status_code == 200

    approved = client.post(f"/runs/{run_id}/approve", json={"gate": "plan", "approved": True})
    assert approved.status_code == 200, approved.text
    advanced = client.post(f"/runs/{run_id}/next")
    assert advanced.status_code == 200, advanced.text

    monkeypatch.setenv("FEATUREFLOW_REPO", str(second))
    assert client.get("/runs").json() == []
    assert client.get(f"/runs/{run_id}").status_code == 404


# --- R3: one source of truth --------------------------------------------------


def test_storage_write_roots_are_resolved_inside_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = make_target(tmp_path / "target")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(target))

    storage.validate_write_path(target / "outputs" / "runs" / "x", ["outputs"])
    with pytest.raises(PermissionError):
        storage.validate_write_path(TOOL_ROOT / "outputs" / "runs" / "x", ["outputs"])


def test_prompts_still_load_from_the_tool_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = make_target(tmp_path / "target")
    (target / "featureflow" / "prompts").mkdir(parents=True)
    (target / "featureflow" / "prompts" / "planner.md").write_text("from the target", encoding="utf-8")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(target))

    expected = (TOOL_ROOT / "featureflow" / "prompts" / "planner.md").read_text(encoding="utf-8").strip()
    assert llm_service._read_prompt("planner.md") == expected


# --- R4: the config of the target ---------------------------------------------


def test_config_is_read_from_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = make_target(tmp_path / "target")
    monkeypatch.setenv("FEATUREFLOW_REPO", str(target))

    assert config.load_config() == target_config()


def test_config_path_env_var_still_overrides_the_target_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = make_target(tmp_path / "target", config=False)
    cfg = target_config()
    cfg["runs"]["outputs_dir"] = "outputs/elsewhere"
    override = tmp_path / "override.yaml"
    override.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    monkeypatch.setenv("FEATUREFLOW_CONFIG_PATH", str(override))

    _ok("--repo", str(target), "run", "story")

    assert len(list((target / "outputs" / "elsewhere").iterdir())) == 1


@pytest.mark.parametrize(
    "command",
    [
        ["run", "story"],
        ["approve", "--run-id", "x", "--gate", "plan"],
        ["next", "--run-id", "x"],
        ["test", "x"],
        ["validate", "--run-id", "x"],
        ["apply", "x", "PATCH_FILE"],
        ["pr", "--run-id", "x"],
    ],
    ids=lambda command: command[0],
)
def test_target_without_config_says_to_run_init(tmp_path: Path, command: list[str]) -> None:
    target = make_target(tmp_path / "target", config=False)
    patch_file = tmp_path / "x.diff"
    patch_file.write_text("x", encoding="utf-8")
    before = snapshot(target)

    result = _invoke("--repo", str(target), *[str(patch_file) if part == "PATCH_FILE" else part for part in command])

    assert result.exit_code != 0
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    message = flat(result.output)
    assert "--repo" in message
    assert "init" in message
    assert "Traceback" not in result.output
    assert snapshot(target) == before


def test_missing_config_prints_no_traceback_in_a_real_process(tmp_path: Path) -> None:
    tool = make_tool_copy(tmp_path / "tool")
    target = make_target(tmp_path / "target", config=False)

    result = tool.run("--repo", str(target), "run", "story")

    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "init" in flat(result.stdout + result.stderr)


# --- Unchanged default and R6: the tool folder stays untouched ----------------


def test_the_tool_copy_is_the_code_under_test(tmp_path: Path) -> None:
    tool = make_tool_copy(tmp_path / "tool")

    result = tool.python("-c", "import featureflow.config as c; print(c.get_project_root())", cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()) == tool.root


def test_without_repo_or_env_var_the_tool_folder_is_the_target(tmp_path: Path) -> None:
    tool = make_tool_copy(tmp_path / "tool")
    (tool.root / "featureflow.yaml").write_text(yaml.safe_dump(target_config()), encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    result = tool.run("run", "story", cwd=elsewhere)

    assert result.returncode == 0, result.stderr
    assert len(run_ids(tool.root)) == 1
    assert run_ids(elsewhere) == []


def test_a_flow_with_repo_leaves_the_tool_folder_untouched(tmp_path: Path) -> None:
    tool = make_tool_copy(tmp_path / "tool")
    target = make_target(tmp_path / "target")
    before = snapshot(tool.root)
    refs_before = git(tool.root, "show-ref", "--head")
    branch_before = git(tool.root, "rev-parse", "--abbrev-ref", "HEAD")

    def _run(args: list[str]) -> str:
        result = tool.run("--repo", str(target), *args)
        assert result.returncode == 0, f"{args}: {result.stdout}\n{result.stderr}"
        return result.stdout

    run_id = drive_flow(_run, target, tmp_path)

    assert run_ids(target) == [run_id]
    assert snapshot(tool.root) == before
    assert git(tool.root, "show-ref", "--head") == refs_before
    assert git(tool.root, "rev-parse", "--abbrev-ref", "HEAD") == branch_before


# --- subprocesses and suggested commands ---------------------------------------


def test_test_and_quality_commands_do_not_inherit_the_repo_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FEATUREFLOW_REPO", str(tmp_path))
    monkeypatch.setenv("FREEFLOW_UNRELATED", "kept")
    script = "import os; print(os.environ.get('FEATUREFLOW_REPO'), os.environ.get('FREEFLOW_UNRELATED'))"
    cmd = [sys.executable, "-c", script]

    result = run_command(cmd, [cmd], None, "", 60, cwd=tmp_path)

    assert result["stdout"].split() == ["None", "kept"], result["stderr"]
    assert os.environ["FEATUREFLOW_REPO"] == str(tmp_path)


@pytest.mark.parametrize("source", ["option", "env"])
def test_next_step_hint_names_the_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    target = make_target(tmp_path / "target")
    if source == "env":
        monkeypatch.setenv("FEATUREFLOW_REPO", str(target))
    option = ["--repo", str(target)] if source == "option" else []

    output = _ok(*option, "run", "Double the result")

    assert f'python -m cli.main --repo "{target}" approve' in output


@pytest.mark.parametrize("with_target", [True, False])
def test_already_applied_note_names_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_target: bool
) -> None:
    if with_target:
        monkeypatch.setenv("FEATUREFLOW_REPO", str(tmp_path))
    edits = SimpleNamespace(applied_files=["src/a.py"], patch_text="diff", applied_diff="", patch_note="")

    nodes._refresh_pending_patch(SimpleNamespace(edits=edits), None, "already-applied")

    option = f' --repo "{tmp_path.resolve()}"' if with_target else ""
    assert f"`python -m cli.main{option} apply`" in edits.patch_note
