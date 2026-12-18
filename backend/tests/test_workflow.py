from datetime import timedelta

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.base import Deps, utcnow
from app.agents.browser_agent import DryRunDriver
from app.core.exceptions import AppError
from app.database.base import Base
from app.models import (
    Application, ApplicationAnswer, ApplicationLog, CandidateProfile, GeneratedDocument, Job, Resume, Skill, User,
)
from app.models.application import ApplicationStatus
from app.schemas.workflow import StartRequest
from app.services import document_service, job_discovery, match_service, workflow_service as ws
from app.tools.embeddings import LexicalEmbedder
from app.tools.llm_client import MockLLMClient
from app.workflows.graph import build_graph


class CountingLLM(MockLLMClient):
    def __init__(self, fail_first: int = 0, error: AppError | None = None):
        self.calls, self.fail_first = 0, fail_first
        self.error = error or AppError(503, "llm_unavailable", "busy")

    def generate_json(self, system, prompt, schema):
        self.calls += 1
        if self.calls <= self.fail_first:
            raise self.error
        return super().generate_json(system, prompt, schema)


class SpyDriver(DryRunDriver):
    def __init__(self, simulated=True, success=True):
        self.simulated, self.success, self.submits = simulated, success, 0

    def submit(self, plan ,spec=None):
        self.submits += 1
        return {"success": self.success, "simulated": self.simulated, "message": "spy"}


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setattr(match_service, "get_embedder", lambda: LexicalEmbedder())
    monkeypatch.setattr(document_service.settings, "gemini_tier", "paid", raising=False)
    monkeypatch.setattr(document_service.settings, "gemini_backend", "gemini", raising=False)
    job_discovery.reset_cooldowns()
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def make_user(db, email="asha@example.com"):
    user = User(email=email, password_hash="x", full_name="Asha Raman")
    db.add(user)
    db.flush()
    profile = CandidateProfile(
        user_id=user.id, phone="+91 98765 43210", location="Chennai", headline="Aspiring AI engineer",
        experience_years=1.0, experience_level="junior",
        preferred_roles=["AI Engineer", "Junior AI Engineer", "Python Developer"],
        experience=[{"title": "Python Intern", "company": "Acme", "start_date": "2023-01-01", "end_date": None,
                     "description": "Built REST APIs with FastAPI and MySQL."}],
        education=[{"degree": "B.E.", "institution": "Anna University", "start_year": 2019, "end_year": 2023}])
    existing = {s.name: s for s in db.scalars(select(Skill))}
    profile.skills = [existing.get(n) or Skill(name=n) for n in ("python", "fastapi", "nlp", "pytorch", "mysql")]
    db.add(profile)
    resume = Resume(user_id=user.id, original_filename="r.pdf", storage_path=f"{email}.pdf",
                    mime_type="application/pdf", size_bytes=1, sha256=email, is_primary=True,
                    extracted_text="Python developer. NLP and PyTorch projects. FastAPI and MySQL APIs.",
                    parsed_data={"skills": ["python", "nlp", "pytorch", "fastapi", "mysql"]})
    db.add(resume)
    db.commit()
    return user, resume


def request(**kw):
    base = dict(sources=["mock"], min_score=20)
    base.update(kw)
    return StartRequest(**base)


def deps_for(db, user, llm=None, driver=None, now=None, sleeps=None):
    return Deps(db=db, user=user, llm=llm or CountingLLM(), driver=driver or SpyDriver(),
                sleep=(sleeps.append if sleeps is not None else (lambda s: None)), now=now or utcnow)


def agents(run):
    return [s["agent"] for s in run.state["steps"]]


FULL_PREPARE = ["resume_agent", "job_search_agent", "job_analysis_agent", "job_matching_agent",
                "application_preparation_agent", "browser_prepare", "tracking_prepare", "finish"]


def prepared_run(db, **kw):
    user, resume = make_user(db)
    deps = deps_for(db, user, **kw)
    return user, ws.start_run(db, user, request(), deps), deps


# ---------- the complete workflow ----------
def test_full_workflow_runs_every_agent_and_stops_at_the_human_gate(env):
    user, run, deps = prepared_run(env)
    assert agents(run) == FULL_PREPARE
    assert (run.status, run.state["outcome"]) == ("awaiting_approval", "ready_for_approval")
    assert deps.llm.calls == 2  # only resume + cover letter use Gemini
    assert deps.driver.submits == 0
    assert set(run.state["documents"]) == {"resume", "cover_letter"}
    assert env.scalar(select(func.count()).select_from(GeneratedDocument)) == 2

    application = env.get(Application, run.state["application_id"])
    assert application.status == ApplicationStatus.awaiting_approval
    assert application.tailored_resume_id and application.cover_letter_id
    assert application.approved_at is None and application.submitted_at is None
    assert env.scalar(select(func.count()).select_from(ApplicationLog)) == 1
    assert run.state["selection"]["job_id"] == run.state["selected_job_id"] == run.job_id


