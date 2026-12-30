from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

from .config import REPO_ENV_VAR
from .storage import append_command
from .time_utils import utc_now_iso


_SAFE_ARG = re.compile(r"^[A-Za-z0-9_./\\-]+$")


def _is_safe_path_arg(arg: str) -> bool:
    """A prefix extension argument must be a plain repo-relative path, never a flag."""
    if not arg or arg.startswith("-") or not _SAFE_ARG.match(arg):
        return False
    normalized = arg.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    return ".." not in normalized.split("/")


def is_command_allowed(
    cmd: list[str],
    allowed_commands: list[list[str]],
    allowed_prefixes: list[list[str]] | None = None,
) -> bool:
    """Exact match against allowed_commands, or an allowed prefix followed only by safe path args."""
    if cmd in allowed_commands:
        return True
    for prefix in allowed_prefixes or []:
        prefix = list(prefix)
        if not prefix or cmd[: len(prefix)] != prefix:
            continue
        if all(_is_safe_path_arg(arg) for arg in cmd[len(prefix) :]):
            return True
    return False


def run_command(
    cmd: list[str],
    allowed_commands: list[list[str]],
    run_id: str | None,
    outputs_dir: str,
    timeout_seconds: int,
    cwd: Path | str | None = None,
    allowed_write_roots: list[str] | None = None,
    allowed_prefixes: list[list[str]] | None = None,
) -> dict:
    if not is_command_allowed(cmd, allowed_commands, allowed_prefixes):
        raise PermissionError(f"Command not allowed: {cmd}")

    # The command runs the target's own code: it must not be pointed back at a repository by freeflow.
    env = {key: value for key, value in os.environ.items() if key != REPO_ENV_VAR}
    started_at = utc_now_iso()
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
            shell=False,
            cwd=cwd,
            env=env,
        )
        finished_at = utc_now_iso()
        record = {
            "command": cmd,
            "started_at": started_at,
            "finished_at": finished_at,
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "timeout_seconds": timeout_seconds,
        }
    except subprocess.TimeoutExpired as exc:
        finished_at = utc_now_iso()
        record = {
            "command": cmd,
            "started_at": started_at,
            "finished_at": finished_at,
            "exit_code": None,
            "stdout": exc.stdout or "",
            "stderr": exc.stderr or f"Command timed out after {timeout_seconds}s",
            "timeout_seconds": timeout_seconds,
        }
    except FileNotFoundError as exc:
        record = {
            "command": cmd,
            "started_at": started_at,
            "finished_at": utc_now_iso(),
            "exit_code": 127,
            "stdout": "",
            "stderr": f"Command not found: {cmd[0]} ({exc})",
            "timeout_seconds": timeout_seconds,
        }

    if run_id is not None:
        append_command(run_id, outputs_dir, record, allowed_write_roots)
    return record
