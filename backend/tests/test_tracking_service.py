from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.exceptions import AppError
from app.database.base import Base
from app.models import Application, ApplicationAnswer, ApplicationLog, GeneratedDocument, Job, Resume, User
from app.models.application import ApplicationStatus as S
from app.schemas.tracking import ApplicationCreate
from app.services import tracking_service as ts
from app.utils.timeutil import utcnow


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def make_user(db, email="a@example.com"):
    user = User(email=email, password_hash="x", full_name="Test User")
    db.add(user)
    db.commit()
    return user


def make_job(db, n=1, **kw):
    values = dict(source="s", external_id=str(n), dedup_hash=f"h{n}", title=f"AI Engineer {n}", company=f"Company {n}",
                  location="Chennai", url=f"https://example.com/{n}", description="d")
    values.update(kw)
    job = Job(**values)
    db.add(job)
    db.commit()
    return job


def track(db, user, job, status="draft", applied_at=None):
    return ts.create_application(db, user, ApplicationCreate(job_id=job.id, status=status, applied_at=applied_at))


def events(db, application):
    return [(l.event, l.actor) for l in db.scalars(
        select(ApplicationLog).where(ApplicationLog.application_id == application.id).order_by(ApplicationLog.id))]


def days_ago(n):
    return utcnow() - timedelta(days=n)


# ---------- saved (shortlisted) jobs ----------
def test_saving_twice_updates_the_note_and_never_duplicates(db):
    user = make_user(db)
    job = make_job(db)
    saved, created = ts.save_job(db, user, job.id, "looks good")
    again, created_again = ts.save_job(db, user, job.id, "updated note")
    assert created and not created_again and saved.id == again.id
    page = ts.list_saved(db, user, 1, 20)
    assert page.total == 1 and page.items[0].note == "updated note" and page.items[0].application_status is None


def test_saved_list_shows_the_application_status_of_each_job(db):
    user = make_user(db)
    first, second = make_job(db, 1), make_job(db, 2)
    ts.save_job(db, user, first.id, None)
    ts.save_job(db, user, second.id, None)
    application = track(db, user, first)
    items = {i.job.id: i for i in ts.list_saved(db, user, 1, 20).items}
    assert items[first.id].application_id == application.id and items[first.id].application_status == "draft"
    assert items[second.id].application_id is None


def test_unsave_and_unknown_jobs(db):
    user = make_user(db)
    job = make_job(db)
    ts.save_job(db, user, job.id, None)
    ts.unsave_job(db, user, job.id)
    assert ts.list_saved(db, user, 1, 20).total == 0
    for call in (lambda: ts.unsave_job(db, user, job.id), lambda: ts.save_job(db, user, 999, None),
                 lambda: ts.get_saved(db, user, job.id)):
        with pytest.raises(AppError) as error:
            call()
        assert error.value.status_code == 404


def test_saved_jobs_are_private(db):
    owner, other = make_user(db), make_user(db, "b@example.com")
    job = make_job(db)
    ts.save_job(db, owner, job.id, "mine")
    assert ts.list_saved(db, other, 1, 20).total == 0
    with pytest.raises(AppError):
        ts.unsave_job(db, other, job.id)
    ts.save_job(db, other, job.id, "theirs")  # the same job can be saved by both users
    assert ts.get_saved(db, owner, job.id).note == "mine" and ts.get_saved(db, other, job.id).note == "theirs"


# ---------- recording applications ----------
def test_a_planned_application_starts_as_draft_with_a_log(db):
    user = make_user(db)
    job = make_job(db)
    application = track(db, user, job)
    assert application.status == S.draft and application.submitted_at is None
    assert events(db, application) == [("created", "user")]


def test_an_already_submitted_application_gets_matching_dates(db):
    user = make_user(db)
    job = make_job(db)
    when = days_ago(3)
    application = track(db, user, job, "submitted", when)
    assert application.status == S.submitted and application.submitted_at == application.approved_at == when
    assert [e for e, _ in events(db, application)] == ["created", "status_submitted"]


def test_dates_in_the_future_are_refused(db):
    user = make_user(db)
    job = make_job(db)
    with pytest.raises(AppError) as error:
        track(db, user, job, "submitted", utcnow() + timedelta(days=2))
    assert error.value.code == "date_in_future"
    assert db.scalar(select(Application.id)) is None


def test_duplicate_applications_are_blocked(db):
    user = make_user(db)
    job = make_job(db)
    track(db, user, job)
    with pytest.raises(AppError) as error:
        track(db, user, job)
    assert error.value.code == "application_exists" and "this job" in error.value.message
    # the same job listed by another source has the same title/company/city fingerprint
    twin = make_job(db, 2, source="other", dedup_hash=job.dedup_hash)
    with pytest.raises(AppError) as error:
        track(db, user, twin)
    assert "another source" in error.value.message
    assert db.query(Application).count() == 1


