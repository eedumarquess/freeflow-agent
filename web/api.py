from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from featureflow.artifacts import PATCH_FILENAME, create_run_artifacts
from featureflow.change_request import normalize_value, read_fields, replace_fields
from featureflow.config import (
    ConfigNotFoundError,
    RepoNotFoundError,
    get_allowed_write_roots,
    get_project_root,
    load_config,
    select_project,
)
from featureflow.contracts import validate_change_request_text
from featureflow.errors import CodedError
from featureflow.github_pr import PullRequestError, publish_pull_request
from featureflow.ids import generate_run_id
from featureflow.llm_settings import list_ollama_models, write_llm_settings
from featureflow.projects import (
    Project,
    discover_projects,
    find_project,
    prepare_project,
    project_status,
    start_point_for_new_run,
)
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
    validate_write_path,
    write_run,
)
from featureflow.telemetry import compute_metrics, write_metrics_json
from featureflow.workflow.engine import advance_until_pause_or_end
from featureflow.workflow.graph import NODE_NAMES, route_from_status
from web.jobs import JobRunner
from web.security import add_security


def _check_run_id(request: Request) -> None:
    """A run id is a folder name: on Windows a backslash or a drive would leave the runs folder."""
    run_id = request.path_params.get("run_id")
    if run_id is not None and (run_id in (".", "..") or any(char in run_id for char in "\\/:")):
        raise HTTPException(status_code=404, detail="Run not found")


async def _select_project(request: Request, project: str | None = None) -> None:
    """``?project=<id>`` chooses the repository of this request.

    ``async`` on purpose: what a sync dependency sets does not reach the endpoint.
    """
    select_project(None)  # nothing inherited from another request
    if project is None:
        return
    request.state.project = await run_in_threadpool(find_project, project)
    select_project(request.state.project.path)


def _required_project(request: Request) -> Project:
    project = getattr(request.state, "project", None)
    if project is None:
        raise CodedError("unknown_project", "The project query parameter is required", status=404)
    return project


app = FastAPI(dependencies=[Depends(_check_run_id), Depends(_select_project)])
add_security(app)
jobs = JobRunner()


@app.exception_handler(ConfigNotFoundError)
@app.exception_handler(RepoNotFoundError)
def _setup_error(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(CodedError)
def _coded_error(_request: Request, exc: CodedError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail, "code": exc.code, **exc.extras})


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


class ChangeRequestFields(BaseModel):
    objective: str
    scope: str
    out_of_scope: str
    definition_of_done: str
    risks: str


class AiChoiceRequest(BaseModel):
    provider: str
    model: str


class LlmSettingsRequest(AiChoiceRequest):
    enabled: bool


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


@app.get("/projects")
def list_projects() -> list[dict[str, Any]]:
    return [
        {"id": p.id, "name": p.name, "has_python": p.has_python, "configured": p.configured}
        for p in discover_projects()
    ]


@app.get("/projects/status")
def get_project_status(project: Project = Depends(_required_project)) -> dict[str, Any]:
    return project_status(project)


@app.post("/projects/init")
def init_project(payload: AiChoiceRequest, project: Project = Depends(_required_project)) -> dict[str, Any]:
    with jobs.hold(project.path):
        prepare_project(project, payload.provider, payload.model)
        return project_status(project)


@app.put("/projects/llm")
def set_project_llm(payload: LlmSettingsRequest, project: Project = Depends(_required_project)) -> dict[str, Any]:
    with jobs.hold(project.path):
        write_llm_settings(project.path, enabled=payload.enabled, provider=payload.provider, model=payload.model)
        return project_status(project)


@app.get("/ollama/models")
def get_ollama_models() -> dict[str, Any]:
    return list_ollama_models()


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


def _advance_in_background(run_id: str) -> Callable[[Callable[[str], None]], None]:
    def _work(on_node: Callable[[str], None]) -> None:
        advance_until_pause_or_end(run_id, on_node=on_node)

    return _work


