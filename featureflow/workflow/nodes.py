from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from featureflow.artifacts import (
    PATCH_FILENAME,
    append_command_logs_to_run_report,
    append_report_section,
    create_run_artifacts,
    format_scope_warning,
)
from featureflow.config import (
    DEFAULT_TEST_COMMAND,
    cli_command,
    get_allowed_command_prefixes,
    get_allowed_commands,
    get_allowed_write_roots,
    get_llm_config,
    get_tests_config,
)
from featureflow.contracts import validate_change_request
from featureflow.errors import PatchBuildError
from featureflow.fs_ops import apply_patch, configure_run_logging, inspect_patch_limits
from featureflow.github_pr import get_github_config, publish_pull_request
from featureflow.git_ops import ensure_agent_branch, get_changed_files, get_current_diff, get_status_porcelain, list_repo_files
from featureflow.llm.modes import cfg_for_mode, get_mode_profile, resolve_mode, uses_llm
from featureflow.llm.service import generate_diagnosis, generate_plan, generate_proposed_steps, generate_review
from featureflow.patch_builder import context_path, generate_patch
from featureflow.quality import run_quality_checks
from featureflow.shell import is_command_allowed, run_command
from featureflow.storage import (
    STATUS_FAILED,
    STATUS_FINALIZED,
    STATUS_PATCH_PROPOSED,
    STATUS_PLANNED,
    STATUS_TESTS_FAILED,
    STATUS_TESTS_PASSED,
    STATUS_TESTS_RUNNING,
    STATUS_WAITING_APPROVAL_FINAL,
    STATUS_WAITING_APPROVAL_PATCH,
    STATUS_WAITING_APPROVAL_PLAN,
    append_command,
    append_scope_warning,
    read_run,
    write_run,
)
from featureflow.test_selection import SelectionResult, select_affected_tests
from featureflow.telemetry import append_node_event, write_metrics_json
from featureflow.time_utils import utc_now_iso

from .state import (
    ProposedStep,
    RunGraphState,
    append_applied_diff,
    build_graph_state,
    merge_state_into_run_data,
)


@dataclass
class NodeContext:
    cfg: dict[str, Any]
    repo_root: Path
    outputs_dir: str
    allowed_roots: list[str]
    on_node: Callable[[str], None] | None = None  # told the step that is about to run


def _run_dir(state: RunGraphState) -> Path:
    return Path(state.artifacts.run_report_path).parent


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _short_error(exc: Exception, max_len: int = 240) -> str:
    message = f"{type(exc).__name__}: {exc}".replace("\n", " ").strip()
    if len(message) <= max_len:
        return message
    return message[:max_len] + "..."


def _build_llm_context(state: RunGraphState) -> dict[str, Any]:
    return {
        "repo_tree": state.context.repo_tree,
        "key_files": state.context.key_files,
        "current_diff": state.context.current_diff,
        "branch": state.inputs.branch,
        "base_branch": state.inputs.base_branch,
    }


def _deterministic_proposed_steps(state: RunGraphState) -> list[ProposedStep]:
    guessed_file = "tests/"
    if state.context.current_diff:
        match = re.search(r"^\+\+\+ b/(.+)$", state.context.current_diff, flags=re.MULTILINE)
        if match:
            guessed_file = match.group(1)
    return [
        ProposedStep(
            id="step-1",
            file=guessed_file,
            intent="implement-story-change",
            reason="Deterministic MVP proposal derived from current context.",
        )
    ]


def _path_in_allowed_roots(path: Path, ctx: NodeContext) -> bool:
    for root in ctx.allowed_roots:
        root_path = Path(root)
        if not root_path.is_absolute():
            root_path = ctx.repo_root / root_path
        root_path = root_path.resolve(strict=False)
        if path == root_path or _is_relative_to(path, root_path):
            return True
    return False


def _sanitize_step_file(file_path: str, ctx: NodeContext) -> str | None:
    raw = str(file_path or "")
    if not raw or "\x00" in raw:
        return None
    normalized = raw.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", normalized):
        return None
    candidate_path = Path(normalized)
    if candidate_path.is_absolute():
        return None
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    rel_path = Path(*parts)
    absolute_target = (ctx.repo_root / rel_path).resolve(strict=False)
    if not _path_in_allowed_roots(absolute_target, ctx):
        return None
    repo_root = ctx.repo_root.resolve(strict=False)
    if absolute_target != repo_root and not _is_relative_to(absolute_target, repo_root):
        return None
    return absolute_target.relative_to(repo_root).as_posix()


_SKIPPED_DIRS = frozenset(
    {".git", ".cursor", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
)


def _list_repo_files(root: Path, max_entries: int = 250) -> list[str]:
    """Files to show the LLM: what git does not ignore, or a filtered walk outside git."""
    try:
        return list_repo_files(root)[:max_entries]
    except (RuntimeError, OSError):
        pass
    items: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIPPED_DIRS)
        for name in sorted(filenames):
            rel = (Path(dirpath) / name).relative_to(root).as_posix()
            items.append(rel)
            if len(items) >= max_entries:
                return items
    return items


def _read_if_exists(path: Path) -> str:
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _load_state(data: dict[str, Any], ctx: NodeContext) -> RunGraphState:
    return build_graph_state(data, ctx.cfg, ctx.repo_root, ctx.outputs_dir)


def _persist_state(state: RunGraphState, ctx: NodeContext) -> None:
    run_data = read_run(state.run_id, ctx.outputs_dir)
    merged = merge_state_into_run_data(state, run_data)
    write_run(state.run_id, ctx.outputs_dir, merged, ctx.allowed_roots)


