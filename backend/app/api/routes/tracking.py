from datetime import date

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User
from app.models.application import ApplicationStatus
from app.schemas.tracking import (
    ApplicationCreate, ApplicationDetail, ApplicationList, LogOut, MarkSubmitted, NoteIn,
    PendingApproval, SavedJobIn, SavedJobList, SavedJobOut, StatusChange,
)
from app.services import tracking_service as service

saved_router = APIRouter(prefix="/saved-jobs", tags=["Saved Jobs"])
router = APIRouter(prefix="/applications", tags=["Application Tracking"])


# ---------- saved (shortlisted) jobs ----------
@saved_router.put("/{job_id}", response_model=SavedJobOut)
def save_job(job_id: int, data: SavedJobIn, response: Response,
             user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Save a job, or update its note. Saving twice never creates a duplicate."""
    _, created = service.save_job(db, user, job_id, data.note)
    response.status_code = 201 if created else 200
    return service.get_saved(db, user, job_id)


@saved_router.get("", response_model=SavedJobList)
def list_saved(page: int = Query(1, ge=1, le=1000), page_size: int = Query(20, ge=1, le=50),
               user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.list_saved(db, user, page, page_size)


@saved_router.delete("/{job_id}", status_code=204)
def unsave_job(job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    service.unsave_job(db, user, job_id)


# ---------- applications ----------
@router.get("/pending-approvals", response_model=list[PendingApproval])
def pending_approvals(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Applications that are prepared and waiting for your approval."""
    return service.pending_approvals(db, user)


@router.post("", response_model=ApplicationDetail, status_code=201)
def create_application(data: ApplicationCreate, user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Track an application you made yourself (or plan to make)."""
    application = service.create_application(db, user, data)
    return service.application_detail(db, user, application.id)


@router.get("", response_model=ApplicationList)
def list_applications(
    status: list[ApplicationStatus] | None = Query(None, description="Repeat to filter by several"),
    q: str | None = Query(None, max_length=100, description="Job title or company"),
    job_id: int | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
    page: int = Query(1, ge=1, le=1000),
    page_size: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    return service.list_applications(db, user, statuses=status, q=q, job_id=job_id, created_from=created_from,
                                     created_to=created_to, page=page, page_size=page_size)


@router.get("/{application_id}", response_model=ApplicationDetail)
def read_application(application_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.application_detail(db, user, application_id)


@router.post("/{application_id}/mark-submitted", response_model=ApplicationDetail)
def mark_submitted(application_id: int, data: MarkSubmitted, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """Record that YOU applied yourself (for example on the employer's site)."""
    service.change_status(db, user, application_id, ApplicationStatus.submitted, data.applied_at, data.note)
    return service.application_detail(db, user, application_id)


@router.post("/{application_id}/status", response_model=ApplicationDetail)
def change_status(application_id: int, data: StatusChange, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """Record an interview, offer, rejection or withdrawal."""
    service.change_status(db, user, application_id, ApplicationStatus(data.status), data.occurred_at, data.note)
    return service.application_detail(db, user, application_id)


@router.post("/{application_id}/notes", response_model=LogOut, status_code=201)
def add_note(application_id: int, data: NoteIn, user: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    return service.add_note(db, user, application_id, data.note)