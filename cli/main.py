from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import typer

from featureflow.artifacts import (
    DISCARDED_PATCH_FILENAME,
    PATCH_FILENAME,
    append_command_logs_to_run_report,
    append_report_section,
    create_run_artifacts,
    format_scope_warning,
)
from featureflow.config import (
    ConfigNotFoundError,
    RepoNotFoundError,
    cli_command,
    get_allowed_commands,
    get_allowed_write_roots,
    get_project_root,
    get_target_repo,
    get_tests_config,
    get_tool_root,
    load_config,
    set_repo_override,
)
from featureflow.contracts import validate_change_request
from featureflow.fs_ops import apply_patch, configure_run_logging, inspect_patch_limits
from featureflow.github_pr import PullRequestError, publish_pull_request
from featureflow.ids import generate_run_id
from featureflow.llm.modes import MODES
from featureflow.patch_builder import is_secret_name
from featureflow.repo_init import init_target_repo
from featureflow.shell import run_command
from featureflow.storage import (
    GATE_FINAL,
    GATE_PATCH,
    GATE_PLAN,
    STATUS_APPROVED_PATCH,
    STATUS_APPROVED_PLAN,
    STATUS_FAILED,
    STATUS_FINALIZED,
    STATUS_PATCH_PROPOSED,
    STATUS_TESTS_FAILED,
    STATUS_TESTS_PASSED,
    STATUS_TESTS_RUNNING,
    STATUS_WAITING_APPROVAL_FINAL,
    STATUS_WAITING_APPROVAL_PATCH,
    STATUS_WAITING_APPROVAL_PLAN,
    append_command,
    append_scope_warning,
    approve_gate,
    init_run,
    read_run,
    transition_status,
    write_run,
)
from featureflow.time_utils import utc_now_iso
from featureflow.workflow.engine import advance_until_pause_or_end
from featureflow.workflow.nodes import full_suite_command
from featureflow.workflow.state import append_applied_diff

app = typer.Typer(add_completion=False)

_APPLY_STATUSES = (STATUS_APPROVED_PLAN, STATUS_TESTS_FAILED, STATUS_WAITING_APPROVAL_PATCH)


def _fail(message: str) -> typer.Exit:
    typer.echo(message)
    return typer.Exit(code=1)


@app.callback()
def main(
    ctx: typer.Context,
    repo: str | None = typer.Option(
        None,
        "--repo",
        help="Repository to work on (default: FEATUREFLOW_REPO, else freeflow's own folder)",
    ),
) -> None:
    if repo is not None:
        if not repo.strip():
            raise _fail("--repo needs a directory")
        previous = set_repo_override(str(Path(repo).resolve()))
        ctx.call_on_close(lambda: set_repo_override(previous))
    try:
        get_target_repo()
    except RepoNotFoundError as exc:
        raise _fail(str(exc)) from exc


def _load_config() -> dict[str, Any]:
    try:
        return load_config()
    except ConfigNotFoundError as exc:
        raise _fail(str(exc)) from exc


def _run_tests_for_run(
    run_id: str,
    cfg: dict,
    root: Path,
    outputs_dir: str,
    allowed_roots: list[str],
) -> dict:
    allowed_commands = get_allowed_commands(cfg)
    test_command = full_suite_command(allowed_commands, get_tests_config(cfg)["command"])
    transition_status(run_id, outputs_dir, STATUS_TESTS_RUNNING, allowed_roots)

    try:
        result = run_command(
            test_command,
            allowed_commands,
            None,
            outputs_dir,
            cfg["runs"]["timeout_seconds"],
            cwd=root,
            allowed_write_roots=allowed_roots,
        )
    except PermissionError as exc:
        now = utc_now_iso()
        result = {
            "command": test_command,
            "started_at": now,
            "finished_at": now,
            "exit_code": 1,
            "stdout": "",
            "stderr": f"Command not allowed: {exc}",
            "timeout_seconds": cfg["runs"]["timeout_seconds"],
        }
    if "started_at" not in result or "finished_at" not in result:
        now = utc_now_iso()
        result.setdefault("started_at", now)
        result.setdefault("finished_at", now)
    result.setdefault("timeout_seconds", cfg["runs"]["timeout_seconds"])
    append_command(run_id, outputs_dir, result, allowed_roots)

    append_command_logs_to_run_report(run_id, outputs_dir, allowed_roots)

    data = read_run(run_id, outputs_dir)
    data["test_results"] = {
        "exit_code": result["exit_code"],
        "stdout": result["stdout"],
        "stderr": result["stderr"],
    }
    data["status"] = STATUS_TESTS_PASSED if result["exit_code"] == 0 else STATUS_TESTS_FAILED
    # From an earlier round: DIAGNOSE would report it instead of these test results.
    data["quality"] = {}
    write_run(run_id, outputs_dir, data, allowed_roots)
    return data