def _sync_commands(state: RunGraphState, ctx: NodeContext) -> None:
    data = read_run(state.run_id, ctx.outputs_dir)
    commands = data.get("commands")
    if isinstance(commands, list):
        state.commands = commands
    approvals = data.get("approvals")
    if isinstance(approvals, list):
        state.approvals.approvals_log = approvals


def _mode(state: RunGraphState, ctx: NodeContext) -> str:
    return resolve_mode(ctx.cfg, state.inputs.model_dump())


def _record_llm_call(state: RunGraphState, ctx: NodeContext, node: str, ok: bool, error: str = "") -> None:
    mode = _mode(state, ctx)
    usage = dict(state.llm_usage) if state.llm_usage else {}
    calls = list(usage.get("calls") or [])
    call: dict[str, Any] = {
        "node": node,
        "model": get_mode_profile(ctx.cfg, mode).model,
        "ok": ok,
        "at": utc_now_iso(),
    }
    if error:
        call["error"] = error
    calls.append(call)
    state.llm_usage = {"mode": mode, "calls": calls, "total_calls": len(calls)}


def _ensure_usage_mode(state: RunGraphState, ctx: NodeContext) -> None:
    if not state.llm_usage:
        state.llm_usage = {"mode": _mode(state, ctx), "calls": [], "total_calls": 0}


_LIKELY_FILES_HEADER = re.compile(r"^#{1,6}\s*likely\s+files\s*$", re.IGNORECASE)


def _likely_files_from_change_request(change_request_md: str) -> list[str]:
    files: list[str] = []
    in_section = False
    for line in change_request_md.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            in_section = bool(_LIKELY_FILES_HEADER.match(stripped))
            continue
        if not in_section or not stripped.startswith(("-", "*")):
            continue
        candidate = stripped.lstrip("-* ").strip()
        match = re.search(r"`([^`]+)`", candidate)
        candidate = match.group(1) if match else candidate.split()[0] if candidate else ""
        if candidate:
            files.append(candidate)
    return files


def _steps_from_plan(state: RunGraphState, ctx: NodeContext) -> list[ProposedStep]:
    steps: list[ProposedStep] = []
    for raw in _likely_files_from_change_request(state.plan.change_request_md):
        sanitized = _sanitize_step_file(raw, ctx)
        if sanitized and sanitized not in {step.file for step in steps}:
            steps.append(
                ProposedStep(
                    id=f"plan-{len(steps) + 1}",
                    file=sanitized,
                    intent="implement-story-change",
                    reason="Listed under 'Likely Files' in change-request.md.",
                )
            )
    return steps


def load_context_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "LOAD_CONTEXT"
    state.status_meta.stage = "context_loaded"

    key_files = {}
    # featureflow.yaml is left out on purpose: it may hold llm.api_key, and this context is
    # sent to the LLM provider and stored in run.json.
    for name in ("pyproject.toml", "pytest.ini"):
        content = _read_if_exists(ctx.repo_root / name)
        if content:
            key_files[name] = content[:12000]

    try:
        current_diff = get_current_diff(ctx.repo_root)
    except RuntimeError as exc:
        current_diff = ""
        state.status_meta.message = f"git diff unavailable: {exc}"

    state.context.repo_tree = _list_repo_files(ctx.repo_root)
    state.context.key_files = key_files
    state.context.constraints = {
        "allowed_write_roots": get_allowed_write_roots(ctx.cfg),
        "allowed_commands": ctx.cfg.get("security", {}).get("allowed_commands", []),
    }
    state.context.current_diff = current_diff
    state.status = STATUS_PLANNED
    append_report_section(Path(state.artifacts.run_report_path), "Node LOAD_CONTEXT", "Context and repository metadata loaded.")
    _persist_state(state, ctx)
    return state.model_dump()


def plan_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "PLAN"
    state.status_meta.stage = "planned"

    create_run_artifacts(state.run_id, ctx.outputs_dir, ctx.allowed_roots, overwrite=False)
    run_dir = _run_dir(state)
    change_request_path = run_dir / "change-request.md"
    test_plan_path = run_dir / "test-plan.md"
    plan_source = "templates"
    plan_note = "LLM disabled or story missing; using existing templates."

    mode = _mode(state, ctx)
    _ensure_usage_mode(state, ctx)
    mode_cfg = cfg_for_mode(ctx.cfg, mode)
    llm_cfg = get_llm_config(mode_cfg)
    if uses_llm(ctx.cfg, mode, "PLAN") and state.inputs.story.strip():
        try:
            generated = generate_plan(
                story=state.inputs.story,
                context_dict=_build_llm_context(state),
                cfg=mode_cfg,
            )
            change_request_path.write_text(generated.change_request_md, encoding="utf-8")
            test_plan_path.write_text(generated.test_plan_md, encoding="utf-8")
            plan_source = "llm"
            plan_note = (
                f"Plan artifacts generated from LLM (provider: {llm_cfg.get('provider', 'openai')}, "
                f"model: {llm_cfg.get('model', '')})."
            )
            _record_llm_call(state, ctx, "PLAN", ok=True)
        except Exception as exc:
            plan_source = "fallback"
            plan_note = f"LLM plan generation failed; templates kept. {_short_error(exc)}"
            _record_llm_call(state, ctx, "PLAN", ok=False, error=_short_error(exc))

    state.plan.change_request_md = _read_if_exists(change_request_path)
    state.plan.test_plan_md = _read_if_exists(test_plan_path)

    if state.inputs.story:
        state.plan.done_criteria = [
            "changes aligned with story",
            "pytest executed via allowlist",
        ]
    state.status_meta.message = "Plan artifacts are ready."
    append_report_section(
        Path(state.artifacts.run_report_path),
        "Node PLAN",
        "\n".join(
            [
                f"- Mode: `{mode}`",
                f"- Source: `{plan_source}`",
                f"- Detail: {plan_note}",
                "- Plan artifacts synced into graph state.",
            ]
        ),
    )
    _persist_state(state, ctx)
    return state.model_dump()


