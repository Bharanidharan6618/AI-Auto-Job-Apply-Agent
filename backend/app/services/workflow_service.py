import json
import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.agents.base import Deps, utcnow
from app.agents.browser_agent import get_browser_driver
from app.core.exceptions import AppError
from app.models import GeneratedDocument, Job, Resume, User, WorkflowRun
from app.schemas.workflow import StartRequest
from app.workflows.graph import build_graph
from app.workflows.state import APPROVAL_TTL
from app.automation.previews import preview_path

logger = logging.getLogger(__name__)

STALE_RUNNING = timedelta(minutes=30)
RECURSION_LIMIT = 60  # stops a routing bug from looping forever


def _deps(db: Session, user: User, deps: Deps | None) -> Deps:
    if deps is not None:
        return deps
    return Deps(db=db, user=user, driver=get_browser_driver())


def _checkpoint(db: Session, run: WorkflowRun, state: dict) -> None:
    """Save the full state after every step (this is the durable checkpoint)."""
    safe = json.loads(json.dumps(state, default=str))
    run.state = safe
    run.status = safe.get("status", "running")
    steps = safe.get("steps") or []
    run.current_step = steps[-1]["agent"] if steps else None
    run.resume_id = safe.get("resume_id") or run.resume_id
    run.job_id = safe.get("selected_job_id") or run.job_id
    db.commit()


def _execute(db: Session, run: WorkflowRun, state: dict, deps: Deps) -> WorkflowRun:
    graph = build_graph(deps)
    last = state
    try:
        for snapshot in graph.stream(state, config={"recursion_limit": RECURSION_LIMIT}, stream_mode="values"):
            last = snapshot
            _checkpoint(db, run, snapshot)
    except Exception as exc:  # a bug in the workflow itself
        logger.error("Workflow %s crashed (%s)", run.id, type(exc).__name__)
        db.rollback()
        failed = {**last, "status": "failed", "outcome": "workflow_error",
                  "error": {"agent": "workflow", "code": "workflow_error",
                            "message": "The workflow stopped unexpectedly."}}
        _checkpoint(db, run, failed)
    db.refresh(run)
    return run


def get_run(db: Session, user: User, run_id: str) -> WorkflowRun:
    run = db.scalar(select(WorkflowRun).where(WorkflowRun.id == run_id, WorkflowRun.user_id == user.id))
    if run is None:
        raise AppError(404, "workflow_not_found", "Workflow run not found.")
    return run


def list_runs(db: Session, user: User, page: int, page_size: int):
    stmt = select(WorkflowRun).where(WorkflowRun.user_id == user.id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(WorkflowRun.created_at.desc()).offset((page - 1) * page_size).limit(page_size))
    return total, list(rows)


def start_run(db: Session, user: User, request: StartRequest, deps: Deps | None = None) -> WorkflowRun:
    deps = _deps(db, user, deps)
    cutoff = deps.now() - STALE_RUNNING
    busy = db.scalar(select(WorkflowRun.id).where(
        WorkflowRun.user_id == user.id, WorkflowRun.status == "running", WorkflowRun.updated_at >= cutoff))
    if busy:
        raise AppError(409, "workflow_running", "A workflow is already running. Wait for it to finish.")

    params = request.model_dump()
    state = {
        "run_id": str(uuid.uuid4()), "user_id": user.id, "resume_id": params.pop("resume_id"),
        "params": params, "phase": "prepare", "status": "running", "outcome": None,
        "retries": {}, "completed": [], "steps": [],
    }
    run = WorkflowRun(id=state["run_id"], user_id=user.id, resume_id=state["resume_id"],
                      status="running", state=state)
    db.add(run)
    db.commit()
    return _execute(db, run, state, deps)


def _claim(db: Session, run: WorkflowRun, expected: str) -> None:
    """Atomically move a run to 'running'. Two requests can never both win,
    which is what stops a double approval from submitting twice."""
    result = db.execute(update(WorkflowRun).where(
        WorkflowRun.id == run.id, WorkflowRun.status == expected).values(status="running"))
    db.commit()
    if result.rowcount != 1:
        raise AppError(409, "workflow_busy", "This workflow was just changed by another request.")
    db.refresh(run)


def approve_run(db: Session, user: User, run_id: str, decision: str, plan_hash: str,
                deps: Deps | None = None) -> WorkflowRun:
    deps = _deps(db, user, deps)
    run = get_run(db, user, run_id)
    state = dict(run.state)
    if run.status != "awaiting_approval" or not state.get("form_plan"):
        raise AppError(409, "not_awaiting_approval", "This workflow is not waiting for your approval.")
    if plan_hash != state.get("plan_hash"):
        raise AppError(409, "plan_hash_mismatch",
                       "The plan does not match. Read the latest preview and copy its plan_hash.")
    _claim(db, run, "awaiting_approval")
    state.update({
        "phase": "submit", "status": "running", "outcome": None, "last_result": None,
        "approval_check": None, "error": None,
        "approval": {"decision": decision, "user_id": user.id, "plan_hash": plan_hash,
                     "at": deps.stamp()},
    })
    return _execute(db, run, state, deps)


def retry_run(db: Session, user: User, run_id: str, deps: Deps | None = None) -> WorkflowRun:
    """Continue a failed preparation from the step that failed (earlier steps are not repeated)."""
    deps = _deps(db, user, deps)
    run = get_run(db, user, run_id)
    state = dict(run.state)
    if run.status != "failed" or state.get("phase") != "prepare":
        raise AppError(409, "not_retryable", "Only a failed preparation can be retried.")
    _claim(db, run, "failed")
    state.update({"status": "running", "outcome": None, "last_result": None, "retries": {},
                  "error": None, "result": None})
    return _execute(db, run, state, deps)


def preview(db: Session, user: User, run_id: str) -> dict:
    run = get_run(db, user, run_id)
    state = run.state
    plan = state.get("form_plan")
    if run.status != "awaiting_approval" or not plan:
        raise AppError(409, "no_preview", "There is nothing to approve in this workflow.")
    job = db.get(Job, state["selected_job_id"])
    documents = {}
    for kind, info in plan["documents"].items():
        doc = db.scalar(select(GeneratedDocument).join(Resume, Resume.id == GeneratedDocument.resume_id)
                        .where(GeneratedDocument.id == info["id"], Resume.user_id == user.id))
        if doc:
            documents[kind] = {"id": doc.id, "version": doc.version, "content": doc.content}
    expires = datetime.fromisoformat(state["prepared_at"]) + APPROVAL_TTL
    return {
        "run_id": run.id, "status": run.status, "plan_hash": state["plan_hash"],
        "expires_at": expires.isoformat(timespec="seconds"),
        "job": {"id": job.id, "title": job.title, "company": job.company, "location": job.location},
        "apply_url": plan["apply_url"],
        "automation": {"driver": plan["driver"], "supported": plan["automation_supported"]},
        "fields": plan["fields"], "documents": documents, "notes": plan.get("notes", []),
        "mode": plan.get("mode", "dry_run"), "fill_plan": plan.get("fill_plan"),
        "has_screenshot": bool(state.get("preview_image")),
    }

def screenshot_file(db: Session, user: User, run_id: str):
    """Path of the preview screenshot, only for the owner and only while awaiting approval."""
    run = get_run(db, user, run_id)
    if run.status != "awaiting_approval" or not run.state.get("preview_image"):
        raise AppError(404, "no_screenshot", "There is no preview screenshot for this workflow.")
    path = preview_path(run.id)
    if not path.is_file():
        raise AppError(404, "no_screenshot", "The preview screenshot is no longer available.")
    return path