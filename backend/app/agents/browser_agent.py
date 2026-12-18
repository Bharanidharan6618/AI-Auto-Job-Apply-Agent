"""Browser Automation Agent.

It builds the form-filling plan the user previews, and it submits only when the
workflow carries a verified human approval. The actual browser work is done by a
driver: DryRunDriver (opens nothing) or PlaywrightDriver (see app/automation)."""
import hashlib
from pathlib import Path
from typing import Protocol

from sqlalchemy import select

from app.automation.previews import preview_path
from app.core.config import settings
from app.core.exceptions import AppError
from app.models import Application, GeneratedDocument, Job, Resume
from app.models.application import ApplicationStatus
from app.workflows.state import hash_plan


class BrowserDriver(Protocol):
    name: str

    def prepare(self, spec: dict) -> dict:
        """Look at the application page. Returns {"mode": "automatic" | "manual" | "dry_run", ...}."""

    def submit(self, plan: dict, spec: dict) -> dict:
        """Submit the approved plan. Returns {"success", "simulated", "verified", "code", "message"}."""


class DryRunDriver:
    """Opens no browser and sends nothing to any employer."""

    name = "dry_run"

    def prepare(self, spec: dict) -> dict:
        return {"mode": "dry_run", "automation_supported": False,
                "notes": ["Dry run: no browser is used and nothing is sent to the employer."]}

    def submit(self, plan: dict, spec: dict | None = None) -> dict:
        return {"success": True, "simulated": True, "verified": True,
                "message": "Dry run only. Nothing was sent to the employer."}


def get_browser_driver() -> BrowserDriver:
    if settings.browser_driver == "playwright":
        from app.automation.driver import PlaywrightDriver
        from app.automation.policy import AutomationPolicy

        allow_local = settings.automation_allow_local_mock and settings.environment != "production"
        policy = AutomationPolicy(settings.automation_allowed_hosts, allow_local)
        return PlaywrightDriver(
            policy, page_timeout=settings.browser_page_timeout_seconds,
            run_timeout=settings.browser_run_timeout_seconds, browsers_path=str(settings.browsers_path))
    return DryRunDriver()


def _owned_document(deps, doc_id: int):
    return deps.db.scalar(
        select(GeneratedDocument).join(Resume, Resume.id == GeneratedDocument.resume_id)
        .where(GeneratedDocument.id == doc_id, Resume.user_id == deps.user.id)
    )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _load_documents(deps, state) -> dict:
    docs = {}
    for kind, doc_id in (state.get("documents") or {}).items():
        doc = _owned_document(deps, doc_id)
        if doc is None:
            raise AppError(404, "document_not_found", "A generated document is missing.")
        docs[kind] = doc
    return docs


def _spec(deps, state, job, docs: dict) -> dict:
    """Everything the browser needs. It stays on this computer."""
    profile = deps.user.profile
    answers = [{"question": a["question"], "answer": a["answer"] or None}
               for a in ((docs["answers"].data or {}).get("answers", []) if "answers" in docs else [])]
    try:
        shot = str(preview_path(state.get("run_id", "")))
    except ValueError:
        shot = None
    return {
        "url": job.url,
        "candidate": {"full_name": deps.user.full_name, "email": deps.user.email,
                      "phone": getattr(profile, "phone", None), "location": getattr(profile, "location", None)},
        "documents": {k: d.content for k, d in docs.items() if k in ("resume", "cover_letter")},
        "answers": answers, "screenshot_path": shot,
    }


def browser_prepare(deps, state):
    """Builds the plan and, if the site is approved, fills the form WITHOUT submitting it."""
    job = deps.db.get(Job, state["selected_job_id"])
    docs = _load_documents(deps, state)
    documents = {k: {"id": d.id, "version": d.version, "sha256": _sha(d.content)} for k, d in docs.items()}

    profile = deps.user.profile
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
    if "answers" in docs:
        for item in (docs["answers"].data or {}).get("answers", []):
            fields.append({"field": f"question_{item['index'] + 1}", "question": item["question"],
                           "value": item["answer"] or None, "needs_user_input": item["needs_user_input"]})

    spec = _spec(deps, state, job, docs)
    outcome = deps.driver.prepare(spec)
    plan = {
        "apply_url": job.url,
        "job": {"id": job.id, "title": job.title, "company": job.company},
        "fields": fields, "documents": documents, "driver": deps.driver.name,
        "mode": outcome.get("mode", "dry_run"),
        "automation_supported": bool(outcome.get("automation_supported", False)),
        "notes": outcome.get("notes", []),
    }
    if outcome.get("manual"):
        plan["manual"] = {**outcome["manual"], "apply_url": job.url}
    if outcome.get("fill_plan") is not None:
        plan["fill_plan"] = outcome["fill_plan"]
    if outcome.get("signature"):
        plan["signature"] = outcome["signature"]

    updates = {"form_plan": plan, "plan_hash": hash_plan(plan), "prepared_at": deps.stamp()}
    shot = outcome.get("screenshot")
    if shot and Path(shot).is_file():
        updates["preview_image"] = {"sha256": hashlib.sha256(Path(shot).read_bytes()).hexdigest()}
    unanswered = [f["field"] for f in fields if f.get("needs_user_input")]
    detail = {"manual": "manual application needed: " + (plan.get("manual") or {}).get("reason", ""),
              "automatic": "form filled in a private browser (not submitted)"}.get(
        plan["mode"], f"plan with {len(fields)} fields")
    if unanswered:
        detail += f"; {len(unanswered)} need your answer"
    updates["_detail"] = detail
    return updates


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
    job = deps.db.get(Job, state["selected_job_id"])
    if job.url != state["form_plan"].get("apply_url"):  # you approved a different page
        raise AppError(409, "job_changed", "The job link changed after you approved. Run the workflow again.")
    spec = _spec(deps, state, job, _load_documents(deps, state))
    result = deps.driver.submit(state["form_plan"], spec)
    return {"submission": result, "_detail": result.get("message", "")}