# A whole run of characters that can be part of a path; matching it whole keeps the scan linear.
_PATH_TOKEN = re.compile(r"[^\s\"'`:;,=()\[\]{}<>|*?]+")
# Test output is untrusted and unbounded: cap what gets looked up on disk.
_MAX_PATH_CHARS = 1024
_MAX_NAMED_FILES = 500
_MAX_FAILURE_LINE_CHARS = 1000


def _without_ignored(paths: list[str], repo_root: Path) -> list[str]:
    """Drop what git ignores; outside git, what sits in a dependency or cache folder."""
    try:
        # The full listing: _list_repo_files caps it for the prompt.
        visible = {os.path.normcase(path) for path in list_repo_files(repo_root)}
    except (RuntimeError, OSError):
        skipped = _SKIPPED_DIRS | {"site-packages"}
        return [path for path in paths if skipped.isdisjoint(path.split("/")[:-1])]
    return [path for path in paths if os.path.normcase(path) in visible]


def _fix_context_files(state: RunGraphState, ctx: NodeContext) -> list[str]:
    """Python files named by the failures, the test output or 'Likely Files', minus the applied ones."""
    output = "\n".join([*state.tests.failures, state.tests.last_stdout, state.tests.last_stderr])
    tokens = (match.group().rstrip(".") for match in _PATH_TOKEN.finditer(output))
    named = dict.fromkeys(t for t in tokens if t.endswith(".py") and len(t) <= _MAX_PATH_CHARS)
    found: dict[str, str] = {}
    for raw in [*list(named)[:_MAX_NAMED_FILES], *_likely_files_from_change_request(state.plan.change_request_md)]:
        rel = context_path(raw, ctx.repo_root, ctx.allowed_roots, ctx.cfg)
        if rel and rel.endswith(".py"):
            found.setdefault(os.path.normcase(rel), rel)
    applied = {os.path.normcase(path) for path in state.edits.applied_files}
    return _without_ignored([rel for key, rel in found.items() if key not in applied], ctx.repo_root)


def _failure_report(state: RunGraphState, max_chars: int) -> dict[str, Any]:
    # Keep the tail of the output: pytest prints the failure summary last.
    output = f"{state.tests.last_stdout}\n{state.tests.last_stderr}"
    return {
        "failures": [line[:_MAX_FAILURE_LINE_CHARS] for line in state.tests.failures[:50]],
        "test_output": output[-max_chars:],
        "diagnosis": state.tests.diagnosis,
    }


def _already_applied_note() -> str:
    return (
        "The generated patch is already applied and no new one was generated. Fix with "
        f"`{cli_command()} apply`, or approve to run the tests again."
    )


# Proposal sources whose steps name real target files; fallback steps are only a guess.
_SOURCES_WITH_TARGET_FILES = frozenset({"llm", "plan-likely-files", "test-failure-fix"})


def _applied_file_steps(state: RunGraphState, intent: str, reason: str) -> list[ProposedStep]:
    return [
        ProposedStep(id=f"applied-{idx}", file=file_path, intent=intent, reason=reason)
        for idx, file_path in enumerate(state.edits.applied_files, start=1)
    ]


def _new_proposed_steps(state: RunGraphState, ctx: NodeContext) -> tuple[list[ProposedStep], str, str]:
    """Steps for a run with nothing applied yet. Returns (steps, source, detail for the run-report)."""
    mode = _mode(state, ctx)
    _ensure_usage_mode(state, ctx)
    mode_cfg = cfg_for_mode(ctx.cfg, mode)
    llm_cfg = get_llm_config(mode_cfg)

    if not uses_llm(ctx.cfg, mode, "PROPOSE_CHANGES"):
        reason = "LLM disabled" if not llm_cfg["enabled"] else f"mode `{mode}` skips LLM proposals"
        plan_steps = _steps_from_plan(state, ctx)
        if plan_steps:
            note = f"{reason}; steps taken from 'Likely Files' in change-request.md."
            return plan_steps, "plan-likely-files", note
        return _deterministic_proposed_steps(state), "fallback-deterministic", f"{reason}; deterministic fallback used."

    try:
        generated = generate_proposed_steps(
            story=state.inputs.story,
            change_request_md=state.plan.change_request_md,
            test_plan_md=state.plan.test_plan_md,
            context_dict=_build_llm_context(state),
            cfg=mode_cfg,
        )
        _record_llm_call(state, ctx, "PROPOSE_CHANGES", ok=True)
        valid_steps: list[ProposedStep] = []
        for idx, step in enumerate(generated.steps, start=1):
            sanitized_file = _sanitize_step_file(step.file, ctx)
            if not sanitized_file:
                continue
            step_id = step.id.strip() or f"step-{idx}"
            valid_steps.append(
                ProposedStep(id=step_id, file=sanitized_file, intent=step.intent, reason=step.reason)
            )
    except Exception as exc:
        _record_llm_call(state, ctx, "PROPOSE_CHANGES", ok=False, error=_short_error(exc))
        note = f"LLM proposal failed; deterministic fallback used. {_short_error(exc)}"
        return _deterministic_proposed_steps(state), "fallback-deterministic", note

    if not valid_steps:
        note = "LLM returned no valid steps; deterministic fallback used."
        return _deterministic_proposed_steps(state), "fallback-deterministic", note
    note = (
        f"LLM generated {len(valid_steps)} valid step(s) "
        f"(provider: {llm_cfg.get('provider', 'openai')}, model: {llm_cfg.get('model', '')})."
    )
    return valid_steps, "llm", note


