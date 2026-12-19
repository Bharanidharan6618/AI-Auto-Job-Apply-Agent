"""Saved jobs, application history, status changes and activity logs.
Every query is filtered by the logged-in user's id."""
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.automation.previews import delete_preview
from app.core.exceptions import AppError
from app.models import (
    Application, ApplicationLog, GeneratedDocument, Job, SavedJob, User, WorkflowRun,
)
from app.models.application import ApplicationStatus as S
from app.schemas.job import JobSummary
from app.schemas.tracking import (
    ApplicationCreate, ApplicationDetail, ApplicationList, ApplicationSummary, DocumentRef,
    PendingApproval, SavedJobList, SavedJobOut, WorkflowInfo,
)
from app.services import application_lifecycle as lifecycle
from app.utils.timeutil import to_naive_utc, utcnow
from app.workflows.state import APPROVAL_TTL

CLOCK_TOLERANCE = timedelta(minutes=2)


# ---------------------------------------------------------------- saved jobs
def save_job(db: Session, user: User, job_id: int, note: str | None) -> tuple[SavedJob, bool]:
    """Idempotent: saving the same job twice updates the note instead of duplicating."""
    if db.get(Job, job_id) is None:
        raise AppError(404, "job_not_found", "Job not found.")
    for _ in range(2):
        saved = db.scalar(select(SavedJob).where(SavedJob.user_id == user.id, SavedJob.job_id == job_id))
        created = saved is None
        if created:
            saved = SavedJob(user_id=user.id, job_id=job_id)
            db.add(saved)
        saved.note = note
        try:
            db.commit()
            return saved, created
        except IntegrityError:  # a parallel request saved it first
            db.rollback()
    raise AppError(409, "save_conflict", "Please try again.")


def unsave_job(db: Session, user: User, job_id: int) -> None:
    saved = db.scalar(select(SavedJob).where(SavedJob.user_id == user.id, SavedJob.job_id == job_id))
    if saved is None:
        raise AppError(404, "saved_job_not_found", "This job is not in your saved jobs.")
    db.delete(saved)
    db.commit()


def _saved_out(saved: SavedJob, job: Job, application) -> SavedJobOut:
    return SavedJobOut(
        job=JobSummary.model_validate(job), note=saved.note, saved_at=saved.created_at,
        application_id=application.id if application else None,
        application_status=application.status.value if application else None,
    )


def get_saved(db: Session, user: User, job_id: int) -> SavedJobOut:
    row = db.execute(select(SavedJob, Job).join(Job, Job.id == SavedJob.job_id)
                     .where(SavedJob.user_id == user.id, SavedJob.job_id == job_id)).first()
    if row is None:
        raise AppError(404, "saved_job_not_found", "This job is not in your saved jobs.")
    application = db.scalar(select(Application).where(Application.user_id == user.id, Application.job_id == job_id))
    return _saved_out(row[0], row[1], application)


