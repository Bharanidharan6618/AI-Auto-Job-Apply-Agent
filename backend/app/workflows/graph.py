"""Builds the LangGraph workflow: a manager in the middle, specialised agents around it.

        START -> (prepare run)  -> manager <-> agents ... -> finish -> END
        START -> (approved run) -> approval_gate -> manager <-> agents ... -> finish -> END
"""
from datetime import datetime

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.agents import browser_agent, tracking_agent
from app.automation.previews import delete_preview
from app.agents.application_preparation_agent import application_preparation_agent
from app.agents.base import Deps, agent_node
from app.agents.job_analysis_agent import job_analysis_agent
from app.agents.job_matching_agent import job_matching_agent
from app.agents.job_search_agent import job_search_agent
from app.agents.resume_agent import resume_agent
from app.models import Application, ApplicationLog, GeneratedDocument, Resume
from app.models.application import ApplicationStatus
from app.workflows.manager import decide
from app.workflows.state import APPROVAL_TTL, WORKER_AGENTS, WorkflowState, hash_plan

import hashlib

AGENT_FUNCTIONS = {
    "resume_agent": resume_agent,
    "job_search_agent": job_search_agent,
    "job_analysis_agent": job_analysis_agent,
    "job_matching_agent": job_matching_agent,
    "application_preparation_agent": application_preparation_agent,
    "browser_prepare": browser_agent.browser_prepare,
    "tracking_prepare": tracking_agent.tracking_prepare,
    "browser_submit": browser_agent.browser_submit,
    "tracking_finalize": tracking_agent.tracking_finalize,
}


def manager_node(deps: Deps):
    def already_applied(job_id: int) -> bool:
        finished = (ApplicationStatus.submitted, ApplicationStatus.interview,
                    ApplicationStatus.offer, ApplicationStatus.rejected)
        return deps.db.scalar(select(Application.id).where(
            Application.user_id == deps.user.id, Application.job_id == job_id,
            Application.status.in_(finished))) is not None

    def node(state: dict) -> dict:
        updates, wait = decide(state, already_applied)
        if wait:
            deps.sleep(wait)  # a short pause before retrying a temporary failure
        return updates

    return node


def _verify_approval(deps: Deps, state: dict) -> dict:
    """The mandatory human gate. Every check must pass before anything is submitted."""
    approval = state.get("approval") or {}
    decision = approval.get("decision")

    def bad(code: str, reason: str) -> dict:
        return {"valid": False, "decision": decision, "reason_code": code, "reason": reason}

    if decision not in ("approve", "decline"):
        return bad("no_decision", "No approval decision was given.")
    if approval.get("user_id") != state.get("user_id") or approval.get("user_id") != deps.user.id:
        return bad("wrong_user", "The approval does not belong to this user.")
    plan = state.get("form_plan")
    if not plan or hash_plan(plan) != state.get("plan_hash") or approval.get("plan_hash") != state.get("plan_hash"):
        return bad("plan_changed", "The approval does not match the plan you were shown.")
    application = deps.db.get(Application, state.get("application_id"))
    if application is None or application.user_id != deps.user.id:
        return bad("application_missing", "The application record was not found.")
    if decision == "decline":
        return {"valid": True, "decision": "decline"}

    if application.status != ApplicationStatus.awaiting_approval:
        return bad("application_state", "The application is not waiting for approval.")
    prepared = datetime.fromisoformat(state["prepared_at"])
    if deps.now() - prepared > APPROVAL_TTL:
        return bad("expired", "The preview is older than 24 hours. Run the workflow again.")
    for info in (plan.get("documents") or {}).values():
        doc = deps.db.scalar(
            select(GeneratedDocument).join(Resume, Resume.id == GeneratedDocument.resume_id)
            .where(GeneratedDocument.id == info["id"], Resume.user_id == deps.user.id))
        if doc is None or hashlib.sha256(doc.content.encode()).hexdigest() != info["sha256"]:
            return bad("documents_changed", "A document changed or was deleted after the preview.")
    return {"valid": True, "decision": "approve"}


def approval_gate_node(deps: Deps):
    def node(state: dict) -> dict:
        check = _verify_approval(deps, state)
        detail = check["decision"] if check["valid"] else check["reason"]
        return {"approval_check": check, "last_result": None,
                "steps": [{"agent": "approval_gate", "ok": check["valid"], "at": deps.stamp(), "detail": detail}]}
    return node


def finish_node(deps: Deps):
    def node(state: dict) -> dict:
        status, outcome = state.get("status"), state.get("outcome")
        app_id = state.get("application_id")
        if app_id and status in ("failed", "expired"):
            deps.db.add(ApplicationLog(application_id=app_id, event=f"workflow_{status}", message=outcome))
            deps.db.commit()
        if status in ("completed", "failed", "expired"):
            delete_preview(state.get("run_id", ""))  # screenshots show personal details
        result = {
            "status": status, "outcome": outcome,
            "manual_apply": (state.get("form_plan") or {}).get("manual"),
            "selected_job_id": state.get("selected_job_id"), "application_id": app_id,
            "documents": state.get("documents") or {},
        }
        return {"result": result,
                "steps": [{"agent": "finish", "ok": status != "failed", "at": deps.stamp(), "detail": f"{status}: {outcome}"}]}
    return node


def build_graph(deps: Deps):
    graph = StateGraph(WorkflowState)
    graph.add_node("manager", manager_node(deps))
    graph.add_node("approval_gate", approval_gate_node(deps))
    graph.add_node("finish", finish_node(deps))
    for name in WORKER_AGENTS:
        graph.add_node(name, agent_node(name, deps, AGENT_FUNCTIONS[name]))

    # Conditional routing: a run that carries a human decision enters at the gate
    graph.add_conditional_edges(
        START, lambda s: "approval_gate" if s.get("phase") == "submit" else "manager",
        {"approval_gate": "approval_gate", "manager": "manager"},
    )
    graph.add_edge("approval_gate", "manager")
    graph.add_conditional_edges(
        "manager", lambda s: s["next"], {name: name for name in (*WORKER_AGENTS, "finish")}
    )
    for name in WORKER_AGENTS:
        graph.add_edge(name, "manager")
    graph.add_edge("finish", END)
    return graph.compile()