def _generates_patches(state: RunGraphState, ctx: NodeContext) -> bool:
    llm_cfg = get_llm_config(cfg_for_mode(ctx.cfg, _mode(state, ctx)))
    return bool(llm_cfg["enabled"] and llm_cfg["generate_patch"])


def _generate_proposal_patch(state: RunGraphState, ctx: NodeContext, proposal_source: str) -> list[str]:
    """Fill edits.patch_text, or edits.patch_note when there is no patch. Returns run-report lines."""
    if not _generates_patches(state, ctx):
        return []
    if proposal_source not in _SOURCES_WITH_TARGET_FILES:
        state.edits.patch_note = "No patch was generated: no target files were identified."
        return [f"- {state.edits.patch_note}"]
    mode_cfg = cfg_for_mode(ctx.cfg, _mode(state, ctx))
    fix_inputs: dict[str, Any] = {}
    if state.tests.failures:
        fix_inputs["failure"] = _failure_report(state, get_llm_config(mode_cfg)["max_diff_chars"])
    if proposal_source == "test-failure-fix":
        context_files = _fix_context_files(state, ctx)
        if context_files:
            fix_inputs["context_files"] = context_files
    try:
        patch = generate_patch(
            story=state.inputs.story,
            change_request_md=state.plan.change_request_md,
            test_plan_md=state.plan.test_plan_md,
            steps=[step.model_dump() for step in state.edits.proposed_steps],
            repo_root=ctx.repo_root,
            allowed_roots=ctx.allowed_roots,
            cfg=mode_cfg,
            **fix_inputs,
        )
    except Exception as exc:
        error = _short_error(exc)
        for _ in range(exc.attempts if isinstance(exc, PatchBuildError) else 1):
            _record_llm_call(state, ctx, "GENERATE_PATCH", ok=False, error=error)
        state.edits.patch_note = f"No patch was generated: {error}"
        return [f"- {state.edits.patch_note}"]

    for attempt in range(1, patch.attempts + 1):
        _record_llm_call(state, ctx, "GENERATE_PATCH", ok=attempt == patch.attempts)
    # Bytes: text mode would translate newlines on Windows.
    (_run_dir(state) / PATCH_FILENAME).write_bytes(patch.patch_text.encode("utf-8"))
    state.edits.patch_text = patch.patch_text
    return [
        f"- Patch generated (attempts: {patch.attempts}), saved to `{PATCH_FILENAME}`. Files:",
        *[f"  - `{path}`" for path in patch.files],
    ]


def _refresh_pending_patch(state: RunGraphState, ctx: NodeContext, proposal_source: str) -> list[str]:
    """Leave in edits.patch_text only what approving the next PATCH gate may apply."""
    edits = state.edits
    # Runs saved before applied_diff existed kept the applied patch in patch_text: it must not
    # stay pending, or approving the gate would apply it again.
    applied_still_pending = bool(edits.applied_files and edits.patch_text and not edits.applied_diff)
    if applied_still_pending:
        edits.applied_diff = append_applied_diff("", edits.patch_text)
    edits.patch_text = ""
    if proposal_source == "already-applied":
        edits.patch_note = _already_applied_note() if applied_still_pending else ""
        return []
    edits.patch_note = ""
    # The previous round, or a proposal interrupted before run.json was saved, may have left its file.
    (_run_dir(state) / PATCH_FILENAME).unlink(missing_ok=True)
    return _generate_proposal_patch(state, ctx, proposal_source)


def propose_changes_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "PROPOSE_CHANGES"
    state.status_meta.stage = "changes_proposed"

    if not state.edits.applied_files:
        proposed, proposal_source, proposal_note = _new_proposed_steps(state, ctx)
    elif state.tests.failures and _generates_patches(state, ctx):
        proposed = _applied_file_steps(
            state, "fix-test-failure", "Tests or quality checks failed after this file was changed."
        )
        proposal_source = "test-failure-fix"
        proposal_note = "Tests or quality checks failed; asking the LLM to fix the applied changes."
    else:
        proposed = _applied_file_steps(
            state, "review-applied-changes", "File already changed in this run; no new change is proposed."
        )
        proposal_source = "already-applied"
        proposal_note = "Changes already applied; reviewing changed files."

    state.edits.proposed_steps = proposed
    state.edits.selected_step_id = proposed[0].id
    patch_lines = _refresh_pending_patch(state, ctx, proposal_source)

    state.status = STATUS_PATCH_PROPOSED
    append_report_section(
        Path(state.artifacts.run_report_path),
        "Node PROPOSE_CHANGES",
        "\n".join(
            [
                f"- Source: `{proposal_source}`",
                f"- Detail: {proposal_note}",
                *[f"- `{step.file}`: {step.intent}" for step in proposed],
                *patch_lines,
            ]
        ),
    )
    _persist_state(state, ctx)
    return state.model_dump()