def test_the_database_itself_refuses_duplicate_records(db):
    user = make_user(db)
    job = make_job(db)
    db.add_all([Application(user_id=user.id, job_id=job.id), Application(user_id=user.id, job_id=job.id)])
    with pytest.raises(Exception):
        db.commit()
    db.rollback()


def test_two_users_can_track_the_same_job(db):
    first, second = make_user(db), make_user(db, "b@example.com")
    job = make_job(db)
    assert track(db, first, job).id != track(db, second, job).id


# ---------- status changes ----------
def test_full_lifecycle_to_offer_records_dates_and_logs(db):
    user = make_user(db)
    job = make_job(db)
    application = track(db, user, job)
    submitted = days_ago(10)
    application = ts.change_status(db, user, application.id, S.submitted, submitted, "applied on their site")
    assert application.approved_at == application.submitted_at == submitted and application.responded_at is None

    interview = days_ago(5)
    application = ts.change_status(db, user, application.id, S.interview, interview)
    offer = days_ago(1)
    application = ts.change_status(db, user, application.id, S.offer, offer, "verbal offer")
    assert application.status == S.offer
    assert application.responded_at == interview  # the FIRST reply is kept
    assert events(db, application) == [("created", "user"), ("status_submitted", "user"),
                                       ("status_interview", "user"), ("status_offer", "user")]
    assert ts.application_detail(db, user, application.id).allowed_next_statuses == ["rejected", "withdrawn"]


def test_rejection_after_interview_and_withdrawal_are_final(db):
    user = make_user(db)
    application = track(db, user, make_job(db), "submitted", days_ago(9))
    ts.change_status(db, user, application.id, S.interview, days_ago(4))
    ts.change_status(db, user, application.id, S.rejected, days_ago(1))
    withdrawn = track(db, user, make_job(db, 2), "submitted", days_ago(9))
    ts.change_status(db, user, withdrawn.id, S.withdrawn)
    for closed in (application, withdrawn):
        for target in (S.submitted, S.interview, S.offer, S.rejected, S.withdrawn):
            with pytest.raises(AppError) as error:
                ts.change_status(db, user, closed.id, target)
            assert error.value.code == "invalid_transition" and "closed" in error.value.message


@pytest.mark.parametrize("old", list(S))
@pytest.mark.parametrize("new", [S.submitted, S.interview, S.offer, S.rejected, S.withdrawn])
def test_each_status_change_is_allowed_or_refused_exactly_as_designed(db, old, new):
    from app.services import application_lifecycle as lc

    user = make_user(db)
    application = track(db, user, make_job(db))
    stamp = days_ago(20) if old in lc.SUBMITTED_STATES else None
    db.execute(update(Application).where(Application.id == application.id).values(
        status=old, approved_at=stamp, submitted_at=stamp))
    db.commit()
    before = len(events(db, application))
    if lc.can_transition(old, new):
        result = ts.change_status(db, user, application.id, new, days_ago(1))
        assert result.status == new and len(events(db, application)) == before + 1
    else:
        with pytest.raises(AppError) as error:
            ts.change_status(db, user, application.id, new)
        assert error.value.code == "invalid_transition"
        db.expire_all()
        assert db.get(Application, application.id).status == old and len(events(db, application)) == before


def test_reply_dates_must_make_sense(db):
    user = make_user(db)
    application = track(db, user, make_job(db), "submitted", days_ago(5))
    with pytest.raises(AppError) as error:
        ts.change_status(db, user, application.id, S.interview, days_ago(8))
    assert error.value.code == "date_before_submission"
    with pytest.raises(AppError) as error:
        ts.change_status(db, user, application.id, S.interview, utcnow() + timedelta(days=1))
    assert error.value.code == "date_in_future"
    from datetime import timezone
    aware = (utcnow() - timedelta(days=1)).replace(tzinfo=timezone.utc)
    assert ts.change_status(db, user, application.id, S.interview, aware).responded_at is not None


def test_a_parallel_change_is_detected_instead_of_overwritten(db, monkeypatch):
    user = make_user(db)
    application = track(db, user, make_job(db), "submitted", days_ago(5))
    real = ts._check_when

    def sneaky(*args, **kwargs):  # another request changes the status in between
        db.execute(update(Application).where(Application.id == application.id).values(status=S.rejected))
        return real(*args, **kwargs)

    monkeypatch.setattr(ts, "_check_when", sneaky)
    with pytest.raises(AppError) as error:
        ts.change_status(db, user, application.id, S.interview)
    assert error.value.code == "status_changed"


