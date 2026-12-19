"""Numbers about the user's job search. Every query is limited to one user.

Definitions (so the numbers can be checked by hand):
  applied    = applications with a submitted_at date (also those later withdrawn)
  responded  = applications with a responded_at date (the employer answered)
  interviews / offers / rejections = applications that EVER reached that status,
               counted from the activity log (so interview -> rejected still counts as an interview)
  rate       = count / applied, or None when nothing has been applied yet"""
import statistics
from datetime import date, datetime, timedelta

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationLog, GeneratedDocument, Job, JobMatch, Resume, SavedJob, User, WorkflowRun
from app.models.application import ApplicationStatus as S
from app.schemas.analytics import (
    AnalyticsSummary, Breakdown, BreakdownRow, Funnel, MatchScores, Rates, ResponseTime, Timeline, TimelinePoint,
)
from app.services import application_lifecycle as lifecycle
from app.utils.timeutil import utcnow


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def _clauses(user: User, days: int | None):
    clauses = [Application.user_id == user.id]
    if days:
        clauses.append(Application.created_at >= utcnow() - timedelta(days=days))
    return clauses


def _reached(db: Session, clauses, event: str) -> int:
    return db.scalar(
        select(func.count(func.distinct(ApplicationLog.application_id)))
        .select_from(ApplicationLog).join(Application, Application.id == ApplicationLog.application_id)
        .where(*clauses, ApplicationLog.event == event)) or 0


def _outcome(status: S) -> str:
    if status in (S.interview, S.offer):
        return "interview_or_offer"
    return {S.rejected: "rejected", S.submitted: "no_response", S.withdrawn: "withdrawn"}.get(status, "other")


def summary(db: Session, user: User, days: int | None = None) -> AnalyticsSummary:
    clauses = _clauses(user, days)
    by_status = {s.value: 0 for s in S}
    for status, count in db.execute(select(Application.status, func.count()).where(*clauses).group_by(Application.status)):
        by_status[status.value] = count
    total = sum(by_status.values())
    applied = db.scalar(select(func.count()).where(*clauses, Application.submitted_at.is_not(None))) or 0
    responded = db.scalar(select(func.count()).where(*clauses, Application.responded_at.is_not(None))) or 0
    interviews, offers, rejections = (_reached(db, clauses, f"status_{n}") for n in ("interview", "offer", "rejected"))

    saved_clauses = [SavedJob.user_id == user.id]
    if days:
        saved_clauses.append(SavedJob.created_at >= utcnow() - timedelta(days=days))
    funnel = Funnel(
        saved_jobs=db.scalar(select(func.count()).select_from(SavedJob).where(*saved_clauses)) or 0,
        total_applications=total, pending_approval=by_status[S.awaiting_approval.value], applied=applied,
        responded=responded, interviews=interviews, offers=offers, rejections=rejections,
        withdrawn=by_status[S.withdrawn.value])
    rates = Rates(response_rate=_rate(responded, applied), interview_rate=_rate(interviews, applied),
                  offer_rate=_rate(offers, applied), rejection_rate=_rate(rejections, applied))

    gaps = [(r - s).total_seconds() / 86400 for s, r in db.execute(
        select(Application.submitted_at, Application.responded_at)
        .where(*clauses, Application.submitted_at.is_not(None), Application.responded_at.is_not(None)))
        if r >= s]
    response_time = ResponseTime(
        responses_measured=len(gaps),
        average_days=round(statistics.mean(gaps), 1) if gaps else None,
        median_days=round(statistics.median(gaps), 1) if gaps else None)

    scored = db.execute(
        select(Application.status, JobMatch.score)
        .join(JobMatch, and_(JobMatch.resume_id == Application.resume_id, JobMatch.job_id == Application.job_id))
        .where(*clauses, Application.submitted_at.is_not(None))).all()
    groups: dict[str, list[float]] = {}
    for status, score in scored:
        groups.setdefault(_outcome(status), []).append(float(score))
    match_scores = MatchScores(
        scored_applications=len(scored),
        average=round(statistics.mean(float(s) for _, s in scored), 1) if scored else None,
        by_outcome={k: round(statistics.mean(v), 1) for k, v in sorted(groups.items())})

    run_clauses = [WorkflowRun.user_id == user.id] + ([WorkflowRun.created_at >= utcnow() - timedelta(days=days)] if days else [])
    workflows = dict(db.execute(select(WorkflowRun.status, func.count()).where(*run_clauses).group_by(WorkflowRun.status)).all())
    doc_clauses = [Resume.user_id == user.id] + ([GeneratedDocument.created_at >= utcnow() - timedelta(days=days)] if days else [])
    documents = dict(db.execute(
        select(GeneratedDocument.doc_type, func.count()).join(Resume, Resume.id == GeneratedDocument.resume_id)
        .where(*doc_clauses).group_by(GeneratedDocument.doc_type)).all())
    return AnalyticsSummary(period_days=days, by_status=by_status, funnel=funnel, rates=rates,
                            response_time=response_time, match_scores=match_scores,
                            workflows=workflows, documents_generated=documents)