def await_approval_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "AWAIT_APPROVAL"
    state.status_meta.stage = "await_approval"
    state.approvals.approved = False

    if state.status in {STATUS_PLANNED}:
        state.approvals.pending_gate = "plan"
        state.status = STATUS_WAITING_APPROVAL_PLAN
        state.status_meta.message = "Waiting for PLAN approval."
    elif state.status == STATUS_PATCH_PROPOSED:
        state.approvals.pending_gate = "patch"
        state.status = STATUS_WAITING_APPROVAL_PATCH
        message = "Waiting for PATCH approval."
        if state.edits.patch_text:
            if state.loop_iters > 0:
                message += f" This is fix attempt {state.loop_iters} of {state.limits.max_iters}."
            message += f" Review the proposed patch in {PATCH_FILENAME}."
        if state.edits.patch_note:
            message += f" {state.edits.patch_note}"
        state.status_meta.message = message
    elif state.status in {STATUS_TESTS_PASSED}:
        state.approvals.pending_gate = "final"
        state.status = STATUS_WAITING_APPROVAL_FINAL
        state.status_meta.message = "Waiting for FINAL approval."
    elif state.status == STATUS_WAITING_APPROVAL_PLAN:
        state.approvals.pending_gate = "plan"
    elif state.status == STATUS_WAITING_APPROVAL_PATCH:
        state.approvals.pending_gate = "patch"
    elif state.status == STATUS_WAITING_APPROVAL_FINAL:
        state.approvals.pending_gate = "final"

    _persist_state(state, ctx)
    return state.model_dump()


def _fail_apply(state: RunGraphState, ctx: NodeContext, message: str) -> dict[str, Any]:
    state.status = STATUS_FAILED
    state.status_meta.ok = False
    state.status_meta.message = message
    run_data = read_run(state.run_id, ctx.outputs_dir)
    run_data["failure_reason"] = message
    write_run(state.run_id, ctx.outputs_dir, run_data, ctx.allowed_roots)
    append_report_section(Path(state.artifacts.run_report_path), "Node APPLY_CHANGES", f"- {message}")
    _persist_state(state, ctx)
    return state.model_dump()


def apply_changes_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "APPLY_CHANGES"
    state.status_meta.stage = "applying_changes"

    try:
        branch_name = ensure_agent_branch(state.run_id, ctx.repo_root)
        state.edits.branch_name = branch_name
    except RuntimeError as exc:
        # Without a patch to apply there is nothing to protect: the tests still run.
        if state.edits.patch_text.strip():
            return _fail_apply(state, ctx, f"Failed to ensure agent branch: {exc}")
        state.status_meta.message = f"No agent branch: {exc}"

    if state.edits.patch_text.strip():
        limits = inspect_patch_limits(state.edits.patch_text, cfg=ctx.cfg)
        if limits["violations"]:
            warning = {
                "kind": "small_diff_limit",
                "source": "APPLY_CHANGES",
                "created_at": utc_now_iso(),
                "details": limits,
            }
            append_scope_warning(state.run_id, ctx.outputs_dir, warning, ctx.allowed_roots)
            append_report_section(
                Path(state.artifacts.run_report_path),
                "Scope Warning (APPLY_CHANGES)",
                format_scope_warning(limits),
            )
        configure_run_logging(state.run_id, ctx.outputs_dir, allowed_write_roots=ctx.allowed_roots)
        try:
            changed = apply_patch(ctx.repo_root, state.edits.patch_text, enforce_limits=False)
            state.edits.applied_files = list(dict.fromkeys([*state.edits.applied_files, *changed]))
        except Exception as exc:
            return _fail_apply(state, ctx, f"Patch application failed: {exc}")
        state.edits.applied_diff = append_applied_diff(state.edits.applied_diff, state.edits.patch_text)

    state.edits.patch_text = ""
    state.edits.patch_note = ""
    state.status = STATUS_TESTS_RUNNING
    append_report_section(
        Path(state.artifacts.run_report_path),
        "Node APPLY_CHANGES",
        f"Branch: `{state.edits.branch_name}`\nApplied files: {', '.join(state.edits.applied_files) or '(none)'}",
    )
    _persist_state(state, ctx)
    return state.model_dump()


def full_suite_command(allowed_commands: list[list[str]], configured: list[str] | None) -> list[str]:
    if configured and configured in allowed_commands:
        return list(configured)
    # Prefer cross-platform "python -m pytest -q" when allowed (Windows often lacks pytest on PATH)
    for candidate in (DEFAULT_TEST_COMMAND, ["pytest", "-q"]):
        if candidate in allowed_commands:
            return list(candidate)
    if configured:
        return list(configured)
    return allowed_commands[0] if allowed_commands else ["pytest", "-q"]


def _changed_files_for_selection(state: RunGraphState, ctx: NodeContext) -> list[str]:
    if state.edits.applied_files:
        return list(state.edits.applied_files)
    try:
        return get_changed_files(ctx.repo_root)
    except RuntimeError:
        return []


def _select_test_command(
    state: RunGraphState,
    ctx: NodeContext,
    allowed_commands: list[list[str]],
    allowed_prefixes: list[list[str]],
) -> tuple[list[str], SelectionResult]:
    tests_cfg = get_tests_config(ctx.cfg)
    full_cmd = full_suite_command(allowed_commands, tests_cfg["command"])
    if tests_cfg["selection"] != "affected":
        return full_cmd, SelectionResult(mode="all", reason="Test selection disabled (tests.selection: all).")

    selection = select_affected_tests(ctx.repo_root, _changed_files_for_selection(state, ctx))
    if selection.mode != "affected":
        return full_cmd, selection

    base = tests_cfg["command"] or DEFAULT_TEST_COMMAND
    candidate = [*base, *selection.tests]
    if not is_command_allowed(candidate, allowed_commands, allowed_prefixes):
        return full_cmd, SelectionResult(
            mode="all",
            reason=(
                f"Selected tests could not run: {base} is not in security.allowed_command_prefixes "
                "(allowlist); running the full suite."
            ),
        )
    return candidate, selection


