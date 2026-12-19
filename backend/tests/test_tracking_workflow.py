"""Tracking together with the multi-agent workflow."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.automation.driver import PlaywrightDriver
from app.automation.policy import AutomationPolicy
from app.core.exceptions import AppError
from app.models import Application, ApplicationLog, Job
from app.models.application import ApplicationStatus as S
from app.services import tracking_service as ts
from app.services import workflow_service as ws
from app.utils.timeutil import utcnow
from tests.test_workflow import SpyDriver, deps_for, env, make_user, prepared_run, request  # noqa: F401


def application_of(env, run):
    return env.get(Application, run.state["application_id"])


def test_a_prepared_workflow_shows_up_as_a_pending_approval_until_you_decide(env):
    user, run, deps = prepared_run(env)
    pending = ts.pending_approvals(env, user)
    assert len(pending) == 1
    item = pending[0]
    assert item.workflow_run_id == run.id and item.application_id == run.state["application_id"]
    assert item.job.id == run.state["selected_job_id"] and not item.expired and item.mode == "dry_run"
    assert item.expires_at - item.prepared_at == timedelta(hours=24)
    assert ts.pending_approvals(env, user, now=item.expires_at + timedelta(minutes=1))[0].expired

    ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert ts.pending_approvals(env, user) == []


def test_pending_approvals_are_private(env):
    user, run, _ = prepared_run(env)
    other, _ = make_user(env, "b@example.com")
    assert ts.pending_approvals(env, other) == []
    assert len(ts.pending_approvals(env, user)) == 1


def test_withdrawing_cancels_the_pending_approval_so_nothing_can_be_submitted(env):
    user, run, deps = prepared_run(env)
    application = application_of(env, run)
    ts.change_status(env, user, application.id, S.withdrawn, note="changed my mind")
    env.refresh(run)
    assert run.status == "expired" and run.state["outcome"] == "withdrawn_by_user"
    assert application_of(env, run).status == S.withdrawn
    with pytest.raises(AppError) as error:
        ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    assert error.value.code == "not_awaiting_approval" and deps.driver.submits == 0
    assert ts.pending_approvals(env, user) == []


def test_applying_yourself_cancels_the_pending_approval_and_blocks_a_second_application(env):
    user, run, deps = prepared_run(env)
    application = application_of(env, run)
    ts.change_status(env, user, application.id, S.submitted, note="applied on their website")
    env.refresh(run)
    assert run.status == "expired" and run.state["outcome"] == "submitted_by_user"
    assert deps.driver.submits == 0

    again_deps = deps_for(env, user)
    again = ws.start_run(env, user, request(job_id=run.state["selected_job_id"], discover=False), again_deps)
    assert again.state["outcome"] == "already_applied" and again_deps.llm.calls == 0


def test_a_dry_run_approval_can_be_confirmed_as_really_submitted_later(env):
    user, run, deps = prepared_run(env)
    ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    application = application_of(env, run)
    assert application.status == S.approved and application.submitted_at is None
    done = ts.change_status(env, user, application.id, S.submitted, note="sent it myself")
    assert done.status == S.submitted and done.submitted_at is not None and done.approved_at is not None


def test_a_failed_submission_can_be_recorded_as_applied_manually(env):
    user, run, deps = prepared_run(env, driver=SpyDriver(simulated=False, success=False))
    run = ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    application = application_of(env, run)
    assert application.status == S.failed
    assert ts.change_status(env, user, application.id, S.submitted).status == S.submitted


def test_a_manual_application_draft_can_be_marked_submitted(env):
    user, _ = make_user(env)
    job = Job(source="x", external_id="1", dedup_hash="h", title="AI Engineer", company="Mock", location="Remote",
              url="https://careers.example.org/jobs/42", min_experience_years=1,
              description="Requirements:\n- Python, FastAPI, MySQL\n- NLP\n" + "We build AI. " * 30)
    env.add(job)
    env.commit()
    deps = deps_for(env, user, driver=PlaywrightDriver(AutomationPolicy([], allow_local=True)))
    run = ws.start_run(env, user, request(job_id=job.id, discover=False), deps)
    application = application_of(env, run)
    assert run.state["outcome"] == "manual_required" and application.status == S.draft
    assert ts.change_status(env, user, application.id, S.submitted).status == S.submitted


def test_detail_combines_workflow_progress_with_system_and_user_log_entries(env):
    user, run, deps = prepared_run(env)
    application = application_of(env, run)
    ts.add_note(env, user, application.id, "Check the salary band")
    detail = ts.application_detail(env, user, application.id)
    assert detail.status == "awaiting_approval" and detail.allowed_next_statuses == ["submitted", "withdrawn"]
    assert detail.workflow.run_id == run.id and detail.workflow.status == "awaiting_approval"
    assert {d.doc_type for d in detail.documents} == {"resume", "cover_letter"}
    assert [(l.event, l.actor) for l in detail.logs] == [("prepared", "system"), ("note", "user")]

    ws.approve_run(env, user, run.id, "approve", run.state["plan_hash"], deps)
    detail = ts.application_detail(env, user, application.id)
    assert detail.workflow.outcome == "approved_dry_run"
    assert [(l.event, l.actor) for l in detail.logs] == [
        ("prepared", "system"), ("note", "user"), ("approved_dry_run", "system")]