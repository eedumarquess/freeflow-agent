"""GitHub integration: publish a finalized run as a branch + pull request.

Only runs after the FINAL gate was approved (status FINALIZED). Commits exactly the
files the run applied (never ``git add -A``), pushes the ``agent/<run_id>`` branch and
opens the PR with ``gh pr create`` using ``pr-comment.md`` as the body.

The commands are built here with fixed shapes (no shell, argv only); nothing from the
LLM reaches them except the story text used as commit message / PR title, which is
passed as a single argument.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from .storage import STATUS_FINALIZED, append_command, read_run, write_run
from .time_utils import utc_now_iso

Runner = Callable[[list[str], Path], dict[str, Any]]

_PR_URL = re.compile(r"https://\S+/pull/\d+")


class PullRequestError(RuntimeError):
    pass


def get_github_config(cfg: dict[str, Any]) -> dict[str, Any]:
    raw = cfg.get("github", {}) if isinstance(cfg, dict) else {}
    raw = raw if isinstance(raw, dict) else {}
    project = cfg.get("project", {}) if isinstance(cfg, dict) else {}
    project = project if isinstance(project, dict) else {}
    base = str(raw.get("base_branch") or project.get("base_branch") or "main").strip()
    return {
        "enabled": bool(raw.get("enabled", False)),
        "auto_pr": bool(raw.get("auto_pr", False)),
        "remote": str(raw.get("remote") or "origin").strip(),
        "base_branch": base,
        "draft": bool(raw.get("draft", True)),
    }


def _default_runner(cmd: list[str], cwd: Path) -> dict[str, Any]:
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False, shell=False, timeout=120)
    except FileNotFoundError as exc:
        return {"exit_code": 127, "stdout": "", "stderr": f"{cmd[0]} not found: {exc}"}
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "stdout": "", "stderr": f"{cmd[0]} timed out"}
    return {"exit_code": res.returncode, "stdout": res.stdout, "stderr": res.stderr}


def _story_line(story: str, limit: int) -> str:
    first = next((line.strip() for line in str(story or "").splitlines() if line.strip()), "")
    return first[:limit].rstrip()


class _Session:
    def __init__(self, run_id: str, repo: Path, outputs_dir: str, allowed_roots: list[str], runner: Runner):
        self.run_id = run_id
        self.repo = repo
        self.outputs_dir = outputs_dir
        self.allowed_roots = allowed_roots
        self.runner = runner

    def run(self, cmd: list[str]) -> dict[str, Any]:
        started = utc_now_iso()
        result = self.runner(cmd, self.repo)
        record = {
            "command": cmd,
            "started_at": started,
            "finished_at": utc_now_iso(),
            "exit_code": result.get("exit_code"),
            "stdout": str(result.get("stdout") or ""),
            "stderr": str(result.get("stderr") or ""),
            "source": "github_pr",
        }
        append_command(self.run_id, self.outputs_dir, record, self.allowed_roots)
        return record

    def must(self, cmd: list[str], label: str) -> dict[str, Any]:
        record = self.run(cmd)
        if record["exit_code"] != 0:
            detail = (record["stderr"] or record["stdout"]).strip()[:500]
            raise PullRequestError(f"{label} failed: {detail}")
        return record


def publish_pull_request(
    run_id: str,
    cfg: dict[str, Any],
    repo_root: Path | str,
    outputs_dir: str,
    allowed_roots: list[str],
    runner: Runner | None = None,
) -> dict[str, Any]:
    gh_cfg = get_github_config(cfg)
    data = read_run(run_id, outputs_dir)
    existing = data.get("pr") if isinstance(data.get("pr"), dict) else {}
    if existing.get("url"):
        return existing
    if not gh_cfg["enabled"]:
        raise PullRequestError("GitHub integration is disabled: set github.enabled: true in featureflow.yaml.")
    if data.get("status") != STATUS_FINALIZED:
        raise PullRequestError(
            f"Run must be FINALIZED (final gate approved) before opening a PR; current status: {data.get('status')}."
        )

    edits = data.get("edits") if isinstance(data.get("edits"), dict) else {}
    branch = str(edits.get("branch_name") or f"agent/{run_id}")
    base = gh_cfg["base_branch"]
    if branch == base:
        raise PullRequestError(f"Refusing to publish: run branch '{branch}' is the base branch.")
    applied = [str(path) for path in (edits.get("applied_files") or data.get("applied_files") or [])]

    repo = Path(repo_root)
    session = _Session(run_id, repo, outputs_dir, allowed_roots, runner or _default_runner)

    current = session.must(["git", "rev-parse", "--abbrev-ref", "HEAD"], "git rev-parse")["stdout"].strip()
    if current != branch:
        raise PullRequestError(f"Checkout '{branch}' first: the repository is on '{current}'.")

    story = str((data.get("inputs") or {}).get("story", ""))
    if applied:
        session.must(["git", "add", "-A", "--", *applied], "git add")
        staged = session.run(["git", "diff", "--cached", "--quiet"])
        if staged["exit_code"] == 1:
            message = f"featureflow: {_story_line(story, 60) or 'changes'} (run {run_id})"
            session.must(["git", "commit", "-m", message], "git commit")
    ahead = session.run(["git", "rev-list", "--count", f"{base}..HEAD"])
    if ahead["exit_code"] == 0 and ahead["stdout"].strip() == "0":
        raise PullRequestError(f"Nothing to publish: '{branch}' has no commits ahead of '{base}'.")
    commit = session.must(["git", "rev-parse", "HEAD"], "git rev-parse")["stdout"].strip()

    session.must(["git", "push", "-u", gh_cfg["remote"], branch], "git push")

    body_file = Path(outputs_dir) / run_id / "pr-comment.md"
    title = _story_line(story, 100) or f"featureflow run {run_id}"
    cmd = ["gh", "pr", "create", "--base", base, "--head", branch, "--title", title, "--body-file", str(body_file)]
    if gh_cfg["draft"]:
        cmd.append("--draft")
    created = session.must(cmd, "gh pr create")
    match = _PR_URL.search(created["stdout"]) or _PR_URL.search(created["stderr"])
    if not match:
        raise PullRequestError(f"gh pr create did not return a PR URL: {created['stdout'].strip()[:300]}")

    pr = {
        "url": match.group(0),
        "branch": branch,
        "base": base,
        "remote": gh_cfg["remote"],
        "draft": gh_cfg["draft"],
        "commit": commit,
        "created_at": utc_now_iso(),
    }
    data = read_run(run_id, outputs_dir)
    data["pr"] = pr
    write_run(run_id, outputs_dir, data, allowed_roots)

    report = Path(outputs_dir) / run_id / "run-report.md"
    existing_text = report.read_text(encoding="utf-8") if report.exists() else ""
    report.write_text(
        existing_text
        + f"\n## Pull Request\n- URL: {pr['url']}\n- Branch: `{branch}` → `{base}`\n- Commit: `{commit}`\n",
        encoding="utf-8",
    )
    return pr
