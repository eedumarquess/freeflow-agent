from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from featureflow.artifacts import PATCH_FILENAME, create_run_artifacts
from featureflow.config import (
    ConfigNotFoundError,
    RepoNotFoundError,
    get_allowed_write_roots,
    get_project_root,
    load_config,
)
from featureflow.github_pr import PullRequestError, publish_pull_request
from featureflow.ids import generate_run_id
from featureflow.storage import (
    GATE_FINAL,
    STATUS_APPROVED_PATCH,
    STATUS_APPROVED_PLAN,
    STATUS_FAILED,
    STATUS_FINALIZED,
    STATUS_WAITING_APPROVAL_FINAL,
    STATUS_WAITING_APPROVAL_PATCH,
    STATUS_WAITING_APPROVAL_PLAN,
    approve_gate,
    init_run,
    read_run,
    reject_gate,
)
from featureflow.telemetry import compute_metrics, write_metrics_json
from featureflow.workflow.engine import advance_until_pause_or_end
from featureflow.workflow.graph import NODE_NAMES, route_from_status
from web.security import add_security

app = FastAPI()
add_security(app)

@app.exception_handler(ConfigNotFoundError)
@app.exception_handler(RepoNotFoundError)
def _setup_error(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


ALLOWED_ARTIFACTS = {
    "change-request.md",
    "test-plan.md",
    "run-report.md",
    "risk-report.md",
    "pr-comment.md",
    PATCH_FILENAME,
}


class ApproveRequest(BaseModel):
    gate: Literal["plan", "patch", "final"]
    approved: bool
    note: str | None = None


class CreateRunRequest(BaseModel):
    story: str
    mode: Literal["cheap", "standard", "premium"] | None = None


def _runs_dir() -> Path:
    """Runs folder of the repository being worked on (FEATUREFLOW_REPO is read on each call)."""
    root = get_project_root()
    try:
        return root / load_config()["runs"]["outputs_dir"]
    except Exception:  # reading runs must not depend on a valid config
        return root / "outputs" / "runs"


def _runs_dir_from_config() -> tuple[Path, str, list[str]]:
    """Returns (runs_path, outputs_dir_str, allowed_roots) from config (same as CLI)."""
    cfg = load_config()
    root = get_project_root()
    outputs_dir = str(root / cfg["runs"]["outputs_dir"])
    allowed_roots = get_allowed_write_roots(cfg)
    return Path(outputs_dir), outputs_dir, allowed_roots


def _normalize_run_payload(data: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(data)
    context = normalized.get("context")
    if not isinstance(context, dict):
        context = {}
    context.setdefault("current_diff", "")
    normalized["context"] = context

    edits = normalized.get("edits")
    if not isinstance(edits, dict):
        edits = {}
    edits.setdefault("patch_text", "")
    edits.setdefault("patch_note", "")
    edits.setdefault("applied_diff", "")
    normalized["edits"] = edits

    approvals_state = normalized.get("approvals_state")
    if not isinstance(approvals_state, dict):
        approvals_state = {}
    approvals_state.setdefault("pending_gate", None)
    # Normalize inconsistent state: if status already passed this gate, clear pending_gate
    status = str(normalized.get("status", ""))
    pg = approvals_state.get("pending_gate")
    if pg == "plan" and status == STATUS_APPROVED_PLAN:
        approvals_state["pending_gate"] = None
    elif pg == "patch" and status == STATUS_APPROVED_PATCH:
        approvals_state["pending_gate"] = None
    elif pg == "final" and status == STATUS_FINALIZED:
        approvals_state["pending_gate"] = None
    normalized["approvals_state"] = approvals_state

    status_meta = normalized.get("status_meta")
    if not isinstance(status_meta, dict):
        status_meta = {}
    status_meta.setdefault("last_node", None)
    normalized["status_meta"] = status_meta

    metrics_summary = normalized.get("metrics_summary")
    if not isinstance(metrics_summary, dict):
        metrics_summary = {}
    normalized["metrics_summary"] = metrics_summary
    return normalized


def _graph_node_statuses(run_data: dict[str, Any]) -> list[dict[str, str]]:
    order = list(NODE_NAMES)
    status = str(run_data.get("status", ""))
    last_node = None
    status_meta = run_data.get("status_meta")
    if isinstance(status_meta, dict):
        raw_last_node = status_meta.get("last_node")
        if isinstance(raw_last_node, str) and raw_last_node in order:
            last_node = raw_last_node

    route = route_from_status({"status": status})
    current_node = route if route in order else None
    if status == "FINALIZED":
        current_node = "FINALIZE"
    if status == STATUS_FAILED and last_node:
        current_node = last_node

    current_idx = order.index(current_node) if current_node in order else None
    out: list[dict[str, str]] = []
    for idx, node in enumerate(order):
        node_status = "pending"
        if current_idx is not None:
            if idx < current_idx:
                node_status = "done"
            elif idx == current_idx:
                node_status = "current"
            else:
                node_status = "pending"
        if status == STATUS_FAILED and current_idx is not None and idx > current_idx:
            node_status = "blocked"
        if status == STATUS_FAILED and current_idx is None:
            node_status = "blocked"
        out.append({"id": node, "status": node_status})
    return out


def _run_report_text(runs_dir: Path, run_id: str) -> str:
    report_path = runs_dir / run_id / "run-report.md"
    if not report_path.exists():
        return ""
    try:
        return report_path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _allowed_roots_for_runs_dir(runs_dir: Path) -> list[str]:
    if len(runs_dir.parents) > 1:
        return [str(runs_dir.parents[1])]
    return [str(runs_dir.parent)]


def _metrics_for_run(run_id: str, run_data: dict[str, Any], runs_dir: Path) -> dict[str, Any]:
    report_text = _run_report_text(runs_dir, run_id)
    metrics = compute_metrics(run_data, report_text)
    try:
        write_metrics_json(
            run_id=run_id,
            outputs_dir=str(runs_dir),
            allowed_roots=_allowed_roots_for_runs_dir(runs_dir),
            run_data=run_data,
            run_report_text=report_text,
        )
    except Exception:
        # API responses should not fail when metrics export is temporarily unavailable.
        pass
    return metrics


@app.get("/runs")
def list_runs() -> list[dict]:
    runs_dir = _runs_dir()
    if not runs_dir.exists():
        return []

    items: list[dict] = []
    for run_dir in runs_dir.iterdir():
        if not run_dir.is_dir():
            continue
        run_file = run_dir / "run.json"
        if not run_file.exists():
            continue
        try:
            run_data = read_run(run_dir.name, str(runs_dir))
            normalized = _normalize_run_payload(run_data)
            metrics = _metrics_for_run(run_dir.name, run_data, runs_dir)
            normalized["metrics_summary"] = metrics.get("summary", {})
            items.append(normalized)
        except Exception:
            continue
    return items


@app.post("/runs")
def create_run(payload: CreateRunRequest) -> dict[str, Any]:
    """Start a new run (same as CLI: python -m cli.main run <story>)."""
    story = (payload.story or "").strip()
    if not story:
        raise HTTPException(status_code=422, detail="story is required and cannot be empty")

    runs_path, outputs_dir, allowed_roots = _runs_dir_from_config()
    run_id = generate_run_id()

    inputs: dict[str, str] = {"story": story}
    if payload.mode:
        inputs["mode"] = payload.mode
    try:
        init_run(run_id, inputs, outputs_dir, allowed_roots)
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    create_run_artifacts(run_id, outputs_dir, allowed_roots)
    advance_until_pause_or_end(run_id)

    run_data = read_run(run_id, outputs_dir)
    normalized = _normalize_run_payload(run_data)
    metrics = _metrics_for_run(run_id, run_data, runs_path)
    normalized["metrics_summary"] = metrics.get("summary", {})
    return {"run": normalized}


@app.get("/runs/{run_id}")
def get_run(run_id: str) -> dict:
    runs_dir = _runs_dir()
    try:
        return _normalize_run_payload(read_run(run_id, str(runs_dir)))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc


@app.post("/runs/{run_id}/approve")
def approve_run_gate(run_id: str, payload: ApproveRequest) -> dict[str, Any]:
    runs_dir = _runs_dir()
    try:
        read_run(run_id, str(runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc

    try:
        if payload.approved:
            run_data = approve_gate(run_id, str(runs_dir), payload.gate, approver="web")
            decision = "approved"
        else:
            run_data = reject_gate(
                run_id,
                str(runs_dir),
                payload.gate,
                approver="web",
                note=payload.note,
            )
            decision = "rejected"
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc
    except ValueError as exc:
        message = str(exc)
        if "Cannot approve gate" in message or "Cannot decide gate" in message:
            raise HTTPException(status_code=409, detail=message) from exc
        raise HTTPException(status_code=422, detail=message) from exc

    if payload.approved and payload.gate == GATE_FINAL:
        # The approval leaves the run FINALIZED, which /next refuses: FINALIZE has to run here.
        advance_until_pause_or_end(run_id)
        run_data = read_run(run_id, str(runs_dir))

    return {"run": _normalize_run_payload(run_data), "note": payload.note, "decision": decision}


@app.post("/runs/{run_id}/next")
def run_next(run_id: str) -> dict[str, Any]:
    """Advance the run via the workflow graph until the next pause or terminal status."""
    runs_dir = _runs_dir()
    try:
        run_data = read_run(run_id, str(runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc

    status = str(run_data.get("status", ""))
    if status in (
        STATUS_WAITING_APPROVAL_PLAN,
        STATUS_WAITING_APPROVAL_PATCH,
        STATUS_WAITING_APPROVAL_FINAL,
    ):
        raise HTTPException(
            status_code=409,
            detail="Approve the pending gate first.",
        ) from None
    if status in (STATUS_FAILED, STATUS_FINALIZED):
        raise HTTPException(
            status_code=409,
            detail="No next step (run is failed or finalized).",
        ) from None

    advance_until_pause_or_end(run_id)
    merged = read_run(run_id, str(runs_dir))
    return {"run": _normalize_run_payload(merged)}


@app.post("/runs/{run_id}/pr")
def create_pull_request(run_id: str) -> dict[str, Any]:
    """Publish a FINALIZED run as a branch + GitHub PR (same as CLI: python -m cli.main pr)."""
    runs_path, outputs_dir, allowed_roots = _runs_dir_from_config()
    try:
        read_run(run_id, outputs_dir)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc
    try:
        pr = publish_pull_request(run_id, load_config(), get_project_root(), outputs_dir, allowed_roots)
    except PullRequestError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"pr": pr, "run": _normalize_run_payload(read_run(run_id, outputs_dir))}


@app.get("/runs/{run_id}/graph")
def get_run_graph(run_id: str) -> dict[str, Any]:
    runs_dir = _runs_dir()
    try:
        run_data = read_run(run_id, str(runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc
    return {
        "run_id": run_id,
        "status": str(run_data.get("status", "")),
        "nodes": _graph_node_statuses(run_data),
    }


@app.get("/runs/{run_id}/metrics")
def get_run_metrics(run_id: str) -> dict[str, Any]:
    runs_dir = _runs_dir()
    try:
        run_data = read_run(run_id, str(runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc
    return _metrics_for_run(run_id, run_data, runs_dir)


@app.get("/runs/{run_id}/artifacts/{name}")
def get_run_artifact(run_id: str, name: str) -> FileResponse:
    runs_dir = _runs_dir()
    try:
        read_run(run_id, str(runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc

    if name not in ALLOWED_ARTIFACTS:
        raise HTTPException(status_code=404, detail="Artifact not found")

    artifact_path = runs_dir / run_id / name
    if not artifact_path.exists() or not artifact_path.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")

    media_type = "text/plain" if name.endswith(".diff") else "text/markdown"
    return FileResponse(path=artifact_path, filename=name, media_type=media_type)
