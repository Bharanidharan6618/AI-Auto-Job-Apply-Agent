import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.exceptions import AppError
from app.database.base import Base
from app.models import CandidateProfile, GeneratedDocument, Job, Resume, Skill, User
from app.services import document_service as service
from app.tools.llm_client import LLMClient, MockLLMClient


class FakeLLM(LLMClient):
    """Plays back scripted replies (or raises scripted errors)."""

    name = "fake"

    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def generate_json(self, system, prompt, schema):
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)


@pytest.fixture()
def db(monkeypatch):
    monkeypatch.setattr(service.settings, "gemini_tier", "paid", raising=False)  # no consent needed
    monkeypatch.setattr(service.settings, "gemini_backend", "gemini", raising=False)
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


EXPERIENCE = [
    {"title": "Python Intern", "company": "Acme Technologies", "start_date": "2023-01-01",
     "end_date": "2023-06-30", "description": "Built REST APIs with FastAPI and MySQL for 3 internal tools."},
    {"title": "Volunteer", "company": "Open Club", "start_date": "2022-01-01", "end_date": None, "description": None},
]
EDUCATION = [{"degree": "B.E.", "institution": "Anna University", "field_of_study": "Computer Science",
              "start_year": 2019, "end_year": 2023}]


def make_user(db, email="asha@example.com", skills=("python", "fastapi", "mysql"), experience=EXPERIENCE,
              education=EDUCATION, with_profile=True):
    user = User(email=email, password_hash="x", full_name="Asha Raman")
    db.add(user)
    db.flush()
    if with_profile:
        profile = CandidateProfile(
            user_id=user.id, phone="+91 98765 43210", location="Chennai", headline="Aspiring AI engineer",
            experience_years=1.0, experience_level="junior", preferred_roles=["AI Engineer"],
            experience=list(experience), education=list(education))
        existing = {k.name: k for k in db.scalars(select(Skill))}
        profile.skills = [existing.get(n) or Skill(name=n) for n in skills]
        db.add(profile)
    resume = Resume(user_id=user.id, original_filename="r.pdf", storage_path=f"{email}.pdf",
                    mime_type="application/pdf", size_bytes=1, sha256=email, extracted_text="x", is_primary=True)
    db.add(resume)
    db.commit()
    return user, resume


def make_job(db):
    job = Job(source="t", external_id="1", dedup_hash="h", title="AI Engineer", company="Acme AI",
              location="Chennai", url="https://example.com/1", min_experience_years=1,
              description="Requirements:\n- Python, FastAPI, Docker, Kubernetes\n- 1+ years of experience\n"
                          "Nice to have:\n- MySQL\n" + "We build AI products. " * 20)
    db.add(job)
    db.commit()
    return job


def request(job, **kw):
    return SimpleNamespace(job_id=job.id, resume_id=kw.get("resume_id"), acknowledge_data_use=kw.get("ack", False),
                           questions=kw.get("questions"))


GOOD_RESUME = {
    "summary": "Aspiring AI engineer with hands-on experience building REST APIs.",
    "skills": ["fastapi", "python", "mysql"],
    "experience": [{"index": 0, "bullets": ["Built REST APIs with FastAPI and MySQL for 3 internal tools."]},
                   {"index": 1, "bullets": ["Invented bullet for an entry without description."]}],
}
GOOD_COVER = {"paragraphs": [
    "I am applying for the AI Engineer role at Acme AI.",
    "I built REST APIs with FastAPI and MySQL during an internship and work daily in Python.",
    "Thank you for your time and consideration."]}


# ---------- success ----------
def test_resume_generation_success_stores_a_linked_document(db):
    user, resume = make_user(db)
    job = make_job(db)
    llm = FakeLLM(GOOD_RESUME)
    doc = service.generate_resume(db, user, request(job), llm)

    assert (doc.resume_id, doc.job_id, doc.doc_type, doc.version, doc.model_name) == (resume.id, job.id, "resume", 1, "fake")
    data = doc.data
    assert data["name"] == "Asha Raman" and data["experience"][0]["company"] == "Acme Technologies"
    assert data["experience"][0]["bullets"] and data["experience"][1]["bullets"] == []  # no description: no bullets
    assert any("no description" in w for w in data["warnings"])
    assert "Anna University" in doc.content and "SUMMARY" in doc.content


