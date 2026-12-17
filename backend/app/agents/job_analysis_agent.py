"""Job Analysis Agent: extracts required/preferred skills from job ads (Step 11).
Deterministic rules, no AI."""
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError
from app.models import Job, JobSkill
from app.services.job_analyzer import analyze_job, sync_job_skills


def job_analysis_agent(deps, state):
    p = state.get("params") or {}
    stmt = select(Job).options(selectinload(Job.skills).selectinload(JobSkill.skill))
    if p.get("job_id") is not None:
        stmt = stmt.where(Job.id == p["job_id"])
    else:
        stmt = stmt.order_by(Job.posted_at.desc(), Job.id.desc()).limit(p.get("max_candidates", 100))
    jobs = list(deps.db.scalars(stmt))
    if not jobs:
        if p.get("job_id") is not None:
            raise AppError(404, "job_not_found", "Job not found.")
        raise AppError(409, "no_jobs", "No jobs found. Enable discovery or run POST /jobs/discover first.")

    with_skills = 0
    for job in jobs:
        analysis = analyze_job(job)
        sync_job_skills(deps.db, job, analysis)
        with_skills += bool(analysis.required or analysis.preferred)
    deps.db.commit()
    summary = {"analyzed": len(jobs), "with_skills": with_skills}
    return {"analysis": summary, "_detail": f"{len(jobs)} jobs analysed, {with_skills} with known skills"}