def test_state_is_checkpointed_in_the_database(env):
    user, run, _ = prepared_run(env)
    env.expire_all()
    saved = env.get(type(run), run.id)
    assert saved.status == "awaiting_approval" and saved.current_step == "finish"
    assert saved.state["plan_hash"] and saved.state["form_plan"]["fields"]
    assert "extracted_text" not in str(saved.state)  # full texts are never copied into the state


def test_preview_shows_what_will_be_filled_in(env):
    user, run, _ = prepared_run(env)
    preview = ws.preview(env, user, run.id)
    names = [f["field"] for f in preview["fields"]]
    assert {"full_name", "email", "resume_attachment", "cover_letter"} <= set(names)
    assert preview["documents"]["cover_letter"]["content"].startswith("Asha Raman")
    assert preview["automation"] == {"driver": "dry_run", "supported": False}
    assert preview["plan_hash"] == run.state["plan_hash"]


# ---------- human approval is mandatory ----------
def test_nothing_is_submitted_without_approval_even_with_a_forged_approval(env):
    user, resume = make_user(env)
    deps = deps_for(env, user)
    forged = {"run_id": "x", "user_id": user.id, "resume_id": resume.id,
              "params": request().model_dump(), "phase": "prepare", "status": "running",
              "retries": {}, "completed": [], "steps": [],
              "approval": {"decision": "approve", "user_id": user.id, "plan_hash": "f" * 64},
              "approval_check": {"valid": True, "decision": "approve"}}
    final = build_graph(deps).invoke(forged, config={"recursion_limit": 60})
    assert final["status"] == "awaiting_approval" and deps.driver.submits == 0
    assert "browser_submit" not in [s["agent"] for s in final["steps"]]


def test_approve_dry_run_records_approved_but_never_submitted(env):
    user, run, deps = prepared_run(env)
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("completed", "approved_dry_run")
    assert deps.driver.submits == 1
    application = env.get(Application, run.state["application_id"])
    assert application.status == ApplicationStatus.approved
    assert application.approved_at is not None and application.submitted_at is None
    assert agents(run).count("resume_agent") == 1  # earlier steps were not repeated
    assert agents(run)[-4:] == ["approval_gate", "browser_submit", "tracking_finalize", "finish"]


def test_real_driver_success_marks_submitted_after_approval(env):
    user, run, deps = prepared_run(env, driver=SpyDriver(simulated=False))
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    application = env.get(Application, run.state["application_id"])
    assert run.state["outcome"] == "submitted" and application.status == ApplicationStatus.submitted
    assert application.approved_at is not None and application.submitted_at is not None


def test_failed_submission_is_recorded_and_never_retried(env):
    user, run, deps = prepared_run(env, driver=SpyDriver(simulated=False, success=False))
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("failed", "submit_failed")
    assert deps.driver.submits == 1
    assert env.get(Application, run.state["application_id"]).status == ApplicationStatus.failed
    with pytest.raises(AppError) as error:
        ws.retry_run(env, user, run.id, deps)  # a failed submission cannot be retried automatically
    assert error.value.code == "not_retryable"