def list_saved(db: Session, user: User, page: int, page_size: int) -> SavedJobList:
    base = select(SavedJob, Job).join(Job, Job.id == SavedJob.job_id).where(SavedJob.user_id == user.id)
    total = db.scalar(select(func.count()).select_from(SavedJob).where(SavedJob.user_id == user.id))
    rows = db.execute(base.order_by(SavedJob.created_at.desc(), SavedJob.id.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()
    applications = {
        a.job_id: a for a in db.scalars(select(Application).where(
            Application.user_id == user.id, Application.job_id.in_([j.id for _, j in rows] or [0])))
    }
    return SavedJobList(total=total, page=page, page_size=page_size,
                        items=[_saved_out(s, j, applications.get(j.id)) for s, j in rows])


# ------------------------------------------------------------- applications
def get_application(db: Session, user: User, application_id: int) -> Application:
    application = db.scalar(
        select(Application).options(selectinload(Application.job), selectinload(Application.answers))
        .where(Application.id == application_id, Application.user_id == user.id))
    if application is None:
        raise AppError(404, "application_not_found", "Application not found.")
    return application


def _log(db: Session, application_id: int, event: str, message: str | None = None, actor: str = "user"):
    db.add(ApplicationLog(application_id=application_id, event=event, message=message, actor=actor))


def find_duplicate(db: Session, user: User, job: Job) -> Application | None:
    """The same job id, or the same job listed by another source (same title, company, city)."""
    return db.scalar(
        select(Application).join(Job, Job.id == Application.job_id)
        .where(Application.user_id == user.id, or_(Application.job_id == job.id, Job.dedup_hash == job.dedup_hash))
        .limit(1))


def _check_when(when: datetime | None, floor: datetime | None = None) -> datetime:
    now = utcnow()
    when = to_naive_utc(when) or now
    if when > now + CLOCK_TOLERANCE:
        raise AppError(422, "date_in_future", "That date is in the future.")
    if floor is not None and when < floor:
        raise AppError(422, "date_before_submission", "That date is before the application was submitted.")
    if when.year < 2000:
        raise AppError(422, "invalid_date", "That date is not valid.")
    return when


def create_application(db: Session, user: User, data: ApplicationCreate) -> Application:
    """Track an application you made outside the workflow (or plan to make)."""
    job = db.get(Job, data.job_id)
    if job is None:
        raise AppError(404, "job_not_found", "Job not found.")
    existing = find_duplicate(db, user, job)
    if existing is not None:
        same = existing.job_id == job.id
        raise AppError(409, "application_exists",
                       f"You already have application {existing.id} for "
                       + ("this job." if same else "the same job listed by another source."))
    application = Application(user_id=user.id, job_id=job.id, status=S.draft)
    if data.status == "submitted":
        when = _check_when(data.applied_at)
        application.status, application.approved_at, application.submitted_at = S.submitted, when, when
    db.add(application)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise AppError(409, "application_exists", "You already have an application for this job.")
    _log(db, application.id, "created", data.note or "Added to your tracker.")
    if application.status == S.submitted:
        _log(db, application.id, "status_submitted", "Added as already submitted.")
    db.commit()
    return get_application(db, user, application.id)


def _close_pending_runs(db: Session, user: User, job_id: int, reason: str) -> None:
    """A workflow still waiting for approval must not submit after the user decided otherwise."""
    runs = db.scalars(select(WorkflowRun).where(
        WorkflowRun.user_id == user.id, WorkflowRun.job_id == job_id, WorkflowRun.status == "awaiting_approval"))
    for run in runs:
        run.status = "expired"
        run.state = {**run.state, "status": "expired", "outcome": reason}
        delete_preview(run.id)


def change_status(db: Session, user: User, application_id: int, new: S,
                  occurred_at: datetime | None = None, note: str | None = None) -> Application:
    application = get_application(db, user, application_id)
    old = application.status
    if not lifecycle.can_transition(old, new):
        allowed = lifecycle.allowed_next(old)
        raise AppError(409, "invalid_transition",
                       f"An application that is '{old.value}' cannot become '{new.value}'. "
                       f"Allowed: {allowed or 'none (this application is closed)'}.")
    floor = application.submitted_at if old in lifecycle.SUBMITTED_STATES else None
    when = _check_when(occurred_at, floor)

    values: dict = {"status": new}
    if new == S.submitted:
        values.update(approved_at=when, submitted_at=when)  # your own action is the approval
    if new in lifecycle.REPLY_STATES and application.responded_at is None:
        values["responded_at"] = when
    # Only one request can move the application out of its current status
    moved = db.execute(update(Application).where(
        Application.id == application.id, Application.user_id == user.id, Application.status == old).values(**values))
    if moved.rowcount != 1:
        db.rollback()
        raise AppError(409, "status_changed", "The application was just changed. Reload it and try again.")
    _log(db, application.id, f"status_{new.value}", note or f"Status changed from {old.value} to {new.value}.")
    if new in (S.submitted, S.withdrawn):
        _close_pending_runs(db, user, application.job_id, f"{new.value}_by_user")
    db.commit()
    db.expire_all()
    return get_application(db, user, application_id)


def add_note(db: Session, user: User, application_id: int, note: str) -> ApplicationLog:
    application = get_application(db, user, application_id)
    entry = ApplicationLog(application_id=application.id, event="note", message=note, actor="user")
    db.add(entry)
    db.commit()
    return entry


def _summary(a: Application) -> ApplicationSummary:
    return ApplicationSummary(
        id=a.id, status=a.status.value, job=JobSummary.model_validate(a.job),
        created_at=a.created_at, updated_at=a.updated_at, approved_at=a.approved_at,
        submitted_at=a.submitted_at, responded_at=a.responded_at,
        has_tailored_resume=a.tailored_resume_id is not None, has_cover_letter=a.cover_letter_id is not None)


def list_applications(db: Session, user: User, *, statuses: list[S] | None, q: str | None,
                      job_id: int | None, created_from: date | None, created_to: date | None,
                      page: int, page_size: int) -> ApplicationList:
    stmt = select(Application).join(Job, Job.id == Application.job_id).where(Application.user_id == user.id)
    if statuses:
        stmt = stmt.where(Application.status.in_(statuses))
    if q:
        stmt = stmt.where(or_(Job.title.icontains(q, autoescape=True), Job.company.icontains(q, autoescape=True)))
    if job_id is not None:
        stmt = stmt.where(Application.job_id == job_id)
    if created_from:
        stmt = stmt.where(Application.created_at >= datetime.combine(created_from, time.min))
    if created_to:
        stmt = stmt.where(Application.created_at < datetime.combine(created_to + timedelta(days=1), time.min))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.options(selectinload(Application.job))
                      .order_by(Application.updated_at.desc(), Application.id.desc())
                      .offset((page - 1) * page_size).limit(page_size))
    return ApplicationList(total=total, page=page, page_size=page_size, items=[_summary(a) for a in rows])


def application_detail(db: Session, user: User, application_id: int) -> ApplicationDetail:
    a = get_application(db, user, application_id)
    doc_ids = [i for i in (a.tailored_resume_id, a.cover_letter_id) if i]
    documents = list(db.scalars(select(GeneratedDocument).where(GeneratedDocument.id.in_(doc_ids)))) if doc_ids else []
    logs = list(db.scalars(select(ApplicationLog).where(ApplicationLog.application_id == a.id)
                           .order_by(ApplicationLog.created_at, ApplicationLog.id).limit(500)))
    run = db.scalar(select(WorkflowRun).where(WorkflowRun.user_id == user.id, WorkflowRun.job_id == a.job_id)
                    .order_by(WorkflowRun.created_at.desc()).limit(1))
    workflow = None if run is None else WorkflowInfo(
        run_id=run.id, status=run.status, outcome=run.state.get("outcome"),
        current_step=run.current_step, updated_at=run.updated_at)
    return ApplicationDetail(
        **_summary(a).model_dump(), allowed_next_statuses=lifecycle.allowed_next(a.status),
        documents=[DocumentRef.model_validate(d) for d in documents],
        answers=[{"position": x.position, "question": x.question, "answer": x.answer} for x in a.answers],
        logs=logs, workflow=workflow)


def pending_approvals(db: Session, user: User, now: datetime | None = None) -> list[PendingApproval]:
    """Workflows that are waiting for YOUR decision."""
    now = now or utcnow()
    runs = db.scalars(select(WorkflowRun).where(
        WorkflowRun.user_id == user.id, WorkflowRun.status == "awaiting_approval")
        .order_by(WorkflowRun.created_at.desc()))
    result = []
    for run in runs:
        state = run.state
        application = db.get(Application, state.get("application_id"))
        job = db.get(Job, state.get("selected_job_id")) if state.get("selected_job_id") else None
        if application is None or application.user_id != user.id or job is None or not state.get("prepared_at"):
            continue
        prepared = datetime.fromisoformat(state["prepared_at"])
        expires = prepared + APPROVAL_TTL
        result.append(PendingApproval(
            application_id=application.id, workflow_run_id=run.id, job=JobSummary.model_validate(job),
            prepared_at=prepared, expires_at=expires, expired=now > expires,
            mode=(state.get("form_plan") or {}).get("mode", "dry_run")))
    return result