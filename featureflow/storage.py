from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, TypeVar

from .config import get_project_root
from .run_state import RunStatus, coerce_status, is_valid_transition
from .time_utils import utc_now_iso

STATUS_CREATED = RunStatus.CREATED.value
STATUS_PLANNED = RunStatus.PLANNED.value
STATUS_WAITING_APPROVAL_PLAN = RunStatus.WAITING_APPROVAL_PLAN.value
STATUS_APPROVED_PLAN = RunStatus.APPROVED_PLAN.value
STATUS_PATCH_PROPOSED = RunStatus.PATCH_PROPOSED.value
STATUS_WAITING_APPROVAL_PATCH = RunStatus.WAITING_APPROVAL_PATCH.value
STATUS_APPROVED_PATCH = RunStatus.APPROVED_PATCH.value
STATUS_TESTS_RUNNING = RunStatus.TESTS_RUNNING.value
STATUS_TESTS_FAILED = RunStatus.TESTS_FAILED.value
STATUS_TESTS_PASSED = RunStatus.TESTS_PASSED.value
STATUS_WAITING_APPROVAL_FINAL = RunStatus.WAITING_APPROVAL_FINAL.value
STATUS_FINALIZED = RunStatus.FINALIZED.value
STATUS_FAILED = RunStatus.FAILED.value

# Windows refuses to replace or read run.json while another handle is on it.
_RETRY_ATTEMPTS = 20
_RETRY_DELAY_SECONDS = 0.025
_T = TypeVar("_T")

GATE_PLAN = "plan"
GATE_PATCH = "patch"
GATE_FINAL = "final"

GATE_TRANSITIONS = {
    GATE_PLAN: (RunStatus.WAITING_APPROVAL_PLAN, RunStatus.APPROVED_PLAN),
    GATE_PATCH: (RunStatus.WAITING_APPROVAL_PATCH, RunStatus.APPROVED_PATCH),
    GATE_FINAL: (RunStatus.WAITING_APPROVAL_FINAL, RunStatus.FINALIZED),
}


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def validate_write_path(path: Path, allowed_roots: list[str]) -> None:
    path = path.resolve()
    repo_root = get_project_root()
    for root in allowed_roots:
        root_path = (repo_root / root).resolve()
        if path == root_path or _is_relative_to(path, root_path):
            return
    raise PermissionError(f"Write path not allowed: {path}")


def ensure_run_dir(run_id: str, outputs_dir: str, allowed_roots: list[str] | None = None) -> Path:
    outputs_path = Path(outputs_dir) / run_id
    roots = allowed_roots or ["outputs"]
    validate_write_path(outputs_path, roots)
    outputs_path.mkdir(parents=True, exist_ok=True)
    return outputs_path


def _retry_on_permission_error(operation: Callable[[], _T]) -> _T:
    for _ in range(_RETRY_ATTEMPTS - 1):
        try:
            return operation()
        except PermissionError:
            time.sleep(_RETRY_DELAY_SECONDS)
    return operation()


def _atomic_write_json(path: Path, data: dict) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(data, indent=2)
    _retry_on_permission_error(lambda: tmp_path.write_text(text, encoding="utf-8"))
    _retry_on_permission_error(lambda: tmp_path.replace(path))


def init_run(run_id: str, inputs: dict, outputs_dir: str, allowed_roots: list[str] | None = None) -> dict:
    roots = allowed_roots or ["outputs"]
    run_dir = ensure_run_dir(run_id, outputs_dir, allowed_roots)
    run_path = run_dir / "run.json"
    if run_path.exists():
        raise FileExistsError(f"Run already exists: {run_id}")
    now = utc_now_iso()
    data = {
        "run_id": run_id,
        "status": STATUS_CREATED,
        "created_at": now,
        "updated_at": now,
        "inputs": inputs,
        "commands": [],
        "test_results": None,
        "approvals": [],
        "loop_iters": 0,
        "telemetry": {
            "node_events": [],
            "node_stats": {},
        },
    }
    _atomic_write_json(run_path, data)
    from .telemetry import write_metrics_json

    write_metrics_json(run_id, outputs_dir, roots, run_data=data, run_report_text="")
    return data


def read_run(run_id: str, outputs_dir: str) -> dict:
    run_path = Path(outputs_dir) / run_id / "run.json"
    return json.loads(_retry_on_permission_error(lambda: run_path.read_text(encoding="utf-8")))


def write_run(run_id: str, outputs_dir: str, data: dict, allowed_roots: list[str] | None = None) -> None:
    run_path = Path(outputs_dir) / run_id / "run.json"
    roots = allowed_roots or ["outputs"]
    validate_write_path(run_path, roots)
    data["updated_at"] = utc_now_iso()
    _atomic_write_json(run_path, data)