def test_decline_never_touches_the_browser(env):
    user, run, deps = prepared_run(env)
    run = ws.approve_run(env, user, run.id, "decline", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("completed", "declined")
    assert deps.driver.submits == 0
    assert env.get(Application, run.state["application_id"]).status == ApplicationStatus.withdrawn


def test_wrong_plan_hash_is_refused(env):
    user, run, deps = prepared_run(env)
    with pytest.raises(AppError) as error:
        ws.approve_run(env, user, run.id, "approve", "0" * 64, deps)
    assert error.value.code == "plan_hash_mismatch" and deps.driver.submits == 0
    env.refresh(run)
    assert run.status == "awaiting_approval"


def test_edited_document_after_preview_blocks_the_submission(env):
    user, run, deps = prepared_run(env)
    doc = env.get(GeneratedDocument, run.state["documents"]["cover_letter"])
    doc.content += "\nI also invented a new achievement."
    env.commit()
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert run.status == "awaiting_approval" and run.state["outcome"] == "approval_invalid"
    assert run.state["approval_check"]["reason_code"] == "documents_changed"
    assert deps.driver.submits == 0


def test_old_preview_expires(env):
    clock = {"now": utcnow()}
    user, run, deps = prepared_run(env, now=lambda: clock["now"])
    clock["now"] += timedelta(hours=25)
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("expired", "approval_expired")
    assert deps.driver.submits == 0


def test_double_approval_cannot_submit_twice(env):
    user, run, deps = prepared_run(env)
    ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    with pytest.raises(AppError) as error:
        ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert error.value.code == "not_awaiting_approval" and deps.driver.submits == 1


def test_other_users_cannot_see_or_approve_a_run(env):
    user, run, deps = prepared_run(env)
    intruder, _ = make_user(env, "i@example.com")
    for call in (lambda: ws.get_run(env, intruder, run.id), lambda: ws.preview(env, intruder, run.id),
                 lambda: ws.approve_run(env, intruder, run.id, "approve", run.state["plan_hash"],
                                        deps_for(env, intruder))):
        with pytest.raises(AppError) as error:
            call()
        assert error.value.status_code == 404
    assert deps.driver.submits == 0


# ---------- errors, retries and checkpoints ----------
def test_temporary_ai_failure_is_retried_with_backoff(env):
    sleeps = []
    user, run, deps = prepared_run(env, llm=CountingLLM(fail_first=1), sleeps=sleeps)
    assert run.status == "awaiting_approval" and run.state["retries"] == {"application_preparation_agent": 1}
    assert sleeps == [0.5]
    assert agents(run).count("application_preparation_agent") == 2


def test_failed_preparation_can_be_continued_from_the_failed_step(env):
    user, resume = make_user(env)
    broken = deps_for(env, user, llm=CountingLLM(fail_first=99))
    run = ws.start_run(env, user, request(), broken)
    assert (run.status, run.state["outcome"]) == ("failed", "llm_unavailable")
    assert run.state["error"]["agent"] == "application_preparation_agent"
    assert agents(run).count("application_preparation_agent") == 3  # first try + 2 retries

    healthy = deps_for(env, user)
    run = ws.retry_run(env, user, run.id, healthy)
    assert run.status == "awaiting_approval"
    assert agents(run).count("resume_agent") == 1 and agents(run).count("job_search_agent") == 1
    assert healthy.llm.calls == 2


def test_quota_exhaustion_stops_at_once_without_retrying(env):
    quota = AppError(429, "llm_quota_exceeded", "quota")
    sleeps = []
    user, run, deps = prepared_run(env, llm=CountingLLM(fail_first=99, error=quota), sleeps=sleeps)
    assert (run.status, run.state["outcome"]) == ("failed", "llm_quota_exceeded")
    assert deps.llm.calls == 1 and sleeps == [] and run.state["retries"] == {}


def test_partial_documents_are_kept_when_a_later_document_fails(env):
    class FailOnCover(CountingLLM):
        def generate_json(self, system, prompt, schema):
            if "<task>cover_letter</task>" in prompt:
                self.calls += 1
                raise AppError(429, "llm_quota_exceeded", "quota")
            return super().generate_json(system, prompt, schema)

    user, run, deps = prepared_run(env, llm=FailOnCover())
    assert run.status == "failed" and set(run.state["documents"]) == {"resume"}
    assert env.scalar(select(func.count()).select_from(GeneratedDocument)) == 1


def test_no_matching_job_ends_without_calling_the_ai(env):
    user, resume = make_user(env)
    deps = deps_for(env, user)
    run = ws.start_run(env, user, request(min_score=100), deps)
    assert (run.status, run.state["outcome"]) == ("completed", "no_suitable_job")
    assert deps.llm.calls == 0 and agents(run) == FULL_PREPARE[:4] + ["finish"]


def test_job_already_applied_to_is_skipped_without_calling_the_ai(env):
    user, resume = make_user(env)
    run = ws.start_run(env, user, request(), deps_for(env, user))
    job_id = run.state["selected_job_id"]
    application = env.get(Application, run.state["application_id"])
    application.status, application.approved_at = ApplicationStatus.submitted, utcnow()
    application.submitted_at = utcnow()
    env.commit()

    deps = deps_for(env, user)
    again = ws.start_run(env, user, request(job_id=job_id, discover=False), deps)
    assert again.state["outcome"] == "already_applied" and deps.llm.calls == 0


def test_missing_profile_fails_in_the_first_step_with_a_clear_reason(env):
    user = User(email="n@example.com", password_hash="x", full_name="No Profile")
    env.add(user)
    env.flush()
    env.add(Resume(user_id=user.id, original_filename="r", storage_path="n", mime_type="m", size_bytes=1,
                   sha256="n", is_primary=True, extracted_text="text"))
    env.commit()
    run = ws.start_run(env, user, request(), deps_for(env, user))
    assert run.status == "failed" and run.state["outcome"] == "profile_required"
    assert agents(run) == ["resume_agent", "finish"]


def test_a_second_run_cannot_start_while_one_is_running(env):
    user, resume = make_user(env)
    env.add(ws.WorkflowRun(id="busy", user_id=user.id, status="running", state={}))
    env.commit()
    with pytest.raises(AppError) as error:
        ws.start_run(env, user, request(), deps_for(env, user))
    assert error.value.code == "workflow_running"


def test_answers_to_questions_are_stored_and_sensitive_ones_need_the_user(env):
    user, resume = make_user(env)
    run = ws.start_run(env, user, request(questions=["Why this role?", "What is your expected salary?"]),
                       deps_for(env, user))
    assert run.status == "awaiting_approval" and "answers" in run.state["documents"]
    answers = env.scalars(select(ApplicationAnswer).where(
        ApplicationAnswer.application_id == run.state["application_id"]).order_by(ApplicationAnswer.position)).all()
    assert len(answers) == 2 and answers[0].answer and answers[1].answer is None
    fields = {f["field"]: f for f in run.state["form_plan"]["fields"]}
    assert fields["question_2"]["needs_user_input"] is True