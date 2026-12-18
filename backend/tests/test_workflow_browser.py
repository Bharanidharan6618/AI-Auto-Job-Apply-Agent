"""The whole workflow with the Playwright driver, against the local fake employer site."""
import hashlib

import pymupdf
import pytest
from sqlalchemy import func, select

from app.automation import mock_site
from app.automation.driver import PlaywrightDriver
from app.automation.policy import AutomationPolicy
from app.automation.previews import preview_path
from app.core.exceptions import AppError
from app.models import Application, GeneratedDocument, Job
from app.models.application import ApplicationStatus
from app.services import workflow_service as ws
from tests.test_workflow import CountingLLM, agents, deps_for, env, make_user, request  # noqa: F401

QUESTION = "Why do you want to work here?"


def make_driver(**kw):
    return PlaywrightDriver(AutomationPolicy([], allow_local=True), page_timeout=8, run_timeout=90, **kw)


def add_job(db, url, ext="1"):
    job = Job(source="mockform", external_id=ext, dedup_hash=f"h{ext}", title="AI Engineer", company="Mock Company",
              location="Remote", url=url, min_experience_years=1,
              description="Requirements:\n- Python, FastAPI, MySQL\n- NLP\n" + "We build AI products. " * 20)
    db.add(job)
    db.commit()
    return job


def start(env, user, site, path, **kw):
    job = add_job(env, site + path)
    deps = deps_for(env, user, driver=kw.pop("driver", None) or make_driver())
    req = request(job_id=job.id, discover=False, questions=[QUESTION], **kw)
    return job, deps, ws.start_run(env, user, req, deps)


# ---------- approved site: fill, preview, approve, submit ----------
@pytest.mark.usefixtures("need_browser")
def test_full_automatic_flow_fills_previews_waits_then_submits_only_after_approval(env, site):
    user, _ = make_user(env)
    job, deps, run = start(env, user, site, "/apply")

    assert (run.status, run.state["outcome"]) == ("awaiting_approval", "ready_for_approval")
    plan = run.state["form_plan"]
    assert plan["mode"] == "automatic" and plan["fill_plan"] and plan["driver"] == "playwright"
    assert mock_site.SUBMISSIONS == []  # nothing is sent before approval
    assert preview_path(run.id).read_bytes()[:4] == b"\x89PNG"
    preview = ws.preview(env, user, run.id)
    assert preview["has_screenshot"] and preview["mode"] == "automatic"
    assert ws.screenshot_file(env, user, run.id) == preview_path(run.id)

    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("completed", "submitted")
    application = env.get(Application, run.state["application_id"])
    assert application.status == ApplicationStatus.submitted
    assert application.approved_at is not None and application.submitted_at is not None

    received = mock_site.SUBMISSIONS[0]
    assert received["fields"]["email"] == "asha@example.com" and received["fields"]["website"] == ""
    assert "Based on my background" in received["fields"]["why"]
    with pymupdf.open(stream=received["resume"]["data"], filetype="pdf") as doc:
        approved_text = env.get(GeneratedDocument, run.state["documents"]["resume"]).content.splitlines()[0]
        assert approved_text in doc[0].get_text()
    assert not preview_path(run.id).exists()  # the screenshot is deleted when the run ends


@pytest.mark.usefixtures("need_browser")
def test_declining_sends_nothing_and_deletes_the_screenshot(env, site):
    user, _ = make_user(env)
    _, deps, run = start(env, user, site, "/apply")
    run = ws.approve_run(env, user, run.id, "decline", run.state["plan_hash"], deps)
    assert run.state["outcome"] == "declined" and mock_site.SUBMISSIONS == []
    assert not preview_path(run.id).exists()
    with pytest.raises(AppError):
        ws.screenshot_file(env, user, run.id)


@pytest.mark.usefixtures("need_browser")
def test_other_users_cannot_see_the_screenshot(env, site):
    user, _ = make_user(env)
    _, _, run = start(env, user, site, "/apply")
    intruder, _ = make_user(env, "i@example.com")
    with pytest.raises(AppError) as error:
        ws.screenshot_file(env, intruder, run.id)
    assert error.value.status_code == 404