def _new_run(run_id: str, inputs: dict[str, str], project: Project | None) -> Path:
    """Checks the blockers and writes the run and its artifacts; returns the runs folder."""
    # The blockers only apply to a run created for a project chosen in the request.
    start_point = start_point_for_new_run(project) if project else None
    runs_path, outputs_dir, allowed_roots = _runs_dir_from_config()
    try:
        run_data = init_run(run_id, inputs, outputs_dir, allowed_roots)
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if start_point:
        run_data["start_point"] = start_point
        write_run(run_id, outputs_dir, run_data, allowed_roots)
    create_run_artifacts(run_id, outputs_dir, allowed_roots)
    return runs_path


def _run_with_metrics(run_id: str, runs_dir: Path) -> dict[str, Any]:
    run_data = read_run(run_id, str(runs_dir))
    normalized = _normalize_run_payload(run_data)
    metrics = _metrics_for_run(run_id, run_data, runs_dir)
    normalized["metrics_summary"] = metrics.get("summary", {})
    return {"run": normalized}


@app.post("/runs")
def create_run(
    payload: CreateRunRequest, request: Request, response: Response, background: bool = False
) -> dict[str, Any]:
    """Start a new run (same as CLI: python -m cli.main run <story>)."""
    story = (payload.story or "").strip()
    if not story:
        raise HTTPException(status_code=422, detail="story is required and cannot be empty")

    inputs: dict[str, str] = {"story": story}
    if payload.mode:
        inputs["mode"] = payload.mode
    project = getattr(request.state, "project", None)
    run_id = generate_run_id()

    if background:
        response.status_code = 202
        return jobs.start(
            get_project_root(),
            run_id,
            lambda: _run_with_metrics(run_id, _new_run(run_id, inputs, project)),
            _advance_in_background(run_id),
        )

    with jobs.hold(get_project_root(), run_id):
        runs_dir = _new_run(run_id, inputs, project)
        advance_until_pause_or_end(run_id)
        return _run_with_metrics(run_id, runs_dir)


def _read_run_or_404(run_id: str, runs_dir: Path) -> dict[str, Any]:
    try:
        return read_run(run_id, str(runs_dir))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc


@app.get("/runs/{run_id}")
def get_run(run_id: str) -> dict:
    runs_dir = _runs_dir()
    try:
        return _normalize_run_payload(read_run(run_id, str(runs_dir)))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc


def _decide_gate(run_id: str, runs_dir: Path, payload: ApproveRequest) -> dict[str, Any]:
    """Records the decision on the pending gate and returns the run."""
    try:
        if payload.approved:
            return approve_gate(run_id, str(runs_dir), payload.gate, approver="web")
        return reject_gate(run_id, str(runs_dir), payload.gate, approver="web", note=payload.note)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found") from exc
    except ValueError as exc:
        message = str(exc)
        if "Cannot approve gate" in message or "Cannot decide gate" in message:
            raise HTTPException(status_code=409, detail=message) from exc
        raise HTTPException(status_code=422, detail=message) from exc


def _decision_payload(run_data: dict[str, Any], payload: ApproveRequest) -> dict[str, Any]:
    decision = "approved" if payload.approved else "rejected"
    return {"run": _normalize_run_payload(run_data), "note": payload.note, "decision": decision}


@app.post("/runs/{run_id}/approve")
def approve_run_gate(
    run_id: str, payload: ApproveRequest, response: Response, background: bool = False
) -> dict[str, Any]:
    # Rejecting has nothing left to run, so it never goes to the background.
    if background and payload.approved:

        def _approve() -> dict[str, Any]:
            # Loads the config first: an invalid one must fail before the gate is approved.
            runs_dir = _runs_dir_from_config()[0]
            return _decision_payload(_decide_gate(run_id, runs_dir, payload), payload)

        response.status_code = 202
        return jobs.start(get_project_root(), run_id, _approve, _advance_in_background(run_id))

    with jobs.hold(get_project_root(), run_id):
        runs_dir = _runs_dir()
        run_data = _decide_gate(run_id, runs_dir, payload)

        if payload.approved and payload.gate == GATE_FINAL:
            # The approval leaves the run FINALIZED, which /next refuses: FINALIZE has to run here.
            advance_until_pause_or_end(run_id)
            run_data = read_run(run_id, str(runs_dir))

        return _decision_payload(run_data, payload)