def _print_gate_instruction(run_id: str, status: str) -> bool:
    if status == STATUS_WAITING_APPROVAL_PLAN:
        typer.echo(f"Next: run {cli_command()} approve --run-id {run_id} --gate {GATE_PLAN}")
        return True
    if status == STATUS_WAITING_APPROVAL_PATCH:
        typer.echo(f"Next: run {cli_command()} approve --run-id {run_id} --gate {GATE_PATCH}")
        return True
    if status == STATUS_WAITING_APPROVAL_FINAL:
        typer.echo(f"Next: run {cli_command()} approve --run-id {run_id} --gate {GATE_FINAL}")
        return True
    return False


def _echo_untrusted(text: str) -> None:
    """Print model-influenced text: non-printable characters are escaped, so it cannot spoof the terminal."""
    safe = "".join(
        char if char in "\n\t" or char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )
    # A cp1252 console cannot represent every character.
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    typer.echo(safe.encode(encoding, errors="backslashreplace").decode(encoding))


def _print_patch_review(run_id: str, outputs_dir: str) -> None:
    """Show what approving the PATCH gate will apply."""
    data = read_run(run_id, outputs_dir)
    edits = data.get("edits") if isinstance(data.get("edits"), dict) else {}
    patch_text = str(edits.get("patch_text") or "")
    if patch_text:
        _echo_untrusted(f"Proposed patch: {Path(outputs_dir) / run_id / PATCH_FILENAME}")
        _echo_untrusted(patch_text.removesuffix("\n"))
        if data.get("loop_iters"):
            limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}
            _echo_untrusted(
                f"Tests or quality checks failed: this is fix attempt {data['loop_iters']} "
                f"of {limits.get('max_iters', '?')}."
            )
    if edits.get("patch_note"):
        _echo_untrusted(str(edits["patch_note"]))


def _discard_pending_patch(run_dir: Path) -> None:
    """Keep the replaced, never applied, patch.diff under another name."""
    patch_path = run_dir / PATCH_FILENAME
    if not patch_path.exists():
        return
    try:
        patch_path.replace(run_dir / DISCARDED_PATCH_FILENAME)
        outcome = f"A manual patch replaced the pending one, kept as `{DISCARDED_PATCH_FILENAME}`."
    except OSError as exc:  # e.g. open in another program; run.json no longer points to it
        typer.echo(f"Warning: could not rename {PATCH_FILENAME}: {exc}")
        outcome = f"A manual patch replaced the pending one; `{PATCH_FILENAME}` was not applied."
    append_report_section(run_dir / "run-report.md", "Proposal Discarded (CLI_APPLY)", f"- {outcome}")


@app.command()
def init() -> None:
    """Initialize project config and outputs directory."""
    target = get_target_repo()
    if target is not None:
        _init_target(target)
        return
    root = get_project_root()
    example_path = root / "featureflow.yaml.example"
    config_path = root / "featureflow.yaml"
    if not config_path.exists():
        if not example_path.exists():
            raise typer.BadParameter("featureflow.yaml.example not found")
        config_path.write_text(example_path.read_text(encoding="utf-8"), encoding="utf-8")
    outputs_dir = root / "outputs" / "runs"
    outputs_dir.mkdir(parents=True, exist_ok=True)
    typer.echo("Initialized featureflow.yaml and outputs/runs/")


def _init_target(target: Path) -> None:
    example_path = get_tool_root() / "featureflow.yaml.example"
    if not example_path.exists():
        raise typer.BadParameter("featureflow.yaml.example not found")
    try:
        write_roots = init_target_repo(target, example_path)
    except OSError as exc:
        raise _fail(f"Could not initialize {target}: {exc}") from exc
    if write_roots is None:
        typer.echo(f"Kept the existing featureflow.yaml of {target}")
        return
    typer.echo(f"Initialized featureflow.yaml and outputs/runs/ in {target}")
    typer.echo(f"Allowed write roots: {', '.join(write_roots)}")