@pytest.mark.usefixtures("need_browser")
def test_changing_the_job_link_after_approval_blocks_the_submission(env, site):
    user, _ = make_user(env)
    job, deps, run = start(env, user, site, "/apply")
    job.url = site + "/apply-v2"
    env.commit()
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("failed", "job_changed")
    assert mock_site.SUBMISSIONS == []


@pytest.mark.usefixtures("need_browser")
def test_unconfirmed_submission_is_recorded_as_approved_not_submitted(env, site):
    user, _ = make_user(env)
    _, deps, run = start(env, user, site, "/apply-silent")
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("completed", "submit_unverified")
    application = env.get(Application, run.state["application_id"])
    assert application.status == ApplicationStatus.approved and application.submitted_at is None
    assert len(mock_site.SUBMISSIONS) == 1


@pytest.mark.usefixtures("need_browser")
def test_site_rejection_marks_the_application_failed_and_is_not_retried(env, site):
    user, _ = make_user(env)
    _, deps, run = start(env, user, site, "/apply-reject")
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert (run.status, run.state["outcome"]) == ("failed", "validation_error")
    assert env.get(Application, run.state["application_id"]).status == ApplicationStatus.failed
    assert mock_site.SUBMISSIONS == []


@pytest.mark.usefixtures("need_browser")
def test_unreachable_page_is_retried_but_documents_are_not_generated_twice(env, site):
    user, _ = make_user(env)
    sleeps = []
    job = add_job(env, "http://127.0.0.1:9/apply")
    deps = deps_for(env, user, driver=make_driver(), sleeps=sleeps)
    run = ws.start_run(env, user, request(job_id=job.id, discover=False), deps)
    assert (run.status, run.state["outcome"]) == ("failed", "navigation_failed")
    assert agents(run).count("browser_prepare") == 3 and sleeps == [0.5, 1.0]
    assert deps.llm.calls == 2  # the AI was not called again for each retry
    assert env.scalar(select(func.count()).select_from(Application)) == 0


# ---------- pages we must not automate: manual path ----------
@pytest.mark.usefixtures("need_browser")
@pytest.mark.parametrize("path,code", [("/apply-captcha", "captcha_detected"), ("/apply-login", "login_required"),
                                       ("/apply-challenge", "anti_bot_challenge"), ("/apply-extra", "missing_required_fields")])
def test_protected_pages_give_a_manual_link_and_prepared_documents(env, site, path, code):
    user, _ = make_user(env)
    job, deps, run = start(env, user, site, path)
    assert (run.status, run.state["outcome"]) == ("completed", "manual_required")
    manual = run.state["form_plan"]["manual"]
    assert manual["code"] == code and manual["apply_url"] == job.url
    assert set(run.state["documents"]) == {"resume", "cover_letter", "answers"}
    application = env.get(Application, run.state["application_id"])
    assert application.status == ApplicationStatus.draft
    with pytest.raises(AppError) as error:
        ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert error.value.code == "not_awaiting_approval" and mock_site.SUBMISSIONS == []


# ---------- no browser needed: sites that are not approved ----------
def test_a_site_that_is_not_approved_is_never_opened_and_gets_a_manual_link(env):
    user, _ = make_user(env)
    job = add_job(env, "https://careers.example.org/jobs/42")
    deps = deps_for(env, user, driver=PlaywrightDriver(AutomationPolicy([], allow_local=True)))
    run = ws.start_run(env, user, request(job_id=job.id, discover=False), deps)
    assert (run.status, run.state["outcome"]) == ("completed", "manual_required")
    assert run.state["form_plan"]["manual"]["code"] == "unsupported_site"
    assert run.state["form_plan"]["manual"]["apply_url"] == "https://careers.example.org/jobs/42"
    assert deps.llm.calls == 2 and env.get(Application, run.state["application_id"]).status == ApplicationStatus.draft


def test_an_approved_https_site_passes_the_policy_check():
    policy = AutomationPolicy(["careers.example.org"], allow_local=False)
    assert PlaywrightDriver(policy).policy.check("https://careers.example.org/jobs/42").supported