from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from featureflow.artifacts import create_run_artifacts
from featureflow.github_pr import PullRequestError, get_github_config, publish_pull_request
from featureflow.storage import STATUS_FINALIZED, STATUS_WAITING_APPROVAL_FINAL, init_run, read_run, write_run

PR_URL = "https://github.com/acme/repo/pull/42"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


class HybridRunner:
    """Runs real local git; fakes network commands (git push, gh)."""

    def __init__(self, gh_stdout: str = f"Creating pull request...\n{PR_URL}\n", push_exit: int = 0, gh_exit: int = 0):
        self.calls: list[list[str]] = []
        self.gh_stdout = gh_stdout
        self.push_exit = push_exit
        self.gh_exit = gh_exit

    def __call__(self, cmd: list[str], cwd: Path) -> dict[str, Any]:
        self.calls.append(cmd)
        if cmd[:2] == ["git", "push"]:
            return {"exit_code": self.push_exit, "stdout": "", "stderr": "" if self.push_exit == 0 else "denied"}
        if cmd[0] == "gh":
            return {"exit_code": self.gh_exit, "stdout": self.gh_stdout, "stderr": "" if self.gh_exit == 0 else "boom"}
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
        return {"exit_code": res.returncode, "stdout": res.stdout, "stderr": res.stderr}


def _setup(tmp_path: Path, status: str = STATUS_FINALIZED, github: dict[str, Any] | None = None) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "bot@example.com")
    _git(repo, "config", "user.name", "bot")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "notes.txt").write_text("local only\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "init")
    _git(repo, "checkout", "-q", "-b", "agent/run_pr")
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "notes.txt").write_text("changed but not part of the run\n", encoding="utf-8")

    outputs_dir = tmp_path / "outputs" / "runs"
    outputs_dir.mkdir(parents=True)
    roots = [str(tmp_path)]
    init_run("run_pr", {"story": "Bump x to two\nmore details"}, str(outputs_dir), roots)
    create_run_artifacts("run_pr", str(outputs_dir), roots)
    data = read_run("run_pr", str(outputs_dir))
    data["status"] = status
    data["edits"] = {"applied_files": ["app.py"], "branch_name": "agent/run_pr"}
    write_run("run_pr", str(outputs_dir), data, roots)
    cfg = {
        "project": {"base_branch": "main"},
        "runs": {"outputs_dir": str(outputs_dir)},
        "security": {},
        "github": {"enabled": True, **(github or {})},
    }
    return {"repo": repo, "outputs_dir": str(outputs_dir), "roots": roots, "cfg": cfg}


def _publish(env: dict[str, Any], runner: HybridRunner) -> dict[str, Any]:
    return publish_pull_request(
        "run_pr", env["cfg"], env["repo"], env["outputs_dir"], env["roots"], runner=runner
    )


def test_github_config_defaults() -> None:
    cfg = get_github_config({"project": {"base_branch": "dev"}})
    assert cfg == {"enabled": False, "auto_pr": False, "remote": "origin", "base_branch": "dev", "draft": True}


def test_publish_commits_only_run_files_pushes_and_creates_pr(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    runner = HybridRunner()
    pr = _publish(env, runner)

    assert pr["url"] == PR_URL
    assert pr["branch"] == "agent/run_pr"
    assert pr["base"] == "main"
    assert pr["draft"] is True
    # only app.py committed; notes.txt stays modified locally
    committed = _git(env["repo"], "show", "--name-only", "--format=%s", "HEAD").split()
    assert "app.py" in committed and "notes.txt" not in committed
    assert "notes.txt" in _git(env["repo"], "status", "--porcelain")
    assert _git(env["repo"], "log", "-1", "--format=%s").startswith("featureflow: Bump x to two")

    push = next(c for c in runner.calls if c[:2] == ["git", "push"])
    assert push == ["git", "push", "-u", "origin", "agent/run_pr"]
    gh = next(c for c in runner.calls if c[0] == "gh")
    assert gh[:3] == ["gh", "pr", "create"]
    assert gh[gh.index("--base") + 1] == "main"
    assert gh[gh.index("--head") + 1] == "agent/run_pr"
    assert gh[gh.index("--body-file") + 1].endswith("pr-comment.md")
    assert "--draft" in gh

    data = read_run("run_pr", env["outputs_dir"])
    assert data["pr"]["url"] == PR_URL
    assert any(cmd["command"][0] == "gh" for cmd in data["commands"])
    report = (Path(env["outputs_dir"]) / "run_pr" / "run-report.md").read_text(encoding="utf-8")
    assert PR_URL in report


def test_publish_is_idempotent(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    _publish(env, HybridRunner())
    runner = HybridRunner()
    pr = _publish(env, runner)
    assert pr["url"] == PR_URL
    assert runner.calls == []


def test_requires_final_approval(tmp_path: Path) -> None:
    env = _setup(tmp_path, status=STATUS_WAITING_APPROVAL_FINAL)
    with pytest.raises(PullRequestError, match="FINALIZED"):
        _publish(env, HybridRunner())


def test_requires_github_enabled(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    env["cfg"]["github"]["enabled"] = False
    with pytest.raises(PullRequestError, match="github.enabled"):
        _publish(env, HybridRunner())


def test_refuses_when_not_on_agent_branch(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    _git(env["repo"], "stash", "-q")
    _git(env["repo"], "checkout", "-q", "main")
    with pytest.raises(PullRequestError, match="agent/run_pr"):
        _publish(env, HybridRunner())


def test_refuses_when_branch_would_be_base(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    data = read_run("run_pr", env["outputs_dir"])
    data["edits"]["branch_name"] = "main"
    write_run("run_pr", env["outputs_dir"], data, env["roots"])
    with pytest.raises(PullRequestError, match="base branch"):
        _publish(env, HybridRunner())


def test_nothing_to_publish(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    _git(env["repo"], "checkout", "-q", "--", "app.py")
    with pytest.raises(PullRequestError, match="Nothing to publish"):
        _publish(env, HybridRunner())


def test_push_failure_is_reported_and_not_saved(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    with pytest.raises(PullRequestError, match="git push failed"):
        _publish(env, HybridRunner(push_exit=1))
    assert "pr" not in read_run("run_pr", env["outputs_dir"]) or not read_run("run_pr", env["outputs_dir"])["pr"].get("url")


def test_retry_after_push_failure_does_not_double_commit(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    with pytest.raises(PullRequestError):
        _publish(env, HybridRunner(push_exit=1))
    pr = _publish(env, HybridRunner())
    assert pr["url"] == PR_URL
    assert _git(env["repo"], "rev-list", "--count", "main..HEAD").strip() == "1"


def test_gh_failure_is_reported(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    with pytest.raises(PullRequestError, match="gh pr create failed"):
        _publish(env, HybridRunner(gh_exit=1))


def test_missing_url_in_gh_output(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    with pytest.raises(PullRequestError, match="URL"):
        _publish(env, HybridRunner(gh_stdout="weird output"))


def test_draft_can_be_disabled(tmp_path: Path) -> None:
    env = _setup(tmp_path, github={"draft": False})
    runner = HybridRunner()
    _publish(env, runner)
    gh = next(c for c in runner.calls if c[0] == "gh")
    assert "--draft" not in gh