@app.command()
def run(
    story: str = typer.Argument(..., help="Story or feature description for this run"),
    mode: str | None = typer.Option(
        None,
        "--mode",
        help="LLM mode for this run: cheap | standard | premium (default: llm.mode or standard)",
    ),
) -> None:
    """Start a run: create run_id, run.json, and artifacts."""
    inputs: dict[str, str] = {"story": story}
    if mode is not None:
        normalized_mode = mode.strip().lower()
        if normalized_mode not in MODES:
            typer.echo(f"Invalid mode '{mode}'. Expected one of: {', '.join(MODES)}")
            raise typer.Exit(code=1)
        inputs["mode"] = normalized_mode
    cfg = _load_config()
    root = get_project_root()
    run_id = generate_run_id()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])
    allowed_roots = get_allowed_write_roots(cfg)

    init_run(run_id, inputs, outputs_dir, allowed_roots)
    create_run_artifacts(run_id, outputs_dir, allowed_roots)
    advance_until_pause_or_end(run_id, cfg=cfg, root=root)
    status = read_run(run_id, outputs_dir).get("status", "")
    typer.echo(f"Run created: {run_id}")
    if not _print_gate_instruction(run_id, str(status)):
        typer.echo(f"Current status: {status}")


@app.command()
def approve(
    run_id: str = typer.Option(..., "--run-id", help="Run ID to approve"),
    gate: str = typer.Option(..., "--gate", help="Gate to approve: plan|patch|final"),
) -> None:
    """Approve a pending gate transition for a run."""
    cfg = _load_config()
    root = get_project_root()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])
    allowed_roots = get_allowed_write_roots(cfg)

    normalized_gate = gate.strip().lower()
    try:
        data = approve_gate(
            run_id,
            outputs_dir,
            normalized_gate,
            approver="local",
            allowed_roots=allowed_roots,
        )
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc

    typer.echo(f"Gate approved: {normalized_gate}")
    typer.echo(f"Current status: {data['status']}")


@app.command("next")
def next_step(
    run_id: str = typer.Option(..., "--run-id", help="Run ID to inspect next action"),
) -> None:
    """Advance the run via LangGraph until pause point or terminal status."""
    cfg = _load_config()
    root = get_project_root()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])
    data = read_run(run_id, outputs_dir)
    status = data.get("status")

    if status == STATUS_WAITING_APPROVAL_PATCH:
        _print_patch_review(run_id, outputs_dir)
    if _print_gate_instruction(run_id, str(status)):
        return
    if status == STATUS_FAILED:
        typer.echo("Run is in FAILED state.")
        return

    final_state = advance_until_pause_or_end(run_id, cfg=cfg, root=root)
    if final_state.status == STATUS_WAITING_APPROVAL_PATCH:
        _print_patch_review(run_id, outputs_dir)
    if _print_gate_instruction(run_id, final_state.status):
        return
    if final_state.status == STATUS_FINALIZED:
        typer.echo("Run is finalized.")
        return
    if final_state.status == STATUS_FAILED:
        data = read_run(run_id, outputs_dir)
        reason = data.get("failure_reason", "unknown")
        typer.echo(f"Run failed: {reason}")
        return
    typer.echo(f"Current status: {final_state.status}")


@app.command()
def test(
    run_id: str = typer.Argument(..., help="Run ID (e.g. from `python -m cli.main run`)"),
) -> None:
    """Run pytest via allowlist for a run_id."""
    cfg = _load_config()
    root = get_project_root()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])
    allowed_roots = get_allowed_write_roots(cfg)
    data = read_run(run_id, outputs_dir)
    edits = data.get("edits") if isinstance(data.get("edits"), dict) else {}
    if data.get("status") == STATUS_APPROVED_PATCH and edits.get("patch_text"):
        typer.echo(f"The approved patch is not applied yet: run {cli_command()} next --run-id {run_id}")
        raise typer.Exit(code=1)
    try:
        _run_tests_for_run(run_id, cfg, root, outputs_dir, allowed_roots)
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc

    typer.echo("Tests completed")


@app.command()
def validate(run_id: str = typer.Option(..., "--run-id", help="Run ID to validate contracts")) -> None:
    """Validate run contracts for a run_id."""
    cfg = _load_config()
    root = get_project_root()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])

    change_request_path = Path(outputs_dir) / run_id / "change-request.md"
    ok, issues = validate_change_request(change_request_path)
    if ok:
        typer.echo("VALID")
        return

    typer.echo("INVALID")
    for issue in issues:
        typer.echo(f"- {issue}")
    raise typer.Exit(code=1)