def test_notes_are_added_to_the_activity_log(db):
    user, other = make_user(db), make_user(db, "b@example.com")
    application = track(db, user, make_job(db))
    ts.add_note(db, user, application.id, "Recruiter is Priya")
    detail = ts.application_detail(db, user, application.id)
    assert [(l.event, l.actor, l.message) for l in detail.logs][-1] == ("note", "user", "Recruiter is Priya")
    with pytest.raises(AppError):
        ts.add_note(db, other, application.id, "not mine")


# ---------- history ----------
def test_history_filters_sorting_and_paging(db):
    user = make_user(db)
    jobs = [make_job(db, n, title=t, company=c) for n, (t, c) in
            enumerate([("AI Engineer", "Acme"), ("Python Developer", "Beta"), ("ML Engineer", "Acme Labs")], start=1)]
    apps = [track(db, user, jobs[0], "submitted", days_ago(9)), track(db, user, jobs[1]),
            track(db, user, jobs[2], "submitted", days_ago(8))]
    ts.change_status(db, user, apps[0].id, S.interview, days_ago(2))
    for app, hours in zip(apps, (0, 2, 1)):  # the database clock only has whole seconds: set them explicitly
        db.execute(update(Application).where(Application.id == app.id).values(updated_at=utcnow() - timedelta(hours=hours)))
    db.commit()

    everything = ts.list_applications(db, user, statuses=None, q=None, job_id=None, created_from=None,
                                      created_to=None, page=1, page_size=20)
    assert everything.total == 3 and [i.id for i in everything.items] == [apps[0].id, apps[2].id, apps[1].id]  # newest activity first
    only = lambda **kw: ts.list_applications(db, user, **{**dict(statuses=None, q=None, job_id=None, created_from=None,
                                                                  created_to=None, page=1, page_size=20), **kw})
    assert only(statuses=[S.submitted, S.draft]).total == 2
    assert only(statuses=[S.interview]).items[0].status == "interview"
    assert only(q="acme").total == 2 and only(q="python").total == 1 and only(q="100%").total == 0
    assert only(job_id=jobs[1].id).total == 1
    today = date.today()
    assert only(created_from=today, created_to=today).total == 3
    assert only(created_from=today + timedelta(days=1)).total == 0
    page = only(page=2, page_size=2)
    assert page.total == 3 and len(page.items) == 1


def test_detail_shows_documents_answers_logs_and_next_steps(db):
    user = make_user(db)
    job = make_job(db)
    resume = Resume(user_id=user.id, original_filename="r.pdf", storage_path="p", mime_type="m", size_bytes=1, sha256="s")
    db.add(resume)
    db.commit()
    resume_doc = GeneratedDocument(resume_id=resume.id, job_id=job.id, doc_type="resume", version=2, content="text")
    letter = GeneratedDocument(resume_id=resume.id, job_id=job.id, doc_type="cover_letter", version=1, content="text")
    db.add_all([resume_doc, letter])
    db.commit()
    application = track(db, user, job)
    application.tailored_resume_id, application.cover_letter_id = resume_doc.id, letter.id
    db.add(ApplicationAnswer(application_id=application.id, position=0, question="Why?", answer="Because."))
    db.commit()
    detail = ts.application_detail(db, user, application.id)
    assert {(d.doc_type, d.version) for d in detail.documents} == {("resume", 2), ("cover_letter", 1)}
    assert detail.answers[0].question == "Why?" and detail.has_tailored_resume and detail.has_cover_letter
    assert detail.allowed_next_statuses == ["submitted", "withdrawn"] and detail.workflow is None


# ---------- every record belongs to exactly one user ----------
def test_other_users_cannot_read_or_change_any_application(db):
    owner, other = make_user(db), make_user(db, "b@example.com")
    application = track(db, owner, make_job(db), "submitted", days_ago(3))
    calls = [lambda: ts.get_application(db, other, application.id),
             lambda: ts.application_detail(db, other, application.id),
             lambda: ts.change_status(db, other, application.id, S.interview),
             lambda: ts.add_note(db, other, application.id, "x")]
    for call in calls:
        with pytest.raises(AppError) as error:
            call()
        assert error.value.status_code == 404
    empty = ts.list_applications(db, other, statuses=None, q=None, job_id=None, created_from=None,
                                 created_to=None, page=1, page_size=20)
    assert empty.total == 0 and ts.pending_approvals(db, other) == []
    db.expire_all()
    assert db.get(Application, application.id).status == S.submitted