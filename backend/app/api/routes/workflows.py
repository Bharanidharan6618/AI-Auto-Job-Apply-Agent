from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User, WorkflowRun
from app.schemas.workflow import (
    ApproveRequest, PreviewResponse, RunDetail, RunList, RunSummary, StartRequest,
)
from app.services import workflow_service as service

router = APIRouter(prefix="/workflows", tags=["Multi-Agent Workflow"])


def _detail(run: WorkflowRun) -> RunDetail:
    s = run.state
    return RunDetail(
        id=run.id, status=run.status, outcome=s.get("outcome"), current_step=run.current_step,
        resume_id=run.resume_id, job_id=run.job_id, created_at=run.created_at, updated_at=run.updated_at,
        steps=s.get("steps", []), matches=s.get("matches", []), selection=s.get("selection"),
        documents=s.get("documents", {}), application_id=s.get("application_id"),
        plan_hash=s.get("plan_hash"), submission=s.get("submission"), error=s.get("error"),
        manual_apply=(s.get("form_plan") or {}).get("manual"),
    )


# Plain "def" routes: a run can take a while, so FastAPI runs it in a worker thread
@router.post("/start", response_model=RunDetail, status_code=201)
def start(data: StartRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _detail(service.start_run(db, user, data))


@router.get("", response_model=RunList)
def list_runs(page: int = Query(1, ge=1, le=1000), page_size: int = Query(20, ge=1, le=50),
              user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    total, rows = service.list_runs(db, user, page, page_size)
    return RunList(total=total, items=[RunSummary(
        id=r.id, status=r.status, outcome=r.state.get("outcome"), current_step=r.current_step,
        resume_id=r.resume_id, job_id=r.job_id, created_at=r.created_at, updated_at=r.updated_at) for r in rows])


@router.get("/{run_id}", response_model=RunDetail)
def read_run(run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _detail(service.get_run(db, user, run_id))


@router.get("/{run_id}/preview", response_model=PreviewResponse)
def read_preview(run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.preview(db, user, run_id)


@router.get("/{run_id}/screenshot")
def read_screenshot(run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    path = service.screenshot_file(db, user, run_id)
    return FileResponse(path, media_type="image/png",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

@router.post("/{run_id}/approve", response_model=RunDetail)
def approve(run_id: str, data: ApproveRequest, user: User = Depends(get_current_user),
            db: Session = Depends(get_db)):
    return _detail(service.approve_run(db, user, run_id, data.decision, data.plan_hash))


@router.post("/{run_id}/retry", response_model=RunDetail)
def retry(run_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return _detail(service.retry_run(db, user, run_id))