def run_tests_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "RUN_TESTS"
    state.status_meta.stage = "tests_running"
    state.status = STATUS_TESTS_RUNNING
    state.quality = {}
    _persist_state(state, ctx)

    allowed_commands = get_allowed_commands(ctx.cfg)
    allowed_prefixes = get_allowed_command_prefixes(ctx.cfg)
    timeout_seconds = int(ctx.cfg.get("runs", {}).get("timeout_seconds", 600))
    pytest_cmd, selection = _select_test_command(state, ctx, allowed_commands, allowed_prefixes)
    state.tests.selection = selection.to_dict()
    started = time.time()
    try:
        result = run_command(
            pytest_cmd,
            allowed_commands,
            None,
            ctx.outputs_dir,
            timeout_seconds,
            cwd=ctx.repo_root,
            allowed_write_roots=ctx.allowed_roots,
            allowed_prefixes=allowed_prefixes,
        )
    except PermissionError as exc:
        now = utc_now_iso()
        result = {
            "command": pytest_cmd,
            "started_at": now,
            "finished_at": now,
            "exit_code": 1,
            "stdout": "",
            "stderr": f"Command not allowed: {exc}",
            "timeout_seconds": timeout_seconds,
        }
    if "started_at" not in result or "finished_at" not in result:
        now = utc_now_iso()
        result.setdefault("started_at", now)
        result.setdefault("finished_at", now)
    result.setdefault("timeout_seconds", timeout_seconds)
    append_command(state.run_id, ctx.outputs_dir, result, ctx.allowed_roots)
    state.tests.duration_sec = max(0.0, time.time() - started)
    state.tests.last_stdout = str(result.get("stdout", ""))
    state.tests.last_stderr = str(result.get("stderr", ""))
    state.tests.results.append(
        {
            "command": result.get("command", pytest_cmd),
            "exit_code": result.get("exit_code"),
            "stdout": state.tests.last_stdout,
            "stderr": state.tests.last_stderr,
        }
    )
    exit_code = result.get("exit_code")
    state.status = STATUS_TESTS_PASSED if exit_code == 0 else STATUS_TESTS_FAILED
    _sync_commands(state, ctx)
    append_command_logs_to_run_report(state.run_id, ctx.outputs_dir, ctx.allowed_roots)

    selection_line = f"Test selection: `{selection.mode}` — {selection.reason}"
    if selection.tests:
        selection_line += "\n" + "\n".join(f"- `{path}`" for path in selection.tests)
    append_report_section(
        Path(state.artifacts.run_report_path),
        "Node RUN_TESTS",
        f"{selection_line}\nExit code: {exit_code}\nStdout:\n{state.tests.last_stdout}\nStderr:\n{state.tests.last_stderr}",
    )
    _persist_state(state, ctx)
    return state.model_dump()


def diagnose_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "DIAGNOSE"
    state.status_meta.stage = "diagnosed"

    failures: list[str] = []
    if state.quality.get("blocking_failed"):
        failures = list(state.quality.get("failure_lines") or ["Blocking quality check failed."])
    for line in ([] if failures else state.tests.last_stdout.splitlines()):
        if "FAILED" in line or "ERROR" in line:
            failures.append(line.strip())
    if not failures and state.tests.last_stderr:
        failures.append(state.tests.last_stderr.splitlines()[0].strip())
    if not failures:
        failures.append("No explicit pytest failure parsed.")

    state.tests.failures = failures
    state.tests.diagnosis = {}
    state.status_meta.message = "Test failures diagnosed."
    lines = [f"- {item}" for item in failures]
    mode = _mode(state, ctx)
    if uses_llm(ctx.cfg, mode, "DIAGNOSE"):
        try:
            diagnosis = generate_diagnosis(
                story=state.inputs.story,
                failures=failures,
                test_output=f"{state.tests.last_stdout}\n{state.tests.last_stderr}",
                change_request_md=state.plan.change_request_md,
                applied_files=list(state.edits.applied_files),
                cfg=cfg_for_mode(ctx.cfg, mode),
            )
            state.tests.diagnosis = diagnosis.model_dump()
            _record_llm_call(state, ctx, "DIAGNOSE", ok=True)
            lines += [
                "",
                f"**LLM diagnosis** (`{mode}` mode)",
                f"- Summary: {diagnosis.summary}",
                f"- Likely cause: {diagnosis.likely_cause}",
                f"- Suggested fix: {diagnosis.suggested_fix}",
                f"- Fix target: `{diagnosis.fix_target}`",
            ]
        except Exception as exc:
            _record_llm_call(state, ctx, "DIAGNOSE", ok=False, error=_short_error(exc))
            lines.append(f"- LLM diagnosis unavailable: {_short_error(exc)}")
    append_report_section(Path(state.artifacts.run_report_path), "Node DIAGNOSE", "\n".join(lines))
    _persist_state(state, ctx)
    return state.model_dump()


def fix_loop_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "FIX_LOOP"
    state.status_meta.stage = "fix_loop"

    next_iter = state.loop_iters + 1
    if next_iter > state.limits.max_iters:
        state.status = STATUS_FAILED
        state.status_meta.ok = False
        state.status_meta.message = "Max iterations exceeded"
        run_data = read_run(state.run_id, ctx.outputs_dir)
        run_data["failure_reason"] = "Max iterations exceeded"
        write_run(state.run_id, ctx.outputs_dir, run_data, ctx.allowed_roots)
    else:
        state.loop_iters = next_iter
        state.status = STATUS_PATCH_PROPOSED
        state.status_meta.message = f"Retrying change proposal ({next_iter}/{state.limits.max_iters})."
    _persist_state(state, ctx)
    return state.model_dump()