def test_personal_details_are_never_sent_to_the_ai(db):
    user, _ = make_user(db)
    job = make_job(db)
    llm = FakeLLM(GOOD_RESUME)
    service.generate_resume(db, user, request(job), llm)
    sent = llm.prompts[0]
    for secret in ("Asha", "Raman", "asha@example.com", "98765", "Acme Technologies", "Anna University"):
        assert secret not in sent
    assert "FastAPI" in sent and "never_claim" in sent and "kubernetes" in sent  # job gap is listed as 'never claim'


def test_cover_letter_success_adds_salutation_and_name_locally(db):
    user, _ = make_user(db)
    doc = service.generate_cover_letter(db, user, request(make_job(db)), FakeLLM(GOOD_COVER))
    assert doc.data["salutation"] == "Dear Hiring Manager," and doc.content.startswith("Asha Raman")
    assert doc.content.rstrip().endswith("Asha Raman") and doc.doc_type == "cover_letter"


def test_versions_increase_per_resume_job_and_type(db):
    user, _ = make_user(db)
    job = make_job(db)
    first = service.generate_cover_letter(db, user, request(job), FakeLLM(GOOD_COVER))
    second = service.generate_cover_letter(db, user, request(job), FakeLLM(GOOD_COVER))
    assert (first.version, second.version) == (1, 2)


def test_answers_skip_sensitive_questions_and_honour_needs_user_input(db):
    user, _ = make_user(db)
    questions = ["What is your expected salary?", "Why are you interested in this role?",
                 "Describe a project you are proud of."]
    llm = FakeLLM({"answers": [
        {"index": 1, "answer": "I enjoy building APIs with FastAPI and want to apply Python to AI products.",
         "needs_user_input": False},
        {"index": 2, "answer": "", "needs_user_input": True}]})
    doc = service.generate_answers(db, user, request(make_job(db), questions=questions), llm)
    answers = {a["index"]: a for a in doc.data["answers"]}
    assert answers[0]["needs_user_input"] and "salary" not in llm.prompts[0].lower()
    assert answers[1]["answer"].startswith("I enjoy") and not answers[1]["needs_user_input"]
    assert answers[2]["needs_user_input"] and answers[2]["answer"] == ""
    assert "Needs your own answer" in doc.content


def test_only_sensitive_questions_means_no_ai_call(db):
    user, _ = make_user(db)
    doc = service.generate_answers(db, user, request(make_job(db), questions=["What is your notice period?"]),
                                   FakeLLM())  # would crash if called
    assert doc.model_name == "none" and doc.data["answers"][0]["needs_user_input"]


# ---------- invalid or unsupported AI output ----------
def test_invalid_json_is_retried_once_and_then_succeeds(db):
    user, _ = make_user(db)
    llm = FakeLLM("this is not json", GOOD_COVER)
    doc = service.generate_cover_letter(db, user, request(make_job(db)), llm)
    assert doc and len(llm.prompts) == 2 and "not valid JSON" in llm.prompts[1]


def test_invalid_response_twice_fails_cleanly_and_stores_nothing(db):
    user, _ = make_user(db)
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, user, request(make_job(db)), FakeLLM("nope", '{"wrong": 1}'))
    assert error.value.code == "llm_invalid_response"
    assert db.scalar(select(func.count()).select_from(GeneratedDocument)) == 0


def test_invented_skill_is_rejected_then_corrected_on_retry(db):
    user, _ = make_user(db)
    bad = {"paragraphs": ["I am applying for the role.", "I have deployed apps with Kubernetes and Docker.",
                          "Thank you."]}
    llm = FakeLLM(bad, GOOD_COVER)
    doc = service.generate_cover_letter(db, user, request(make_job(db)), llm)
    assert doc.version == 1 and "kubernetes" in llm.prompts[1]  # the problem was fed back


def test_persistent_invention_is_rejected_and_not_stored(db):
    user, _ = make_user(db)
    bad = {"paragraphs": ["I led a team of 10 engineers.", "I am certified in Kubernetes.", "Thanks."]}
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, user, request(make_job(db)), FakeLLM(bad, bad))
    assert error.value.code == "unsupported_claims" and error.value.status_code == 422
    assert db.scalar(select(func.count()).select_from(GeneratedDocument)) == 0


