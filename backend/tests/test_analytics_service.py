from datetime import timedelta

import pytest
from sqlalchemy import update

from app.models import Application, GeneratedDocument, JobMatch, Resume, SavedJob, WorkflowRun
from app.models.application import ApplicationStatus as S
from app.services import analytics_service as an
from app.services import tracking_service as ts
from app.utils.timeutil import utcnow
from tests.test_tracking_service import days_ago, db, make_job, make_user, track  # noqa: F401


def build_search(db):
    """One user's job search with a known story (see the comments)."""
    user = make_user(db)
    resume = Resume(user_id=user.id, original_filename="r", storage_path="p", mime_type="m", size_bytes=1, sha256="s")
    db.add(resume)
    db.commit()
    jobs = [make_job(db, n, source="s1" if n <= 3 else "s2", company="Acme" if n in (1, 2) else f"Firm {n}")
            for n in range(1, 8)]
    apps = {}

    def add(n, score, status="submitted", applied=None):
        application = track(db, user, jobs[n - 1], status, applied)
        db.execute(update(Application).where(Application.id == application.id).values(resume_id=resume.id))
        db.add(JobMatch(resume_id=resume.id, job_id=jobs[n - 1].id, score=score))
        db.commit()
        apps[n] = application.id

    add(1, 80, applied=days_ago(30))          # interview after 10 days, then rejected
    ts.change_status(db, user, apps[1], S.interview, days_ago(20))
    ts.change_status(db, user, apps[1], S.rejected, days_ago(10))
    add(2, 40, applied=days_ago(14))          # no answer
    add(3, 90, applied=days_ago(7))           # offer after 5 days, never an interview
    ts.change_status(db, user, apps[3], S.offer, days_ago(2))
    add(4, 50, applied=days_ago(5))           # rejected after 2 days
    ts.change_status(db, user, apps[4], S.rejected, days_ago(3))
    add(5, 30, status="draft")                # only planned
    add(6, 60, applied=days_ago(3))           # withdrawn after applying
    ts.change_status(db, user, apps[6], S.withdrawn)
    ts.save_job(db, user, jobs[6].id, "later")
    ts.save_job(db, user, jobs[5].id, None)
    return user, resume, jobs, apps


def test_summary_counts_the_funnel_exactly(db):
    user, *_ = build_search(db)
    s = an.summary(db, user)
    assert s.by_status == {"draft": 1, "awaiting_approval": 0, "approved": 0, "submitted": 1, "failed": 0,
                           "interview": 0, "offer": 1, "rejected": 2, "withdrawn": 1}
    f = s.funnel
    assert (f.saved_jobs, f.total_applications, f.applied, f.responded) == (2, 6, 5, 3)
    assert (f.interviews, f.offers, f.rejections, f.withdrawn, f.pending_approval) == (1, 1, 2, 1, 0)


def test_rates_use_applied_applications_as_the_denominator(db):
    user, *_ = build_search(db)
    r = an.summary(db, user).rates
    assert (r.response_rate, r.interview_rate, r.offer_rate, r.rejection_rate) == (0.6, 0.2, 0.2, 0.4)


def test_interview_that_ended_in_rejection_still_counts_as_an_interview(db):
    user, *_ = build_search(db)
    assert an.summary(db, user).funnel.interviews == 1  # application 1 is 'rejected' today


def test_response_time_is_measured_from_submission_to_first_reply(db):
    user, *_ = build_search(db)
    t = an.summary(db, user).response_time
    assert t.responses_measured == 3 and t.average_days == 5.7 and t.median_days == 5.0


def test_match_scores_are_compared_with_outcomes(db):
    user, *_ = build_search(db)
    m = an.summary(db, user).match_scores
    assert m.scored_applications == 5 and m.average == 64.0  # the draft is not counted
    assert m.by_outcome == {"interview_or_offer": 90.0, "no_response": 40.0, "rejected": 65.0, "withdrawn": 60.0}


def test_summary_can_be_limited_to_recent_applications(db):
    user, _, _, apps = build_search(db)
    db.execute(update(Application).where(Application.id == apps[1]).values(created_at=days_ago(40)))
    db.commit()
    recent = an.summary(db, user, days=30)
    assert recent.funnel.total_applications == 5 and recent.funnel.applied == 4
    assert recent.funnel.interviews == 0  # the interview belonged to the older application


def test_activity_counts_workflows_and_documents(db):
    user, resume, jobs, _ = build_search(db)
    db.add_all([WorkflowRun(id=f"r{i}", user_id=user.id, status=s, state={}) for i, s in enumerate(["completed", "completed", "failed"])])
    db.add_all([GeneratedDocument(resume_id=resume.id, job_id=jobs[0].id, doc_type=t, version=v, content="x")
                for t, v in (("resume", 1), ("resume", 2), ("cover_letter", 1))])
    db.commit()
    s = an.summary(db, user)
    assert s.workflows == {"completed": 2, "failed": 1} and s.documents_generated == {"cover_letter": 1, "resume": 2}


def test_a_new_user_gets_zeros_and_empty_values_not_errors(db):
    user = make_user(db)
    s = an.summary(db, user)
    assert s.funnel.total_applications == 0 and s.rates.response_rate is None
    assert s.response_time.average_days is None and s.match_scores.average is None and s.match_scores.by_outcome == {}
    assert sum(p.applied for p in an.timeline(db, user, 4).points) == 0
    assert an.breakdown(db, user, "source").rows == [] and an.breakdown(db, user, "month").rows == []


def test_timeline_buckets_applications_and_replies_by_week(db):
    user, *_ = build_search(db)
    points = an.timeline(db, user, 6).points
    assert len(points) == 6 and [p.week_start for p in points] == sorted(p.week_start for p in points)
    assert all(p.week_start.weekday() == 0 for p in points)  # weeks start on Monday
    assert sum(p.applied for p in points) == 5 and sum(p.responses for p in points) == 3
    latest = an.timeline(db, user, 1).points
    assert len(latest) == 1 and latest[0].applied <= 5


def test_breakdowns_group_by_source_company_status_and_month(db):
    user, *_ = build_search(db)
    by = lambda d: {r.label: (r.applications, r.applied, r.responded) for r in an.breakdown(db, user, d).rows}
    assert by("source") == {"s1": (3, 3, 2), "s2": (3, 2, 1)}
    assert by("company")["Acme"] == (2, 2, 1)
    assert by("status")["rejected"] == (2, 2, 2) and by("status")["draft"] == (1, 0, 0)
    months = an.breakdown(db, user, "month").rows
    assert sum(r.applications for r in months) == 5 and all(len(r.label) == 7 for r in months)


def test_each_user_only_ever_sees_their_own_numbers(db):
    owner, *_ = build_search(db)
    other = make_user(db, "b@example.com")
    job = make_job(db, 99)
    ts.save_job(db, other, job.id, None)
    track(db, other, job, "submitted", days_ago(2))
    mine, theirs = an.summary(db, owner), an.summary(db, other)
    assert (mine.funnel.applied, mine.funnel.saved_jobs) == (5, 2)
    assert (theirs.funnel.applied, theirs.funnel.saved_jobs, theirs.funnel.total_applications) == (1, 1, 1)
    assert an.breakdown(db, other, "company").rows[0].label == job.company
    assert sum(p.applied for p in an.timeline(db, other, 4).points) == 1