def quality_checks_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "QUALITY_CHECKS"
    state.status_meta.stage = "quality_checks"

    timeout_seconds = int(ctx.cfg.get("runs", {}).get("timeout_seconds", 600))
    report = run_quality_checks(
        ctx.repo_root,
        _changed_files_for_selection(state, ctx),
        ctx.cfg,
        timeout_seconds=timeout_seconds,
    )
    state.quality = {**report.to_dict(), "failure_lines": report.failure_lines()}
    if report.results:
        append_report_section(Path(state.artifacts.run_report_path), "Node QUALITY_CHECKS", report.to_markdown())

    if report.blocking_failed:
        state.status = STATUS_TESTS_FAILED
        state.status_meta.message = "Blocking quality checks failed."
    else:
        state.status = STATUS_TESTS_PASSED
        failed = [r.plugin for r in report.results if r.status == "failed"]
        if failed:
            note = f"Quality warnings (non-blocking): {', '.join(failed)} reported findings."
            state.risk.notes = sorted(set([*state.risk.notes, note]))
    _persist_state(state, ctx)
    return state.model_dump()


def regression_risk_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "REGRESSION_RISK"
    state.status_meta.stage = "risk_analysis"

    impacted = list(state.edits.applied_files)
    if not impacted:
        try:
            diff = get_current_diff(ctx.repo_root)
            impacted = re.findall(r"^\+\+\+ b/(.+)$", diff, flags=re.MULTILINE)
        except RuntimeError:
            impacted = []
    impacted = sorted(set(impacted))
    carried_notes = [note for note in state.risk.notes if note.startswith("Quality warnings")]
    state.risk.impacted_paths = impacted
    if not impacted:
        state.risk.regression_level = "low"
        state.risk.notes = ["No changed paths detected in current diff."]
    elif len(impacted) <= 3:
        state.risk.regression_level = "medium"
        state.risk.notes = ["Small surface changed; verify related modules."]
    else:
        state.risk.regression_level = "high"
        state.risk.notes = ["Multiple files changed; broad regression surface."]
    state.risk.notes = [*state.risk.notes, *carried_notes]
    selected = state.tests.selection.get("tests") if state.tests.selection.get("mode") == "affected" else None
    state.risk.suggested_tests = (
        [f"python -m pytest -q {' '.join(selected)}", "python -m pytest -q"] if selected else ["python -m pytest -q"]
    )

    append_report_section(
        Path(state.artifacts.risk_report_path),
        "Regression Risk",
        "\n".join(
            [
                f"- Level: {state.risk.regression_level}",
                f"- Impacted paths: {', '.join(state.risk.impacted_paths) or '(none)'}",
                f"- Suggested tests: {', '.join(state.risk.suggested_tests)}",
                *[f"- Note: {note}" for note in state.risk.notes],
            ]
        ),
    )
    _persist_state(state, ctx)
    return state.model_dump()


def review_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "REVIEW"
    state.status_meta.stage = "review"

    change_request = Path(state.artifacts.change_request_path)
    ok, issues = validate_change_request(change_request)
    state.status = STATUS_TESTS_PASSED
    if not ok:
        state.status_meta.ok = True
        state.status_meta.message = "Review completed with contract warnings."
        notes = [f"Contract warning: {issue}" for issue in issues]
        state.risk.notes = sorted(set([*state.risk.notes, *notes]))
    else:
        state.status_meta.message = "Review passed; waiting for final approval."

    mode = _mode(state, ctx)
    if uses_llm(ctx.cfg, mode, "REVIEW"):
        # The applied patches come first: git diff leaves out the files they created.
        diff = state.edits.applied_diff
        if not diff:
            try:
                diff = get_current_diff(ctx.repo_root)
            except RuntimeError:
                diff = ""
        try:
            review = generate_review(
                story=state.inputs.story,
                change_request_md=state.plan.change_request_md,
                diff=diff,
                test_summary=state.tests.last_stdout[-2000:],
                cfg=cfg_for_mode(ctx.cfg, mode),
            )
            _record_llm_call(state, ctx, "REVIEW", ok=True)
            notes = [f"LLM review: {issue}" for issue in review.issues]
            state.risk.notes = sorted(set([*state.risk.notes, *notes]))
            body = [f"- Verdict: `{review.verdict}`", *[f"- {issue}" for issue in review.issues]]
        except Exception as exc:
            _record_llm_call(state, ctx, "REVIEW", ok=False, error=_short_error(exc))
            body = [f"- LLM review unavailable: {_short_error(exc)}"]
        append_report_section(Path(state.artifacts.run_report_path), "Node REVIEW (LLM)", "\n".join(body))
    _persist_state(state, ctx)
    return state.model_dump()


