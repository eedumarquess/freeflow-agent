from __future__ import annotations

import subprocess
from pathlib import Path


def _run_git(args: list[str], repo_path: Path) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or "").strip() or f"git {' '.join(args)} failed"
        raise RuntimeError(err)
    return result.stdout


def ensure_agent_branch(run_id: str, repo_path: str | Path) -> str:
    repo = Path(repo_path)
    branch_name = f"agent/{run_id}"
    _run_git(["rev-parse", "--is-inside-work-tree"], repo)

    exists = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
        cwd=repo,
        check=False,
    )
    if exists.returncode == 0:
        _run_git(["checkout", branch_name], repo)
        return branch_name

    _run_git(["checkout", "-b", branch_name], repo)
    return branch_name


def get_current_diff(repo_path: str | Path) -> str:
    return _run_git(["diff"], Path(repo_path))


def get_status_porcelain(repo_path: str | Path) -> str:
    return _run_git(["status", "--porcelain"], Path(repo_path))


def list_repo_files(repo_path: str | Path) -> list[str]:
    """Tracked plus untracked-but-not-ignored files (repo-relative, posix), sorted."""
    repo = Path(repo_path)
    result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip() or "git ls-files failed")
    paths = result.stdout.decode("utf-8", errors="replace").split("\0")
    # --cached still lists files deleted from the working tree.
    return sorted({path for path in paths if path and (repo / path).is_file()})


def get_changed_files(repo_path: str | Path) -> list[str]:
    """Modified, added, deleted and untracked paths (repo-relative, posix)."""
    out = _run_git(["status", "--porcelain", "--untracked-files=all"], Path(repo_path))
    files: list[str] = []
    for line in out.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        path = path.strip().strip('"')
        if path:
            files.append(path)
    return sorted(set(files))


def get_dirty_files(repo_path: str | Path) -> list[str]:
    """Every changed or untracked path, unquoted (-z); a rename is listed by its new name."""
    out = _run_git(["status", "--porcelain", "-z", "--untracked-files=all"], Path(repo_path))
    entries = iter(out.split("\0"))
    files: list[str] = []
    for entry in entries:
        if not entry:
            continue
        files.append(entry[3:])
        if {"R", "C"} & set(entry[:2]):
            next(entries, None)  # the original path follows as its own entry
    return files
