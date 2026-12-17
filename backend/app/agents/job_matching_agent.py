"""Job Matching Agent: scores jobs against the resume (Step 11).
Uses a sentence-embedding model and fixed rules. It does not call Gemini."""
from app.services import match_service


def job_matching_agent(deps, state):
    p = state.get("params") or {}
    job_ids = [p["job_id"]] if p.get("job_id") is not None else None
    response = match_service.run_matching(
        deps.db, deps.user, state["resume_id"], p.get("limit", 10),
        p.get("max_candidates", 100), job_ids,
    )
    matches = [
        {"job_id": m.job.id, "title": m.job.title, "company": m.job.company,
         "score": m.score, "label": m.label, "missing_skills": m.missing_skills}
        for m in response.results
    ]
    best = f", best {matches[0]['score']:.0f}" if matches else ""
    return {"matches": matches, "_detail": f"{len(matches)} matches{best}"}