def finalize_node(data: dict[str, Any], ctx: NodeContext) -> dict[str, Any]:
    state = _load_state(data, ctx)
    state.status_meta.last_node = "FINALIZE"
    state.status_meta.stage = "finalized"
    state.status = STATUS_FINALIZED
    append_command_logs_to_run_report(state.run_id, ctx.outputs_dir, ctx.allowed_roots)

    report_lines = [
        f"- Final status: `{state.status}`",
        f"- Loop iterations: `{state.loop_iters}`",
        f"- Applied files: {', '.join(state.edits.applied_files) or '(none)'}",
        f"- Risk level: `{state.risk.regression_level}`",
    ]
    append_report_section(Path(state.artifacts.run_report_path), "Final Summary", "\n".join(report_lines))

    pr_comment = Path(state.artifacts.pr_comment_path)
    pr_comment.write_text(
        "\n".join(
            [
                "# PR Comment",
                "",
                "## Summary",
                f"- Story: {state.inputs.story or '(not provided)'}",
                f"- Status: {state.status}",
                f"- Changed files: {', '.join(state.edits.applied_files) or '(none)'}",
                "",
                "## Validation",
                f"- Last test result: {'passed' if state.status_meta.ok else 'check run-report.md'}",
                "",
                "## Risk",
                f"- Level: {state.risk.regression_level}",
                f"- Impacted paths: {', '.join(state.risk.impacted_paths) or '(none)'}",
            ]
        ),
        encoding="utf-8",
    )
    _persist_state(state, ctx)

    gh_cfg = get_github_config(ctx.cfg)
    if gh_cfg["enabled"] and gh_cfg["auto_pr"]:
        # Runs only after FINALIZED is persisted: the final human gate already approved delivery.
        try:
            pr = publish_pull_request(state.run_id, ctx.cfg, ctx.repo_root, ctx.outputs_dir, ctx.allowed_roots)
            state.status_meta.message = f"Pull request opened: {pr.get('url', '')}"
        except Exception as exc:
            error = _short_error(exc, max_len=500)
            run_data = read_run(state.run_id, ctx.outputs_dir)
            run_data["pr_error"] = error
            write_run(state.run_id, ctx.outputs_dir, run_data, ctx.allowed_roots)
            append_report_section(Path(state.artifacts.run_report_path), "Pull Request (auto_pr)", f"- Failed: {error}")
            state.status_meta.message = "Run finalized; automatic PR failed (see run-report.md)."
        _persist_state(state, ctx)
    return state.model_dump()


def _safe_record_node_telemetry(
    run_id: str,
    node_name: str,
    started_at: str,
    finished_at: str,
    duration_sec: float,
    status_before: str,
    status_after: str,
    ok: bool,
    ctx: NodeContext,
) -> None:
    if not run_id:
        return
    try:
        append_node_event(
            run_id=run_id,
            outputs_dir=ctx.outputs_dir,
            node=node_name,
            started_at=started_at,
            finished_at=finished_at,
            duration_sec=duration_sec,
            status_before=status_before,
            status_after=status_after,
            ok=ok,
            allowed_roots=ctx.allowed_roots,
        )
        write_metrics_json(run_id, ctx.outputs_dir, ctx.allowed_roots)
    except Exception:
        # Telemetry must not break the workflow execution path.
        return


def _instrument_node_handler(
    node_name: str,
    handler: Callable[[dict[str, Any]], dict[str, Any]],
    ctx: NodeContext,
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def _wrapped(data: dict[str, Any]) -> dict[str, Any]:
        run_id = str(data.get("run_id", ""))
        status_before = str(data.get("status", ""))
        started_at = utc_now_iso()
        started_monotonic = time.perf_counter()
        if ctx.on_node is not None:
            try:
                ctx.on_node(node_name)
            except Exception:  # showing progress must not stop the run
                pass
        try:
            out = handler(data)
        except Exception:
            finished_at = utc_now_iso()
            elapsed = max(0.0, time.perf_counter() - started_monotonic)
            _safe_record_node_telemetry(
                run_id=run_id,
                node_name=node_name,
                started_at=started_at,
                finished_at=finished_at,
                duration_sec=elapsed,
                status_before=status_before,
                status_after=status_before,
                ok=False,
                ctx=ctx,
            )
            raise

        finished_at = utc_now_iso()
        elapsed = max(0.0, time.perf_counter() - started_monotonic)
        status_after = str(out.get("status", status_before))
        ok = True
        status_meta = out.get("status_meta")
        if isinstance(status_meta, dict):
            ok = bool(status_meta.get("ok", True))
        _safe_record_node_telemetry(
            run_id=run_id,
            node_name=node_name,
            started_at=started_at,
            finished_at=finished_at,
            duration_sec=elapsed,
            status_before=status_before,
            status_after=status_after,
            ok=ok,
            ctx=ctx,
        )
        return out

    return _wrapped


def get_node_handlers(ctx: NodeContext) -> dict[str, Any]:
    handlers = {
        "LOAD_CONTEXT": lambda data: load_context_node(data, ctx),
        "PLAN": lambda data: plan_node(data, ctx),
        "PROPOSE_CHANGES": lambda data: propose_changes_node(data, ctx),
        "AWAIT_APPROVAL": lambda data: await_approval_node(data, ctx),
        "APPLY_CHANGES": lambda data: apply_changes_node(data, ctx),
        "RUN_TESTS": lambda data: run_tests_node(data, ctx),
        "DIAGNOSE": lambda data: diagnose_node(data, ctx),
        "FIX_LOOP": lambda data: fix_loop_node(data, ctx),
        "QUALITY_CHECKS": lambda data: quality_checks_node(data, ctx),
        "REGRESSION_RISK": lambda data: regression_risk_node(data, ctx),
        "REVIEW": lambda data: review_node(data, ctx),
        "FINALIZE": lambda data: finalize_node(data, ctx),
    }
    return {
        node_name: _instrument_node_handler(node_name, handler, ctx)
        for node_name, handler in handlers.items()
    }


def safe_git_status(repo_root: Path) -> str:
    try:
        return get_status_porcelain(repo_root)
    except RuntimeError:
        return ""