def timeline(db: Session, user: User, weeks: int) -> Timeline:
    """Applications sent and replies received per week (weeks start on Monday)."""
    today = utcnow().date()
    first = today - timedelta(days=today.weekday()) - timedelta(weeks=weeks - 1)
    buckets = {first + timedelta(weeks=i): [0, 0] for i in range(weeks)}
    start = datetime.combine(first, datetime.min.time())
    rows = db.execute(select(Application.submitted_at, Application.responded_at).where(
        Application.user_id == user.id, Application.submitted_at.is_not(None)))
    for submitted, responded in rows:
        for index, moment in ((0, submitted), (1, responded)):
            if moment is not None and moment >= start:
                monday = moment.date() - timedelta(days=moment.weekday())
                if monday in buckets:
                    buckets[monday][index] += 1
    return Timeline(weeks=weeks, points=[TimelinePoint(week_start=k, applied=v[0], responses=v[1])
                                         for k, v in sorted(buckets.items())])


def breakdown(db: Session, user: User, dimension: str) -> Breakdown:
    applied_n = func.sum(case((Application.submitted_at.is_not(None), 1), else_=0))
    responded_n = func.sum(case((Application.responded_at.is_not(None), 1), else_=0))
    if dimension in ("source", "company"):
        column = Job.source if dimension == "source" else Job.company
        stmt = (select(column, func.count(), applied_n, responded_n)
                .select_from(Application).join(Job, Job.id == Application.job_id)
                .where(Application.user_id == user.id).group_by(column)
                .order_by(func.count().desc(), column).limit(10))
        rows = [BreakdownRow(label=str(label), applications=n, applied=int(a or 0), responded=int(r or 0))
                for label, n, a, r in db.execute(stmt)]
    elif dimension == "status":
        stmt = (select(Application.status, func.count(), applied_n, responded_n)
                .where(Application.user_id == user.id).group_by(Application.status))
        rows = [BreakdownRow(label=s.value, applications=n, applied=int(a or 0), responded=int(r or 0))
                for s, n, a, r in db.execute(stmt)]
        rows.sort(key=lambda r: (-r.applications, r.label))
    else:  # month: when applications were sent
        months: dict[str, list[int]] = {}
        for submitted, responded in db.execute(select(Application.submitted_at, Application.responded_at).where(
                Application.user_id == user.id, Application.submitted_at.is_not(None))):
            entry = months.setdefault(submitted.strftime("%Y-%m"), [0, 0])
            entry[0] += 1
            entry[1] += responded is not None
        rows = [BreakdownRow(label=k, applications=v[0], applied=v[0], responded=v[1]) for k, v in sorted(months.items())]
    return Breakdown(dimension=dimension, rows=rows)