@app.command()
def apply(
    run_id: str = typer.Argument(..., help="Run ID"),
    patch_file: Path = typer.Argument(..., exists=True, file_okay=True, dir_okay=False),
) -> None:
    """Apply a unified diff after validating the run change contract."""
    cfg = _load_config()
    root = get_project_root()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])
    allowed_roots = get_allowed_write_roots(cfg)

    run_data = read_run(run_id, outputs_dir)
    status = str(run_data.get("status", ""))
    if status not in _APPLY_STATUSES:
        typer.echo(f"Cannot apply a patch from status '{status}'. Allowed: {', '.join(_APPLY_STATUSES)}.")
        raise typer.Exit(code=1)
    change_request_path = Path(outputs_dir) / run_id / "change-request.md"
    ok, issues = validate_change_request(change_request_path)
    if not ok:
        run_data["status"] = STATUS_FAILED
        run_data["failure_reason"] = "Invalid change-request.md contract"
        run_data["contract_issues"] = issues
        write_run(run_id, outputs_dir, run_data, allowed_roots)
        typer.echo("INVALID CONTRACT")
        for issue in issues:
            typer.echo(f"- {issue}")
        raise typer.Exit(code=1)

    unified_diff_text = patch_file.read_text(encoding="utf-8")
    if not unified_diff_text.strip():
        # It would change no file and still discard the pending proposal.
        typer.echo(f"Cannot apply an empty patch file: {patch_file}")
        raise typer.Exit(code=1)
    configure_run_logging(run_id, outputs_dir, allowed_write_roots=allowed_roots)
    limits = inspect_patch_limits(unified_diff_text, cfg=cfg)
    if limits["violations"]:
        warning = {
            "kind": "small_diff_limit",
            "source": "CLI_APPLY",
            "created_at": utc_now_iso(),
            "details": limits,
        }
        append_scope_warning(run_id, outputs_dir, warning, allowed_roots)
        append_report_section(
            Path(outputs_dir) / run_id / "run-report.md",
            "Scope Warning (CLI_APPLY)",
            format_scope_warning(limits),
        )

    changed_files = apply_patch(root, unified_diff_text, enforce_limits=False)

    try:
        transition_status(run_id, outputs_dir, STATUS_PATCH_PROPOSED, allowed_roots)
    except ValueError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=1) from exc

    run_data = read_run(run_id, outputs_dir)
    edits = run_data.get("edits") if isinstance(run_data.get("edits"), dict) else {}
    previous_files = list(edits.get("applied_files") or [])
    # At the PATCH gate, patch_text is a proposal that was never applied.
    replaced_pending_patch = status == STATUS_WAITING_APPROVAL_PATCH and bool(edits.get("patch_text"))
    applied_files = list(dict.fromkeys([*previous_files, *changed_files]))
    run_data["applied_files"] = applied_files
    edits["applied_files"] = applied_files
    # applied_diff is stored in run.json and sent to the provider by the premium review.
    secrets = [path for path in changed_files if is_secret_name(Path(path).name)]
    recorded = f"# Manual patch omitted: it changes {', '.join(secrets)}\n" if secrets else unified_diff_text
    edits["applied_diff"] = append_applied_diff(str(edits.get("applied_diff") or ""), recorded)
    edits["patch_text"] = ""
    edits["patch_note"] = ""
    run_data["edits"] = edits
    status_meta = run_data.get("status_meta") if isinstance(run_data.get("status_meta"), dict) else {}
    status_meta["message"] = "Manual patch applied."
    run_data["status_meta"] = status_meta
    approvals_state = run_data.get("approvals_state")
    if isinstance(approvals_state, dict):
        approvals_state["pending_gate"] = None
    run_data.pop("failure_reason", None)
    run_data.pop("contract_issues", None)
    write_run(run_id, outputs_dir, run_data, allowed_roots)
    # After run.json is saved: a failure here must not leave the proposal approvable.
    if replaced_pending_patch:
        _discard_pending_patch(Path(outputs_dir) / run_id)

    typer.echo(f"Applied patch with {len(changed_files)} file(s) changed")


@app.command()
def pr(run_id: str = typer.Option(..., "--run-id", help="Finalized run to publish as a GitHub PR")) -> None:
    """Commit the run's files on agent/<run_id>, push it and open a PR with gh (needs github.enabled)."""
    cfg = _load_config()
    root = get_project_root()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])
    allowed_roots = get_allowed_write_roots(cfg)
    try:
        result = publish_pull_request(run_id, cfg, root, outputs_dir, allowed_roots)
    except (PullRequestError, FileNotFoundError) as exc:
        typer.echo(f"PR not created: {exc}")
        raise typer.Exit(code=1) from exc
    typer.echo(f"Pull request: {result['url']}")


if __name__ == "__main__":
    app()
