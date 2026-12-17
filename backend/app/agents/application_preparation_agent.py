"""Application Preparation Agent: the ONLY agent that calls Gemini.
It reuses Step 12, so facts-only prompts and claim validation still apply."""
from types import SimpleNamespace

from app.agents.base import AgentFailure
from app.core.exceptions import AppError
from app.services import document_service


def application_preparation_agent(deps, state):
    p = state.get("params") or {}
    wanted = list(p.get("documents") or ["resume", "cover_letter"])
    if p.get("questions"):
        wanted.append("answers")
    job_id = state["selected_job_id"]
    request = SimpleNamespace(
        job_id=job_id, resume_id=state["resume_id"],
        acknowledge_data_use=bool(p.get("acknowledge_data_use")),
        questions=p.get("questions"),
    )
    makers = {
        "resume": document_service.generate_resume,
        "cover_letter": document_service.generate_cover_letter,
        "answers": document_service.generate_answers,
    }
    documents = dict(state.get("documents") or {})  # already-made documents are kept on retry
    try:
        for kind in wanted:
            if kind in documents:
                continue
            doc = makers[kind](deps.db, deps.user, request, deps.llm)
            documents[kind] = doc.id
    except AppError as exc:
        raise AgentFailure(exc.status_code, exc.code, exc.message, {"documents": documents})
    return {"documents": documents, "_detail": "documents: " + ", ".join(sorted(documents))}