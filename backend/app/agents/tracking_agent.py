"""Application Tracking Agent: keeps the applications table, answers and logs
up to date. Deterministic database work, no AI."""
from sqlalchemy import delete, select

from app.models import Application, ApplicationAnswer, ApplicationLog, GeneratedDocument
from app.models.application import ApplicationStatus


def _log(deps, application, event: str, message: str | None = None):
    deps.db.add(ApplicationLog(application_id=application.id, event=event, message=message))


def tracking_prepare(deps, state):
    """Creates (or refreshes) the application record, waiting for the user's approval."""
    db, docs = deps.db, state.get("documents") or {}
    application = db.scalar(select(Application).where(
        Application.user_id == deps.user.id, Application.job_id == state["selected_job_id"]))
    if application is None:
        application = Application(user_id=deps.user.id, job_id=state["selected_job_id"])
        db.add(application)
    application.resume_id = state["resume_id"]
    application.tailored_resume_id = docs.get("resume")
    application.cover_letter_id = docs.get("cover_letter")
    plan = state.get("form_plan") or {}
    manual = plan.get("mode") == "manual"
    application.status = ApplicationStatus.draft if manual else ApplicationStatus.awaiting_approval
    application.approved_at = application.submitted_at = None
    db.flush()

    db.execute(delete(ApplicationAnswer).where(ApplicationAnswer.application_id == application.id))
    if "answers" in docs:
        answers_doc = db.get(GeneratedDocument, docs["answers"])
        for item in (answers_doc.data or {}).get("answers", []):
            db.add(ApplicationAnswer(application_id=application.id, position=item["index"],
                                     question=item["question"], answer=item["answer"] or None))
    if manual:
        reason = (plan.get("manual") or {}).get("reason", "")
        _log(deps, application, "manual_required", f"Apply yourself with the prepared documents. {reason}"[:500])
    else:
        _log(deps, application, "prepared", "Documents generated; waiting for your approval.")
    db.commit()
    return {"application_id": application.id,
            "_detail": f"application {application.id} " + ("needs a manual application" if manual else "awaiting approval")}


def tracking_finalize(deps, state):
    """Records what happened after the human decision."""
    db = deps.db
    application = db.get(Application, state["application_id"])
    check, sub = state.get("approval_check") or {}, state.get("submission") or {}
    now = deps.now()
    if check.get("decision") == "decline":
        application.status = ApplicationStatus.withdrawn
        _log(deps, application, "declined_by_user", "You chose not to submit.")
    else:
        application.approved_at = now  # always set before any submitted_at
        if sub.get("success") and not sub.get("simulated") and sub.get("verified", True) is False:
            application.status = ApplicationStatus.approved  # sent, but not confirmed by the site
            _log(deps, application, "submit_unverified", sub.get("message"))
        elif sub.get("success") and not sub.get("simulated"):
            application.status, application.submitted_at = ApplicationStatus.submitted, now
            _log(deps, application, "submitted", sub.get("message"))
        elif sub.get("success"):
            application.status = ApplicationStatus.approved  # dry run: never marked as submitted
            _log(deps, application, "approved_dry_run", sub.get("message"))
        else:
            application.status = ApplicationStatus.failed
            _log(deps, application, "submit_failed", f"{sub.get('code') or ''} {sub.get('message') or ''}".strip())
    db.commit()
    return {"_detail": f"application status: {application.status.value}"}