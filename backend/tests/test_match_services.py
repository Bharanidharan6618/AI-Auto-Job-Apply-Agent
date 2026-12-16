import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.exceptions import AppError
from app.database.base import Base
from app.models import CandidateProfile, Job, JobEmbedding, JobMatch, JobSkill, Resume, User
from app.services import job_service, match_service
from app.services.job_normalizer import normalize_posting
from app.tools.embeddings import LexicalEmbedder


@pytest.fixture()
def db(monkeypatch):
    embedder = LexicalEmbedder()
    monkeypatch.setattr(match_service, "get_embedder", lambda: embedder)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


JOBS = [
    ("1", "AI Engineer", "Acme", "Build NLP models with PyTorch.\nRequirements:\n- 3+ years of experience\n- Python, PyTorch, NLP\nNice to have:\n- Docker " * 2),
    ("2", "Python Developer", "Beta", "Backend web apps.\nRequirements:\n- Python, Django, PostgreSQL, AWS\n- 2 years of experience " * 2),
    ("3", "Junior AI Engineer", "Gamma", "Fresher friendly role.\nRequirements:\n- Python and NLP basics\nNice to have:\n- Git " * 2),
]
AI_RESUME = "Python developer focused on NLP and PyTorch. Built transformer models, FastAPI services and Docker images."
WEB_RESUME = "Backend engineer. Python, Django, PostgreSQL and AWS deployments for web applications."


def make_user(db, email, text, skills, years=2.0, roles=("AI Engineer", "Python Developer")):
    user = User(email=email, password_hash="x", full_name="Test User")
    db.add(user)
    db.flush()
    db.add(CandidateProfile(user_id=user.id, experience_years=years, preferred_roles=list(roles)))
    resume = Resume(user_id=user.id, original_filename="r.pdf", storage_path=f"{email}.pdf",
                    mime_type="application/pdf", size_bytes=1, sha256=email, extracted_text=text,
                    parsed_data={"skills": skills})
    db.add(resume)
    db.commit()
    return user, resume


def load_jobs(db):
    postings = [
        normalize_posting(source="t", external_id=i, title=t, company=c, location="Chennai",
                          description=d, url=f"https://example.com/{i}", posted_at="2026-12-01T00:00:00Z")
        for i, t, c, d in JOBS
    ]
    job_service.save_postings(db, postings)


def test_different_resumes_rank_different_jobs_first(db):
    load_jobs(db)
    ai_user, ai_resume = make_user(db, "ai@x.com", AI_RESUME, ["python", "pytorch", "nlp", "fastapi", "docker"])
    web_user, web_resume = make_user(db, "web@x.com", WEB_RESUME, ["python", "django", "postgresql", "aws"])

    ai = match_service.run_matching(db, ai_user, ai_resume.id, 10, 100, None).results
    web = match_service.run_matching(db, web_user, web_resume.id, 10, 100, None).results

    assert ai[0].job.title in ("AI Engineer", "Junior AI Engineer")
    assert web[0].job.title == "Python Developer"
    web_ai_job = next(r for r in web if r.job.title == "AI Engineer")
    assert {"pytorch", "nlp"} <= set(web_ai_job.missing_skills)
    assert "Missing:" in web_ai_job.explanation and "does not guarantee" in web_ai_job.explanation
    assert ai[0].score > next(r for r in ai if r.job.title == "Python Developer").score


def test_results_are_saved_and_rerun_updates_instead_of_duplicating(db):
    load_jobs(db)
    user, resume = make_user(db, "a@x.com", AI_RESUME, ["python", "nlp"])
    first = match_service.run_matching(db, user, resume.id, 10, 100, None)
    count = db.scalar(select(func.count()).select_from(JobMatch))
    assert count == len(first.results) == 3
    match_service.run_matching(db, user, resume.id, 10, 100, None)
    assert db.scalar(select(func.count()).select_from(JobMatch)) == count
    stored = match_service.list_matches(db, user, resume.id, None, 1, 20)
    assert stored.total == 3 and stored.items[0].score >= stored.items[-1].score
    assert match_service.list_matches(db, user, resume.id, 99.9, 1, 20).total == 0


def test_embeddings_and_job_skills_are_stored_once(db, monkeypatch):
    load_jobs(db)
    user, resume = make_user(db, "a@x.com", AI_RESUME, ["python"])
    match_service.run_matching(db, user, resume.id, 10, 100, None)
    assert db.scalar(select(func.count()).select_from(JobEmbedding)) == 3
    assert db.scalar(select(func.count()).select_from(JobSkill)) > 0

    embedder = match_service.get_embedder()
    calls = []
    original = embedder.embed_documents
    monkeypatch.setattr(embedder, "embed_documents", lambda docs: calls.append(len(docs)) or original(docs))
    match_service.run_matching(db, user, resume.id, 10, 100, None)
    assert calls == [1]  # only the resume; the 3 job vectors were reused


def test_changed_job_text_is_re_embedded(db):
    load_jobs(db)
    user, resume = make_user(db, "a@x.com", AI_RESUME, ["python"])
    match_service.run_matching(db, user, resume.id, 10, 100, None)
    job = db.scalars(select(Job)).first()
    old = db.get(JobEmbedding, (job.id, "lexical-hash-1024")).text_hash
    job.description += " Now also requires Kubernetes."
    db.commit()
    match_service.run_matching(db, user, resume.id, 10, 100, None)
    assert db.get(JobEmbedding, (job.id, "lexical-hash-1024")).text_hash != old


def test_other_users_cannot_use_my_resume(db):
    load_jobs(db)
    _, resume = make_user(db, "a@x.com", AI_RESUME, ["python"])
    intruder, _ = make_user(db, "b@x.com", WEB_RESUME, ["python"])
    for call in (
        lambda: match_service.run_matching(db, intruder, resume.id, 10, 100, None),
        lambda: match_service.list_matches(db, intruder, resume.id, None, 1, 20),
    ):
        with pytest.raises(AppError) as error:
            call()
        assert error.value.status_code == 404


def test_no_jobs_gives_a_helpful_error(db):
    user, resume = make_user(db, "a@x.com", AI_RESUME, ["python"])
    with pytest.raises(AppError) as error:
        match_service.run_matching(db, user, resume.id, 10, 100, None)
    assert error.value.code == "no_jobs"