def test_resume_with_skills_outside_the_profile_is_rejected(db):
    user, _ = make_user(db)
    bad = dict(GOOD_RESUME, skills=["python", "kubernetes"])
    with pytest.raises(AppError) as error:
        service.generate_resume(db, user, request(make_job(db)), FakeLLM(bad, bad))
    assert error.value.code == "unsupported_claims" and "kubernetes" in error.value.message


def test_greeting_and_wrong_paragraph_count_are_rejected(db):
    user, _ = make_user(db)
    job = make_job(db)
    with_greeting = {"paragraphs": ["Dear Sir,", "I know Python.", "Thanks."]}
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, user, request(job), FakeLLM(with_greeting, with_greeting))
    assert error.value.code == "unsupported_claims"
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, user, request(job), FakeLLM({"paragraphs": ["one"]}, {"paragraphs": ["one"]}))
    assert error.value.code == "llm_invalid_response"


# ---------- AI service failures ----------
@pytest.mark.parametrize("code,status", [("llm_quota_exceeded", 429), ("llm_timeout", 504), ("llm_unavailable", 503)])
def test_service_failures_pass_through_and_store_nothing(db, code, status):
    user, _ = make_user(db)
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, user, request(make_job(db)), FakeLLM(AppError(status, code, "boom")))
    assert (error.value.code, error.value.status_code) == (code, status)
    assert db.scalar(select(func.count()).select_from(GeneratedDocument)) == 0


# ---------- missing information, consent and ownership ----------
def test_missing_profile_and_missing_details_are_reported(db):
    job = make_job(db)
    no_profile, _ = make_user(db, "a@x.com", with_profile=False)
    with pytest.raises(AppError) as error:
        service.generate_resume(db, no_profile, request(job), FakeLLM())
    assert error.value.code == "profile_required"

    no_skills, _ = make_user(db, "b@x.com", skills=())
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, no_skills, request(job), FakeLLM())
    assert error.value.code == "missing_candidate_information" and "skills" in error.value.message

    bare, _ = make_user(db, "c@x.com", experience=[], education=[])
    with pytest.raises(AppError) as error:
        service.generate_resume(db, bare, request(job), FakeLLM())
    assert "experience or education" in error.value.message
    assert db.scalar(select(func.count()).select_from(GeneratedDocument)) == 0


def test_free_tier_requires_explicit_data_use_acknowledgement(db, monkeypatch):
    monkeypatch.setattr(service.settings, "gemini_tier", "free", raising=False)
    user, _ = make_user(db)
    job = make_job(db)
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, user, request(job), FakeLLM())
    assert error.value.code == "data_use_ack_required"
    assert service.generate_cover_letter(db, user, request(job, ack=True), FakeLLM(GOOD_COVER))


def test_other_users_resume_and_documents_are_not_accessible(db):
    owner, resume = make_user(db, "o@x.com")
    intruder, _ = make_user(db, "i@x.com")
    job = make_job(db)
    doc = service.generate_cover_letter(db, owner, request(job), FakeLLM(GOOD_COVER))
    with pytest.raises(AppError) as error:
        service.generate_cover_letter(db, intruder, request(job, resume_id=resume.id), FakeLLM())
    assert error.value.status_code == 404
    for call in (lambda: service.get_document(db, intruder, doc.id), lambda: service.delete_document(db, intruder, doc.id)):
        with pytest.raises(AppError) as error:
            call()
        assert error.value.status_code == 404
    assert service.list_documents(db, intruder, None, None, None, 1, 20)[0] == 0
    assert service.list_documents(db, owner, job.id, None, "cover_letter", 1, 20)[0] == 1


def test_unknown_job_is_404(db):
    user, _ = make_user(db)
    with pytest.raises(AppError) as error:
        service.generate_resume(db, user, SimpleNamespace(job_id=999, resume_id=None, acknowledge_data_use=True), FakeLLM())
    assert error.value.status_code == 404


# ---------- the offline mock backend must satisfy the same validation ----------
def test_mock_backend_output_passes_validation_for_all_three_documents(db):
    user, _ = make_user(db)
    job = make_job(db)
    mock = MockLLMClient()
    assert service.generate_resume(db, user, request(job), mock).data["skills"]
    assert service.generate_cover_letter(db, user, request(job), mock).content
    doc = service.generate_answers(db, user, request(job, questions=["Why do you want this job?"]), mock)
    assert doc.data["answers"][0]["answer"]