def append_command(
    run_id: str,
    outputs_dir: str,
    cmd_result: dict,
    allowed_roots: list[str] | None = None,
) -> None:
    data = read_run(run_id, outputs_dir)
    commands = data.get("commands")
    if not isinstance(commands, list):
        commands = []
    commands.append(cmd_result)
    data["commands"] = commands
    write_run(run_id, outputs_dir, data, allowed_roots)


def append_scope_warning(
    run_id: str,
    outputs_dir: str,
    warning: dict[str, Any],
    allowed_roots: list[str] | None = None,
) -> None:
    data = read_run(run_id, outputs_dir)
    warnings = data.get("scope_warnings")
    if not isinstance(warnings, list):
        warnings = []
    warnings.append(warning)
    data["scope_warnings"] = warnings
    write_run(run_id, outputs_dir, data, allowed_roots)


def _normalize_status(value: str | RunStatus) -> RunStatus:
    try:
        return coerce_status(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid status: {value!r}") from exc


def transition_status(
    run_id: str,
    outputs_dir: str,
    next_status: str | RunStatus,
    allowed_roots: list[str] | None = None,
) -> dict:
    data = read_run(run_id, outputs_dir)
    current_raw = data.get("status")
    current = _normalize_status(current_raw)
    target = _normalize_status(next_status)
    if not is_valid_transition(current, target):
        raise ValueError(f"Invalid transition: {current.value} -> {target.value}")

    if current == RunStatus.TESTS_FAILED and target == RunStatus.PATCH_PROPOSED:
        loop_iters = data.get("loop_iters", 0)
        if not isinstance(loop_iters, int):
            try:
                loop_iters = int(loop_iters)
            except (TypeError, ValueError):
                loop_iters = 0
        data["loop_iters"] = loop_iters + 1

    data["status"] = target.value
    write_run(run_id, outputs_dir, data, allowed_roots)
    return data


def update_status(
    run_id: str,
    outputs_dir: str,
    status: str,
    allowed_roots: list[str] | None = None,
) -> None:
    transition_status(run_id, outputs_dir, status, allowed_roots)


def approve_gate(
    run_id: str,
    outputs_dir: str,
    gate: str,
    approver: str = "local",
    allowed_roots: list[str] | None = None,
) -> dict:
    if gate not in GATE_TRANSITIONS:
        valid = ", ".join(sorted(GATE_TRANSITIONS.keys()))
        raise ValueError(f"Invalid gate '{gate}'. Expected one of: {valid}")

    expected_status, next_status = GATE_TRANSITIONS[gate]
    data = read_run(run_id, outputs_dir)
    current_status = _normalize_status(data.get("status"))
    if current_status != expected_status:
        raise ValueError(
            f"Cannot approve gate '{gate}' from status '{current_status.value}'. "
            f"Expected status '{expected_status.value}'."
        )

    approvals = data.get("approvals")
    if not isinstance(approvals, list):
        approvals = []
    approvals.append(
        {
            "gate": gate,
            "approved_at": utc_now_iso(),
            "approver": approver,
        }
    )
    data["approvals"] = approvals
    data["status"] = next_status.value
    approvals_state = data.get("approvals_state")
    if not isinstance(approvals_state, dict):
        approvals_state = {}
    approvals_state["pending_gate"] = None
    data["approvals_state"] = approvals_state
    write_run(run_id, outputs_dir, data, allowed_roots)
    return data


def reject_gate(
    run_id: str,
    outputs_dir: str,
    gate: str,
    approver: str = "local",
    note: str | None = None,
    allowed_roots: list[str] | None = None,
) -> dict:
    if gate not in GATE_TRANSITIONS:
        valid = ", ".join(sorted(GATE_TRANSITIONS.keys()))
        raise ValueError(f"Invalid gate '{gate}'. Expected one of: {valid}")

    expected_status, _ = GATE_TRANSITIONS[gate]
    data = read_run(run_id, outputs_dir)
    current_status = _normalize_status(data.get("status"))
    if current_status != expected_status:
        raise ValueError(
            f"Cannot decide gate '{gate}' from status '{current_status.value}'. "
            f"Expected status '{expected_status.value}'."
        )

    approvals = data.get("approvals")
    if not isinstance(approvals, list):
        approvals = []
    approval_event = {
        "gate": gate,
        "approved": False,
        "approved_at": utc_now_iso(),
        "approver": approver,
    }
    if note:
        approval_event["note"] = note
    approvals.append(approval_event)

    data["approvals"] = approvals
    data["status"] = STATUS_FAILED
    data["failure_reason"] = f"Gate '{gate}' rejected"
    status_meta = data.get("status_meta")
    if not isinstance(status_meta, dict):
        status_meta = {}
    status_meta["ok"] = False
    status_meta["message"] = f"Rejected at gate '{gate}'."
    data["status_meta"] = status_meta
    approvals_state = data.get("approvals_state")
    if not isinstance(approvals_state, dict):
        approvals_state = {}
    approvals_state["pending_gate"] = None
    data["approvals_state"] = approvals_state
    write_run(run_id, outputs_dir, data, allowed_roots)
    return data
