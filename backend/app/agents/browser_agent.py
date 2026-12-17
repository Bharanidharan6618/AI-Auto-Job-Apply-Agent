"""Browser Automation Agent.

In this step only a DRY-RUN driver exists: it opens no browser and sends nothing
to any employer. The agent builds the form-filling plan that the user previews,
and it submits only when the workflow carries a verified human approval.
A real Playwright driver will implement the same two methods later."""
from typing import Protocol

from sqlalchemy import select

from app.core.exceptions import AppError
from app.models import Application, GeneratedDocument, Job, Resume
from app.models.application import ApplicationStatus
from app.workflows.state import hash_plan
import hashlib


class BrowserDriver(Protocol):
    name: str

    def describe(self, apply_url: str) -> dict:
        """Say whether this URL can be automated, with notes for the user."""

    def submit(self, plan: dict) -> dict:
        """Submit the plan. Returns {"success", "simulated", "message"}."""


class DryRunDriver:
    name = "dry_run"

    def describe(self, apply_url: str) -> dict:
        return {"automation_supported": False,
                "notes": ["Dry run: no browser is used and nothing is sent to the employer."]}

    def submit(self, plan: dict) -> dict:
        return {"success": True, "simulated": True,
                "message": "Dry run only. Nothing was sent to the employer."}


def get_browser_driver() -> BrowserDriver:
    return DryRunDriver()


def _owned_document(deps, doc_id: int):
    return deps.db.scalar(
        select(GeneratedDocument).join(Resume, Resume.id == GeneratedDocument.resume_id)
        .where(GeneratedDocument.id == doc_id, Resume.user_id == deps.user.id)
    )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def browser_prepare(deps, state):
    """Builds the plan: which value goes into which form field. Nothing is submitted."""
    job = deps.db.get(Job, state["selected_job_id"])
    profile = deps.user.profile
    documents = {}
    for kind, doc_id in (state.get("documents") or {}).items():
        doc = _owned_document(deps, doc_id)
        if doc is None:
            raise AppError(404, "document_not_found", "A generated document is missing.")
        documents[kind] = {"id": doc.id, "version": doc.version, "sha256": _sha(doc.content)}

    fields = [
        {"field": "full_name", "value": deps.user.full_name},
        {"field": "email", "value": deps.user.email},
        {"field": "phone", "value": getattr(profile, "phone", None)},
        {"field": "location", "value": getattr(profile, "location", None)},
    ]
    if "resume" in documents:
        fields.append({"field": "resume_attachment", "document": documents["resume"]["id"]})
    if "cover_letter" in documents:
        fields.append({"field": "cover_letter", "document": documents["cover_letter"]["id"]})
    if "answers" in documents:
        doc = _owned_document(deps, documents["answers"]["id"])
        for item in (doc.data or {}).get("answers", []):
            fields.append({"field": f"question_{item['index'] + 1}", "question": item["question"],
                           "value": item["answer"] or None, "needs_user_input": item["needs_user_input"]})

    driver = deps.driver
    plan = {
        "apply_url": job.url,
        "job": {"id": job.id, "title": job.title, "company": job.company},
        "fields": fields,
        "documents": documents,
        "driver": driver.name,
        **driver.describe(job.url),
    }
    unanswered = [f["field"] for f in fields if f.get("needs_user_input")]
    return {
        "form_plan": plan, "plan_hash": hash_plan(plan), "prepared_at": deps.stamp(),
        "_detail": f"plan with {len(fields)} fields" + (f"; {len(unanswered)} need your answer" if unanswered else ""),
    }


def browser_submit(deps, state):
    """Runs only after the approval gate said the approval is valid."""
    check = state.get("approval_check") or {}
    if not (check.get("valid") and check.get("decision") == "approve"):
        raise AppError(403, "approval_required", "A valid human approval is required to submit.")
    application = deps.db.get(Application, state.get("application_id"))
    if application is None or application.user_id != deps.user.id:
        raise AppError(404, "application_not_found", "Application not found.")
    if application.status != ApplicationStatus.awaiting_approval:
        raise AppError(409, "not_awaiting_approval", "This application is not awaiting approval.")
    result = deps.driver.submit(state["form_plan"])
    return {"submission": result, "_detail": result.get("message", "")}