def _resumable_run(run_id: str, runs_dir: Path) -> dict[str, Any]:
    """The run, refusing the ones ``next`` cannot advance."""
    run_data = _read_run_or_404(run_id, runs_dir)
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
    return run_data


@app.post("/runs/{run_id}/next")
def run_next(run_id: str, response: Response, background: bool = False) -> dict[str, Any]:
    """Advance the run via the workflow graph until the next pause or terminal status."""
    if background:

        def _check() -> dict[str, Any]:
            runs_dir = _runs_dir_from_config()[0]
            return {"run": _normalize_run_payload(_resumable_run(run_id, runs_dir))}

        response.status_code = 202
        return jobs.start(get_project_root(), run_id, _check, _advance_in_background(run_id))

    with jobs.hold(get_project_root(), run_id):
        runs_dir = _runs_dir()
        _resumable_run(run_id, runs_dir)
        advance_until_pause_or_end(run_id)
        merged = read_run(run_id, str(runs_dir))
        return {"run": _normalize_run_payload(merged)}


@app.get("/runs/{run_id}/activity")
def get_run_activity(run_id: str) -> dict[str, Any]:
    """The step being run, from memory only: run.json may be in the middle of a write."""
    return jobs.activity(get_project_root(), run_id)


def _read_change_request(run_id: str, runs_dir: Path) -> tuple[Path, str]:
    path = runs_dir / run_id / "change-request.md"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    # "-sig": an editor's byte order mark would hide a section title on the first line.
    return path, path.read_text(encoding="utf-8-sig")


@app.get("/runs/{run_id}/change-request")
def get_change_request(run_id: str) -> dict[str, str]:
    runs_dir = _runs_dir()
    _read_run_or_404(run_id, runs_dir)
    return read_fields(_read_change_request(run_id, runs_dir)[1])


@app.put("/runs/{run_id}/change-request")
def put_change_request(run_id: str, payload: ChangeRequestFields) -> dict[str, str]:
    """Edit the plan before it is approved; nothing is written unless it keeps the contract."""
    with jobs.hold(get_project_root(), run_id):
        runs_path, outputs_dir, allowed_roots = _runs_dir_from_config()
        run_data = _read_run_or_404(run_id, runs_path)
        if run_data.get("status") != STATUS_WAITING_APPROVAL_PLAN:
            raise CodedError("wrong_status", "The plan can only be edited while it waits for approval")

        path, current = _read_change_request(run_id, runs_path)
        fields = {name: normalize_value(value) for name, value in payload.model_dump().items()}
        text = replace_fields(current, fields)
        _, problems = validate_change_request_text(text)
        saved = read_fields(text)
        problems += [
            f"The text of {name} has a line that reads as a title (starting with '#', or like 'Scope:')"
            for name in fields
            if saved[name] != fields[name]
        ]
        if problems:
            raise CodedError("invalid_change_request", "The plan is not valid", status=422, problems=problems)

        validate_write_path(path, allowed_roots)
        path.write_text(text, encoding="utf-8")
        plan = run_data.get("plan")
        run_data["plan"] = {**(plan if isinstance(plan, dict) else {}), "change_request_md": text}
        write_run(run_id, outputs_dir, run_data, allowed_roots)
        return saved


@app.post("/runs/{run_id}/pr")
def create_pull_request(run_id: str) -> dict[str, Any]:
    """Publish a FINALIZED run as a branch + GitHub PR (same as CLI: python -m cli.main pr)."""
    with jobs.hold(get_project_root(), run_id):
        runs_path, outputs_dir, allowed_roots = _runs_dir_from_config()
        _read_run_or_404(run_id, runs_path)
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
